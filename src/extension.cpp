#include <smsdk_ext.h>

#include <IPlayerHelpers.h>

#include "bucket_sync/async.h"
#include "bucket_sync/backend.h"
#include "bucket_sync/config.h"
#include "bucket_sync/downloader.h"
#include "bucket_sync/player_gate.h"
#include "bucket_sync/progress.h"
#include "bucket_sync/progress_bar.h"
#include "template_ext/async_log.h"
#include "bucket_sync/native_args.h"

#include <atomic>
#include <algorithm>
#include <cctype>
#include <chrono>
#include <filesystem>
#include <string_view>
#include <cstdio>
#include <cstring>
#include <memory>
#include <optional>
#include <string>

using namespace bucket_sync;

namespace
{

class BucketSyncExtension;
extern BucketSyncExtension g_Extension;
extern sp_nativeinfo_t g_Natives[];

namespace
{

std::vector<std::string> ParseKeyList(std::string_view input)
{
    std::vector<std::string> keys;
    std::size_t start = 0;
    while (start <= input.size())
    {
        const std::size_t comma = input.find(',', start);
        const std::size_t end = comma == std::string_view::npos ? input.size() : comma;
        std::size_t first = start;
        std::size_t last = end;
        while (first < last && std::isspace(static_cast<unsigned char>(input[first])))
            ++first;
        while (last > first && std::isspace(static_cast<unsigned char>(input[last - 1])))
            --last;
        if (last > first)
            keys.emplace_back(input.substr(first, last - first));
        if (comma == std::string_view::npos)
            break;
        start = comma + 1;
    }
    return keys;
}

bool MatchesKey(const SyncEntry &entry, std::string_view filter)
{
    if (entry.key == filter)
        return true;
    return std::filesystem::path(entry.key).filename() == filter;
}

bool MatchesDest(const SyncEntry &entry, std::string_view filter)
{
    const std::filesystem::path dest = entry.dest.lexically_normal();
    return dest.string() == filter || dest.filename() == filter;
}

bool MatchesAnyKey(const SyncEntry &entry, const std::vector<std::string> &filters)
{
    for (const auto &filter : filters)
    {
        if (MatchesKey(entry, filter))
            return true;
    }
    return false;
}

} // namespace

class BucketSyncExtension final : public SDKExtension, public IClientListener
{
public:
    enum class RunState : std::uint8_t
    {
        Idle,
        Running,
        Cancelling,
        Maintenance, // Clean/Prune worker owns the transition; blocks Start
    };

    bool SDK_OnLoad(char *error, size_t maxlen, bool late) override
    {
        (void)error;
        (void)maxlen;
        (void)late;

        BuildConfigPath();
        char state_path[PLATFORM_MAX_PATH];
        g_pSM->BuildPath(Path_SM, state_path, sizeof(state_path),
                         "data/bucket_sync_state.json");
        state_path_ = state_path;
        char game_path[PLATFORM_MAX_PATH];
        g_pSM->BuildPath(Path_Game, game_path, sizeof(game_path), "");
        // BuildPath may return a directory with a trailing separator; strip it
        // before taking the parent, otherwise root becomes left4dead2 again.
        std::filesystem::path game_dir(game_path);
        while (!game_dir.empty() && game_dir != game_dir.root_path() &&
               game_dir.filename().empty())
        {
            game_dir = game_dir.parent_path();
        }
        game_root_ = game_dir.parent_path();

        char log_path[PLATFORM_MAX_PATH];
        g_pSM->BuildPath(Path_SM, log_path, sizeof(log_path), "logs/bucket_sync.log");
        template_ext::AsyncLogConfig log_config;
        log_config.path = log_path;
        log_config.queue_size = 4096;
        log_config.level = template_ext::LogLevel::Info;
        if (!diag_.Start(log_config))
            g_pSM->LogError(myself, "[bucket-sync] cannot open diagnostic log %s",
                            log_path);

        worker_pool_ = std::make_unique<WorkerPool>(2, 64);
        (void)worker_pool_->TrySubmit(
            [this](CancellationToken &) { LoadConfigSync(); });

        playerhelpers->AddClientListener(this);
        sharesys->AddNatives(myself, g_Natives);

        g_pSM->LogMessage(myself,
                          "[bucket-sync] loaded; runs only on explicit 'sync' command");
        return true;
    }

    void SDK_OnUnload() override
    {
        playerhelpers->RemoveClientListener(this);
        if (worker_pool_)
        {
            worker_pool_->RequestStop();
            worker_pool_->Join();
            worker_pool_.reset();
        }
        {
            std::lock_guard lock(state_mutex_);
            run_token_.reset();
            state_ = RunState::Idle;
        }
        diag_.Stop();
    }

    void OnClientConnected(int client) override
    {
        (void)client;
        players_.OnClientConnected();
        CancelCurrent();
    }

    void OnClientDisconnected(int client) override
    {
        (void)client;
        players_.OnClientDisconnected();
    }

    cell_t Clean(std::string filter = {})
    {
        std::lock_guard lock(state_mutex_);
        if (state_ != RunState::Idle || !worker_pool_)
            return -1;
        state_ = RunState::Maintenance;
        const bool queued = worker_pool_->TrySubmit([this, filter](CancellationToken &) {
            SyncConfig config;
            if (!LoadConfigSync() || !TakeConfig(config))
            {
                FinishRun();
                return;
            }
            if (!filter.empty())
                std::erase_if(config.files, [&filter](const SyncEntry &entry) {
                    return !MatchesKey(entry, filter);
                });
            std::string clean_error;
            const std::size_t removed = CleanupPartialFiles(config, clean_error);
            if (!clean_error.empty())
                DiagError("clean: " + clean_error);
            else
                LogDiag("clean removed " + std::to_string(removed) + " file(s)");
            FinishRun();
        });
        if (!queued)
        {
            state_ = RunState::Idle;
            return -1;
        }
        return 1; // queued
    }

    cell_t Start(bool force)
    {
        return StartFiltered(force, {});
    }

    cell_t StartFiltered(bool force, std::vector<std::string> filters)
    {
        std::lock_guard lock(state_mutex_);
        if (state_ != RunState::Idle)
            return 2;
        if (!force && !players_.IsEmpty())
            return 0;
        if (!worker_pool_)
            return -1;

        state_ = RunState::Running;
        progress_.Reset();
        progress_.Begin(0, 0);
        run_token_ = std::make_shared<CancellationToken>();
        const std::shared_ptr<CancellationToken> token = run_token_;

        if (!worker_pool_->TrySubmit([this, token, filters = std::move(filters)](CancellationToken &) {
                // Pseudo hot reload: every sync command reparses the files
                // instead of trusting the copy loaded at extension startup.
                SyncConfig config;
                if (!LoadConfigSync() || !TakeConfig(config))
                {
                    progress_.SetState(SyncState::Failed);
                    FinishRun();
                    return;
                }
                if (!filters.empty())
                {
                    std::erase_if(config.files, [&filters](const SyncEntry &entry) {
                        return !MatchesAnyKey(entry, filters);
                    });
                    if (config.files.empty())
                    {
                        std::string joined;
                        for (const auto &filter : filters)
                        {
                            if (!joined.empty())
                                joined += ",";
                            joined += filter;
                        }
                        DiagError("no map matched: " + joined);
                        progress_.SetState(SyncState::Failed);
                        FinishRun();
                        return;
                    }
                }
                RunSync(*token, config);
                FinishRun();
            }))
        {
            state_ = RunState::Idle;
            run_token_.reset();
            progress_.SetState(SyncState::Failed);
            return -1;
        }
        return 1;
    }

    void CancelCurrent()
    {
        std::lock_guard lock(state_mutex_);
        if (state_ == RunState::Running)
            state_ = RunState::Cancelling;
        if (run_token_)
            run_token_->RequestCancel();
        if (state_ != RunState::Idle)
            progress_.SetState(SyncState::Cancelling);
    }

    void FinishRun()
    {
        std::lock_guard lock(state_mutex_);
        state_ = RunState::Idle;
    }

    cell_t ResetConf()
    {
        std::lock_guard lock(state_mutex_);
        if (state_ != RunState::Idle || !worker_pool_)
            return -1;
        state_ = RunState::Maintenance;
        const bool queued = worker_pool_->TrySubmit([this](CancellationToken &) {
            std::filesystem::path map_path = game_root_ / "left4dead2/addons/sync_map.toml";
            SyncConfig cached;
            if (TakeConfig(cached))
            {
                map_path = cached.options.map.is_absolute()
                               ? cached.options.map
                               : game_root_ / cached.options.map;
            }

            std::error_code ec;
            std::filesystem::create_directories(config_path_.parent_path(), ec);
            std::filesystem::create_directories(map_path.parent_path(), ec);

            ConfigError config_error;
            const bool config_ok = WriteDefaultConfig(config_path_, config_error, true);
            const bool map_ok = WriteDefaultSyncMap(map_path, config_error, true);

            {
                std::lock_guard config_lock(config_mutex_);
                config_.reset();
            }

            if (!config_ok || !map_ok)
                DiagError("resetconf: " + config_error.Format());
            else
                LogDiag("resetconf: wrote " + config_path_.string() + " and " +
                        map_path.string());
            FinishRun();
        });
        if (!queued)
        {
            state_ = RunState::Idle;
            return -1;
        }
        return 1;
    }

    cell_t FileCount()
    {
        std::lock_guard lock(config_mutex_);
        return config_ ? static_cast<cell_t>(config_->files.size()) : 0;
    }

    cell_t FileIndex(const char *key)
    {
        if (key == nullptr)
            return -1;
        std::lock_guard lock(config_mutex_);
        if (!config_)
            return -1;
        for (std::size_t i = 0; i < config_->files.size(); ++i)
        {
            if (MatchesKey(config_->files[i], key))
                return static_cast<cell_t>(i);
        }
        return -1;
    }

    cell_t FileStatus(cell_t index, char *buffer, std::size_t maxlen)
    {
        if (buffer == nullptr || maxlen == 0)
            return 0;

        SyncEntry entry;
        std::filesystem::path root;
        {
            std::lock_guard lock(config_mutex_);
            if (!config_ || index < 0 ||
                static_cast<std::size_t>(index) >= config_->files.size())
            {
                std::snprintf(buffer, maxlen, "[%d] unavailable", static_cast<int>(index));
                return 0;
            }
            entry = config_->files[static_cast<std::size_t>(index)];
            root = config_->options.root;
        }

        const std::filesystem::path target = root / entry.dest;
        const std::filesystem::path part =
            std::filesystem::path(target.string() + ".part");
        std::error_code ec;
        const bool local = std::filesystem::exists(target, ec);
        const std::uintmax_t local_size =
            local ? std::filesystem::file_size(target, ec) : 0;
        const bool partial = std::filesystem::exists(part, ec);
        const std::uintmax_t part_size =
            partial ? std::filesystem::file_size(part, ec) : 0;

        std::snprintf(buffer, maxlen,
                      "[%d] %s -> %s mode=%s sync=%s local=%s size=%llu part=%s/%llu",
                      static_cast<int>(index), entry.key.c_str(),
                      entry.dest.string().c_str(), entry.renamed ? "rename" : "overwrite",
                      entry.sync ? "true" : "false",
                      local ? "yes" : "no",
                      static_cast<unsigned long long>(local_size),
                      partial ? "yes" : "no",
                      static_cast<unsigned long long>(part_size));
        return 1;
    }

    cell_t Prune(std::string filter = {})
    {
        std::lock_guard lock(state_mutex_);
        if (state_ != RunState::Idle || !worker_pool_)
            return -1;
        state_ = RunState::Maintenance;
        const bool queued = worker_pool_->TrySubmit([this, filter](CancellationToken &) {
            SyncConfig config;
            if (!LoadConfigSync() || !TakeConfig(config))
            {
                FinishRun();
                return;
            }
            if (!filter.empty())
                std::erase_if(config.files, [&filter](const SyncEntry &entry) {
                    return !MatchesDest(entry, filter);
                });
            std::string prune_error;
            const std::size_t removed = PruneDownloadedFiles(config, prune_error);
            if (!prune_error.empty())
                DiagError("prune: " + prune_error);
            else
                LogDiag("prune removed " + std::to_string(removed) + " file(s)");
            FinishRun();
        });
        if (!queued)
        {
            state_ = RunState::Idle;
            return -1;
        }
        return 1;
    }

    void LastError(char *buffer, std::size_t maxlen)
    {
        if (buffer == nullptr || maxlen == 0)
            return;
        std::string error;
        {
            std::lock_guard lock(log_mutex_);
            error = last_error_;
        }
        std::snprintf(buffer, maxlen, "%s", error.c_str());
    }

    void Status(char *buffer, std::size_t maxlen)
    {
        const ProgressSnapshot snapshot = progress_.Snapshot();
        std::string key;
        {
            std::lock_guard lock(config_mutex_);
            if (config_ && snapshot.current_file < config_->files.size())
                key = config_->files[static_cast<std::size_t>(snapshot.current_file)].key;
        }

        const std::string overall_bar = FormatProgressBar(snapshot.Percent());
        const std::string file_bar = FormatProgressBar(snapshot.CurrentFilePercent());
        const std::string state(ToString(snapshot.state));
        std::snprintf(
            buffer, maxlen,
            "[bucket-sync] overall %s %s files=%llu/%llu bytes=%llu/%llu (%.1f%%) "
            "speed=%llu B/s | file %s %s %llu/%llu (%.1f%%) key=%.*s",
            overall_bar.c_str(), state.c_str(),
            static_cast<unsigned long long>(snapshot.files_done),
            static_cast<unsigned long long>(snapshot.files_total),
            static_cast<unsigned long long>(snapshot.bytes_done),
            static_cast<unsigned long long>(snapshot.bytes_total),
            snapshot.Percent(),
            static_cast<unsigned long long>(snapshot.speed_bytes_per_second),
            file_bar.c_str(),
            snapshot.files_done < snapshot.files_total ? "running" : "idle",
            static_cast<unsigned long long>(snapshot.current_file_bytes_done),
            static_cast<unsigned long long>(snapshot.current_file_bytes_total),
            snapshot.CurrentFilePercent(),
            static_cast<int>(std::min<std::size_t>(key.size(), 96)), key.c_str());
    }

    bool LoadConfigSync()
    {
        ConfigError config_error;
        auto config = LoadConfig(config_path_, game_root_, config_error);
        if (!config)
        {
            {
                std::lock_guard lock(config_mutex_);
                config_.reset();
            }
            const std::string message =
                "config error (config=" + config_path_.string() +
                " root=" + game_root_.string() + "): " + config_error.Format();
            DiagError(message);
            return false;
        }
        {
            std::lock_guard lock(config_mutex_);
            config_ = std::move(config);
        }
        return true;
    }

    bool TakeConfig(SyncConfig &out)
    {
        std::lock_guard lock(config_mutex_);
        if (!config_)
            return false;
        out = *config_;
        return true;
    }

    bool PlayersPresent() const { return !players_.IsEmpty(); }

private:
    void SetLastError(const std::string &message)
    {
        std::lock_guard lock(log_mutex_);
        last_error_ = message;
    }

    void DiagError(std::string_view message)
    {
        SetLastError(std::string(message));
        diag_.Error(message);
    }

    void LogDiag(std::string_view message)
    {
        diag_.Info(message);
    }

    void BuildConfigPath()
    {
        char path[PLATFORM_MAX_PATH];
        g_pSM->BuildPath(Path_SM, path, sizeof(path), "configs/bucket_sync.toml");
        config_path_ = path;
    }

    void RunSync(const CancellationToken &token, const SyncConfig &config)
    {
        const auto backend_start = std::chrono::steady_clock::now();
        std::string backend_error;
        auto backend = CreateBackend(config.storage, backend_error);
        const auto backend_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now() - backend_start);
        if (!backend)
        {
            DiagError("backend: " + backend_error);
            progress_.SetState(SyncState::Failed);
            return;
        }

        LogDiag("backend init ms=" + std::to_string(backend_ms.count()));
        ChunkedDownloader downloader(
            *backend, config, progress_, token,
            [this](std::string_view message) { LogDiag(message); });
        std::string download_error;
        if (!downloader.Run(download_error))
        {
            DiagError("sync: " + download_error);
            progress_.SetState(token.IsCancelled() ? SyncState::Cancelling
                                                   : SyncState::Failed);
        }
        else
        {
            progress_.SetState(SyncState::Completed);
        }
    }

public:
    static cell_t Native_Start(IPluginContext *, const cell_t *params)
    {
        return g_Extension.Start(params[1] != 0);
    }

    static cell_t Native_StartKey(IPluginContext *context, const cell_t *params)
    {
        const char *keys = NativeString(context, params[2]);
        auto parsed = ParseKeyList(keys ? keys : "");
        if (parsed.empty())
            return -1;
        return g_Extension.StartFiltered(params[1] != 0, std::move(parsed));
    }

    static cell_t Native_Cancel(IPluginContext *, const cell_t *)
    {
        g_Extension.CancelCurrent();
        return 1;
    }

    static cell_t Native_Status(IPluginContext *context, const cell_t *params)
    {
        char *buffer = NativeString(context, params[1]);
        if (buffer == nullptr)
            return 0;
        const std::size_t maxlen = static_cast<std::size_t>(params[2]);
        g_Extension.Status(buffer, maxlen);
        return 1;
    }

    static cell_t Native_Clean(IPluginContext *, const cell_t *)
    {
        return g_Extension.Clean();
    }

    static cell_t Native_CleanKey(IPluginContext *context, const cell_t *params)
    {
        const char *key = NativeString(context, params[1]);
        return g_Extension.Clean(key ? key : "");
    }

    static cell_t Native_Reload(IPluginContext *, const cell_t *)
    {
        if (!g_Extension.worker_pool_)
            return 0;
        return g_Extension.worker_pool_->TrySubmit(
                   [](CancellationToken &) { g_Extension.LoadConfigSync(); })
                   ? 1
                   : 0;
    }

    static cell_t Native_Players(IPluginContext *, const cell_t *)
    {
        return g_Extension.PlayersPresent() ? 1 : 0;
    }

    static cell_t Native_ResetConf(IPluginContext *, const cell_t *)
    {
        return g_Extension.ResetConf();
    }

    static cell_t Native_FileCount(IPluginContext *, const cell_t *)
    {
        return g_Extension.FileCount();
    }

    static cell_t Native_FileIndex(IPluginContext *context, const cell_t *params)
    {
        const char *key = NativeString(context, params[1]);
        return g_Extension.FileIndex(key ? key : "");
    }

    static cell_t Native_FileStatus(IPluginContext *context, const cell_t *params)
    {
        char *buffer = NativeString(context, params[2]);
        if (buffer == nullptr)
            return 0;
        return g_Extension.FileStatus(
            params[1], buffer, static_cast<std::size_t>(params[3]));
    }

    static cell_t Native_Prune(IPluginContext *, const cell_t *)
    {
        return g_Extension.Prune();
    }

    static cell_t Native_PruneKey(IPluginContext *context, const cell_t *params)
    {
        const char *key = NativeString(context, params[1]);
        return g_Extension.Prune(key ? key : "");
    }

    static cell_t Native_LastError(IPluginContext *context, const cell_t *params)
    {
        char *buffer = NativeString(context, params[1]);
        if (buffer == nullptr)
            return 0;
        g_Extension.LastError(buffer, static_cast<std::size_t>(params[2]));
        return 1;
    }

private:
    std::filesystem::path config_path_;
    std::filesystem::path state_path_;
    std::filesystem::path game_root_;
    std::mutex config_mutex_;
    std::mutex log_mutex_;
    std::string last_error_;
    template_ext::AsyncLog diag_;
    std::optional<SyncConfig> config_;
    PlayerGate players_;
    ProgressTracker progress_;
    std::mutex state_mutex_;
    RunState state_ = RunState::Idle;
    std::shared_ptr<CancellationToken> run_token_;
    std::unique_ptr<WorkerPool> worker_pool_;
};

sp_nativeinfo_t g_Natives[] = {
    {"BucketSync_Start", BucketSyncExtension::Native_Start},
    {"BucketSync_StartKey", BucketSyncExtension::Native_StartKey},
    {"BucketSync_Cancel", BucketSyncExtension::Native_Cancel},
    {"BucketSync_Status", BucketSyncExtension::Native_Status},
    {"BucketSync_Reload", BucketSyncExtension::Native_Reload},
    {"BucketSync_Clean", BucketSyncExtension::Native_Clean},
    {"BucketSync_CleanKey", BucketSyncExtension::Native_CleanKey},
    {"BucketSync_HasPlayers", BucketSyncExtension::Native_Players},
    {"BucketSync_ResetConf", BucketSyncExtension::Native_ResetConf},
    {"BucketSync_FileCount", BucketSyncExtension::Native_FileCount},
    {"BucketSync_FileIndex", BucketSyncExtension::Native_FileIndex},
    {"BucketSync_FileStatus", BucketSyncExtension::Native_FileStatus},
    {"BucketSync_Prune", BucketSyncExtension::Native_Prune},
    {"BucketSync_PruneKey", BucketSyncExtension::Native_PruneKey},
    {"BucketSync_LastError", BucketSyncExtension::Native_LastError},
    {nullptr, nullptr},
};

BucketSyncExtension g_Extension;

} // namespace

SMEXT_LINK(&g_Extension);
