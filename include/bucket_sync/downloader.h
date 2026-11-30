#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/backend.h"
#include "bucket_sync/config.h"
#include "bucket_sync/progress.h"
#include "bucket_sync/state_store.h"

#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <vector>

namespace bucket_sync
{

// Removes stale .part / .part.bitmap files for the configured entries.
// Never touches the final target files. Returns the number of removed files.
[[nodiscard]] std::size_t CleanupPartialFiles(const SyncConfig &config, std::string &error);

// Removes final target files for configured entries (does not touch .part).
[[nodiscard]] std::size_t PruneDownloadedFiles(const SyncConfig &config, std::string &error);

// Runs inside one worker task. Downloads every file in the sync config with
// fixed-size range requests, resumable bitmaps and atomic replacement.
class ChunkedDownloader
{
public:
    using LogFn = std::function<void(std::string_view)>;

    ChunkedDownloader(StorageBackend &backend, const SyncConfig &config,
                      ProgressTracker &progress, const CancellationToken &token,
                      LogFn logger = {});

    ChunkedDownloader(const ChunkedDownloader &) = delete;
    ChunkedDownloader &operator=(const ChunkedDownloader &) = delete;

    // Blocking. Returns false with a human-readable error on failure/cancel.
    [[nodiscard]] bool Run(std::string &error);

private:
    [[nodiscard]] bool DownloadFile(const SyncEntry &entry, std::uint64_t index,
                                    std::string &error);
    [[nodiscard]] bool ResolveOptions(const SyncEntry &entry, SyncOptions &options,
                                      std::string &error) const;
    [[nodiscard]] bool LoadBitmap(const std::string &path, std::uint64_t chunks,
                                  std::vector<std::uint8_t> &bitmap) const;
    void SaveBitmap(const std::string &path, const std::vector<std::uint8_t> &bitmap) const;
    void Log(std::string_view message) const;

    StorageBackend &backend_;
    const SyncConfig &config_;
    StateStore state_;
    ProgressTracker &progress_;
    const CancellationToken &token_;
    LogFn logger_;
    mutable std::mutex log_mutex_;
};

} // namespace bucket_sync
