#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/backend.h"
#include "bucket_sync/config.h"
#include "bucket_sync/download/job.h"
#include "bucket_sync/download/target_policy.h"
#include "bucket_sync/progress.h"
#include "bucket_sync/remote.h"
#include "bucket_sync/result.h"
#include "bucket_sync/state_store.h"

#include <cstdint>
#include <filesystem>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <span>
#include <string>
#include <vector>

namespace bucket_sync
{

// Removes stale .part / .part.bitmap / .part.sha256 / .part.durable files for
// every configured entry (including entries with sync = false). File
// destinations drop their sidecars; directory destinations drop the extraction
// staging directory (<target>.extract.tmp). When a state manifest is configured
// the sidecars of every recorded remote part are removed as well, so a
// collection that was partially downloaded is cleaned up completely.
// Never touches the final target files. Returns the number of removed files.
[[nodiscard]] std::size_t CleanupPartialFiles(const SyncConfig &config, std::string &error);

// Removes final target files for configured entries (does not touch .part).
// File destinations remove the target; extracted archives remove the whole
// directory. A remote collection (directory destination, no extraction) may
// share its directory with other providers, so only files recorded in the
// state manifest are removed and their entries are dropped.
[[nodiscard]] std::size_t PruneDownloadedFiles(const SyncConfig &config, std::string &error);

// Runs inside one worker task. Downloads every file in the sync config with
// fixed-size range requests, resumable bitmaps and atomic replacement. Object
// keys and resolved remote URLs share the same chunked pipeline; only the
// ByteSource differs.
class ChunkedDownloader
{
public:
    using LogFn = std::function<void(std::string_view)>;

    // `resolver` is optional: object-key entries need no resolver, remote-url
    // entries fail with a clear error when it is missing (or when it cannot
    // provide an HTTP transport for range reads).
    ChunkedDownloader(StorageBackend &backend, const SyncConfig &config,
                      ProgressTracker &progress, const CancellationToken &token,
                      LogFn logger = {}, bool unlimited_retry = false,
                      RemoteResolver *resolver = nullptr);

    ChunkedDownloader(const ChunkedDownloader &) = delete;
    ChunkedDownloader &operator=(const ChunkedDownloader &) = delete;

    // Blocking. Returns an error on failure/cancel.
    [[nodiscard]] Result<void> Run();

private:
    // One concrete output file. Object key and resolved remote part differ
    // only in their ByteSource; everything after that is shared.
    [[nodiscard]] bool BuildDownloadJobs(std::vector<DownloadJob> &items,
                                      std::string &error);
    [[nodiscard]] bool SizeWithRetry(ByteSource &source, std::uint64_t &size,
                                     std::string &error);
    [[nodiscard]] bool DownloadWork(const DownloadJob &item, std::uint64_t index,
                                    std::string &error);
    struct GroupMember
    {
        const DownloadJob *job = nullptr;
        std::uint64_t index = 0;
    };
    [[nodiscard]] bool DownloadArchiveGroup(
        const std::filesystem::path &target,
        const std::vector<GroupMember> &members, std::string &error);
    [[nodiscard]] bool ReadRangeWithRetry(ByteSource &source, std::uint64_t offset,
                                          std::span<std::byte> out,
                                          std::string &error);
    // Manifest identity of a work item: path relative to the sync root.
    [[nodiscard]] std::string StateKeyFor(const std::filesystem::path &target) const;
    void Log(std::string_view message) const;

    StorageBackend &backend_;
    const SyncConfig &config_;
    TargetPolicy targets_;
    StateStore state_;
    ProgressTracker &progress_;
    const CancellationToken &token_;
    LogFn logger_;
    // Forced runs keep retrying retryable chunk errors until success or an
    // explicit cancel; they do not honour retries/retry_budget_seconds.
    bool unlimited_retry_ = false;
    // Resolves remote-url entries into concrete parts. Never owned.
    RemoteResolver *resolver_ = nullptr;
    mutable std::mutex log_mutex_;
};

} // namespace bucket_sync
