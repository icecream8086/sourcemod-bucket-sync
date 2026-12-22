#include "bucket_sync/extension/sync_service.h"

#include "bucket_sync/downloader.h"

#include <algorithm>
#include <chrono>
#include <filesystem>
#include <memory>
#include <string>
#include <string_view>
#include <utility>

namespace bucket_sync
{
namespace
{

bool MatchesKey(const SyncEntry &entry, std::string_view filter)
{
    if (SourceName(entry.source) == filter)
        return true;
    if (const std::string *key = ObjectKeyOf(entry.source))
    {
        if (std::filesystem::path(*key).filename() == filter)
            return true;
    }
    const std::filesystem::path &dest = entry.destination.path;
    return dest.string() == filter || dest.filename() == filter;
}

} // namespace

void SyncApplicationService::Log(EventLevel level, std::string message)
{
    events_.Publish(LogEvent{level, "sync", std::move(message)});
}

int SyncApplicationService::Start(TaskExecutor &pool, bool force,
                                  std::vector<std::string> filters)
{
    if (!runs_.IsIdle())
        return 2;

    SyncConfig config;
    if (!config_.Load() || !config_.Take(config))
        return 3;
    if (!filters.empty())
    {
        std::erase_if(config.files, [&filters](const SyncEntry &entry) {
            return !std::any_of(filters.begin(), filters.end(),
                                [&entry](const std::string &filter) {
                                    return MatchesKey(entry, filter);
                                });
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
            Log(EventLevel::Error, "no map matched: " + joined);
            return 3;
        }
    }

    return runs_.Start(
        pool, progress_, force,
        [this, force, config = std::move(config)](
            CancellationToken &token) { RunSync(token, config, force); },
        [this](std::string_view message) {
            Log(EventLevel::Error, "worker: " + std::string(message));
        });
}

void SyncApplicationService::Cancel()
{
    (void)runs_.Cancel(progress_);
}

void SyncApplicationService::OnPlayerJoined()
{
    switch (runs_.OnPlayerJoined(progress_))
    {
    case RunController::PlayerJoin::ContinueForced:
        Log(EventLevel::Info, "player joined; forced sync continues");
        break;
    case RunController::PlayerJoin::Cancel:
        Log(EventLevel::Info,
            "player joined; cancelling sync (sync force keeps running)");
        break;
    case RunController::PlayerJoin::Ignored:
        break;
    }
}

void SyncApplicationService::RunSync(const CancellationToken &token,
                                     const SyncConfig &config, bool forced)
{
    const auto backend_start = clock_.Now();
    Result<std::unique_ptr<StorageBackend>> backend =
        dependencies_.make_backend(config.storage);
    const auto backend_ms =
        std::chrono::duration_cast<std::chrono::milliseconds>(
            clock_.Now() - backend_start);
    if (!backend)
    {
        Log(EventLevel::Error, "backend: " + backend.error().Format());
        progress_.SetState(SyncState::Failed);
        events_.Publish(ProgressEvent{progress_.Snapshot()});
        return;
    }

    Log(EventLevel::Info,
        "backend init ms=" + std::to_string(backend_ms.count()));

    Result<std::unique_ptr<HttpTransport>> http = dependencies_.make_http();
    std::unique_ptr<RemoteResolver> resolver;
    if (http)
    {
        resolver = dependencies_.make_resolver(
            **http, config.remote,
            [this](std::string_view message) {
                Log(EventLevel::Info, std::string(message));
            });
        const char *details_api = "legacy";
        if (config.remote.steam.details_api ==
            SteamDetailsApi::SteamWorkshopDownloader)
            details_api = "steamworkshopdownloader";
        else if (config.remote.steam.details_api ==
                 SteamDetailsApi::PublishedFileService)
            details_api = "publishedfileservice";
        Log(EventLevel::Info,
            std::string("remote resolver ready anonymous=") +
            (config.remote.anonymous ? "true" : "false") + " steam_key=" +
            (config.remote.steam.api_key ? "set" : "none") +
            " steam_fallbacks=" +
            std::to_string(config.remote.steam.api_fallbacks.size()) +
            " failover_after=" +
            std::to_string(config.remote.steam.failover_after) +
            " details_api=" + details_api + " degraded_swd=" +
            (config.remote.steam.degraded_swd ? "true" : "false") +
            " gamemaps_login=" +
            (config.remote.gamemaps.username ? "set" : "none"));
    }
    else
    {
        Log(EventLevel::Info,
            "remote sources disabled: " + http.error().Format());
    }

    OwnershipRepository ownership =
        dependencies_.make_ownership(config.options.state_path);
    ChunkedDownloader downloader(
        **backend, config, progress_, token,
        [this](std::string_view message) {
            Log(EventLevel::Info, std::string(message));
        },
        forced, resolver.get(), std::move(ownership));
    const Result<void> download_result = downloader.Run();
    if (!download_result)
    {
        Log(EventLevel::Error, "sync: " + download_result.error().Format());
        progress_.SetState(token.IsCancelled() ? SyncState::Cancelling
                                               : SyncState::Failed);
    }
    else
    {
        progress_.SetState(SyncState::Completed);
    }
    events_.Publish(ProgressEvent{progress_.Snapshot()});
}

} // namespace bucket_sync
