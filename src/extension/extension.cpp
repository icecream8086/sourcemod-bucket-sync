#include <smsdk_ext.h>

#include <IPlayerHelpers.h>

#include "bucket_sync/extension/player_gate.h"
#include "bucket_sync/extension/composition_root.h"
#include "bucket_sync/extension/status_view.h"
#include "bucket_sync/extension/runtime_paths.h"
#include "bucket_sync/extension/native_args.h"

#include <algorithm>
#include <array>
#include <cctype>
#include <cstdio>
#include <filesystem>
#include <cstring>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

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

} // namespace

class BucketSyncExtension final : public SDKExtension, public IClientListener
{
public:
    BucketSyncExtension() = default;

    bool SDK_OnLoad(char *error, size_t maxlen, bool late) override
    {
        (void)error;
        (void)maxlen;

        const std::filesystem::path config_path = BuildConfigPath();
        char state_path[PLATFORM_MAX_PATH];
        g_pSM->BuildPath(Path_SM, state_path, sizeof(state_path),
                         "data/bucket_sync_state.json");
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
        const std::filesystem::path game_root = game_dir.parent_path();

        char log_path[PLATFORM_MAX_PATH];
        g_pSM->BuildPath(Path_SM, log_path, sizeof(log_path), "logs/bucket_sync.log");
        RuntimePaths runtime_paths =
            MakeRuntimePaths(game_root, config_path, state_path, log_path);
        if (!runtime_paths.Valid())
            g_pSM->LogError(myself,
                            "[bucket-sync] incomplete runtime paths; state/log/config unavailable");
        runtime_ = std::make_unique<ExtensionRuntime>(std::move(runtime_paths));
        if (!runtime_->DiagnosticsStarted())
            g_pSM->LogError(myself, "[bucket-sync] cannot open diagnostic log %s",
                            log_path);

        playerhelpers->AddClientListener(this);
        if (late)
            SeedConnectedPlayers();
        sharesys->AddNatives(myself, g_Natives);

        g_pSM->LogMessage(myself,
                          "[bucket-sync] loaded; runs only on explicit 'sync' command");
        return true;
    }

    void SDK_OnUnload() override
    {
        playerhelpers->RemoveClientListener(this);
        if (runtime_)
        {
            runtime_->Shutdown();
            runtime_.reset();
        }
    }

    void OnClientConnected(int client) override
    {
        if (!IsRealPlayer(client))
            return;
        bool already_counted = false;
        if (client >= 0 &&
            static_cast<std::size_t>(client) < real_clients_.size())
        {
            already_counted = real_clients_[static_cast<std::size_t>(client)];
            real_clients_[static_cast<std::size_t>(client)] = true;
        }
        if (!already_counted)
            players_.OnClientConnected();
        OnPlayerJoined();
    }

    void OnClientDisconnected(int client) override
    {
        if (client < 0 ||
            static_cast<std::size_t>(client) >= real_clients_.size() ||
            !real_clients_[static_cast<std::size_t>(client)])
            return;
        real_clients_[static_cast<std::size_t>(client)] = false;
        players_.OnClientDisconnected();
    }

    cell_t Clean(std::string filter = {})
    {
        return runtime_ ? runtime_->Clean(std::move(filter)) : -1;
    }

    bool ReloadAsync()
    {
        return runtime_ && runtime_->ReloadAsync();
    }

    cell_t Start(bool force)
    {
        return StartFiltered(force, {});
    }

    cell_t StartFiltered(bool force, std::vector<std::string> filters)
    {
        return runtime_
                   ? runtime_->Start(force, !players_.IsEmpty(),
                                     std::move(filters))
                   : -1;
    }

    void CancelCurrent()
    {
        if (runtime_)
            runtime_->Cancel();
    }

    // A real player joined a normal run: emergency brake. Forced runs are
    // deliberately exempt; only an explicit cancel stops them.
    void OnPlayerJoined()
    {
        if (runtime_)
            runtime_->OnPlayerJoined();
    }

    cell_t ResetConf()
    {
        return runtime_ ? runtime_->ResetConf() : -1;
    }

    cell_t FileCount()
    {
        return static_cast<cell_t>(runtime_ ? runtime_->FileCount() : 0);
    }

    cell_t FileIndex(const char *key)
    {
        if (key == nullptr)
            return -1;
        if (!runtime_)
            return -1;
        const auto index = runtime_->FileIndex(key);
        return index ? static_cast<cell_t>(*index) : -1;
    }

    cell_t FileStatus(cell_t index, char *buffer, std::size_t maxlen)
    {
        if (buffer == nullptr || maxlen == 0)
            return 0;
        if (!runtime_)
            return 0;
        const FileStatusViewModel view = runtime_->FileStatus(
            static_cast<int>(index));
        return StatusView::RenderFileStatus(view, buffer, maxlen);
    }

    cell_t Prune(std::string filter = {})
    {
        return runtime_ ? runtime_->Prune(std::move(filter)) : -1;
    }

    void LastError(char *buffer, std::size_t maxlen)
    {
        if (buffer == nullptr || maxlen == 0)
            return;
        if (runtime_)
            runtime_->LastError(buffer, maxlen);
        else
            buffer[0] = '\0';
    }

    void Status(char *buffer, std::size_t maxlen)
    {
        if (runtime_)
            StatusView::RenderStatus(runtime_->Status(), buffer, maxlen);
        else if (maxlen > 0)
            buffer[0] = '\0';
    }

    void CurrentStatus(char *buffer, std::size_t maxlen)
    {
        if (runtime_)
            StatusView::RenderCurrentStatus(runtime_->Status(), buffer,
                                            maxlen);
        else if (maxlen > 0)
            buffer[0] = '\0';
    }

    int State() const
    {
        return runtime_ ? runtime_->State() : 0;
    }

    bool PlayersPresent() const { return !players_.IsEmpty(); }

    // Delay-line window for `sync`/`sync map`; the plugin arms the timer.
    cell_t IdleSeconds()
    {
        return static_cast<cell_t>(runtime_ ? runtime_->IdleSeconds() : 120);
    }

private:
    bool IsRealPlayer(int client)
    {
        if (client <= 0 || client > 255)
            return false;
        IGamePlayer *player = playerhelpers->GetGamePlayer(client);
        // If the game player is not available yet, count the client: refusing
        // a sync while a real player is present is safer than starting one.
        if (player && (player->IsFakeClient() || player->IsSourceTV() ||
                       player->IsReplay()))
            return false;
        return true;
    }

    // A late-loaded extension missed OnClientConnected for clients that were
    // already on the server; seed the gate instead of assuming it is empty.
    void SeedConnectedPlayers()
    {
        const int max = std::min<int>(playerhelpers->GetMaxClients(),
                                      static_cast<int>(real_clients_.size()) - 1);
        int count = 0;
        for (int i = 1; i <= max; ++i)
        {
            IGamePlayer *player = playerhelpers->GetGamePlayer(i);
            if (!player || !player->IsConnected() || player->IsFakeClient() ||
                player->IsSourceTV() || player->IsReplay())
                continue;
            real_clients_[static_cast<std::size_t>(i)] = true;
            ++count;
        }
        players_.SetPlayerCount(count);
    }

    std::filesystem::path BuildConfigPath() const
    {
        char path[PLATFORM_MAX_PATH];
        g_pSM->BuildPath(Path_SM, path, sizeof(path), "configs/bucket_sync.toml");
        return std::filesystem::path(path);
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

    static cell_t Native_State(IPluginContext *, const cell_t *)
    {
        return g_Extension.State();
    }

    static cell_t Native_CurrentStatus(IPluginContext *context,
                                       const cell_t *params)
    {
        char *buffer = NativeString(context, params[1]);
        if (buffer == nullptr)
            return 0;
        g_Extension.CurrentStatus(buffer,
                                  static_cast<std::size_t>(params[2]));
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
        return g_Extension.ReloadAsync() ? 1 : 0;
    }

    static cell_t Native_Players(IPluginContext *, const cell_t *)
    {
        return g_Extension.PlayersPresent() ? 1 : 0;
    }

    static cell_t Native_IdleSeconds(IPluginContext *, const cell_t *)
    {
        return g_Extension.IdleSeconds();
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
    PlayerGate players_;
    std::array<bool, 256> real_clients_{};
    std::unique_ptr<ExtensionRuntime> runtime_;
};

sp_nativeinfo_t g_Natives[] = {
    {"BucketSync_Start", BucketSyncExtension::Native_Start},
    {"BucketSync_StartKey", BucketSyncExtension::Native_StartKey},
    {"BucketSync_Cancel", BucketSyncExtension::Native_Cancel},
    {"BucketSync_Status", BucketSyncExtension::Native_Status},
    {"BucketSync_State", BucketSyncExtension::Native_State},
    {"BucketSync_CurrentStatus", BucketSyncExtension::Native_CurrentStatus},
    {"BucketSync_Reload", BucketSyncExtension::Native_Reload},
    {"BucketSync_Clean", BucketSyncExtension::Native_Clean},
    {"BucketSync_CleanKey", BucketSyncExtension::Native_CleanKey},
    {"BucketSync_HasPlayers", BucketSyncExtension::Native_Players},
    {"BucketSync_IdleSeconds", BucketSyncExtension::Native_IdleSeconds},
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
