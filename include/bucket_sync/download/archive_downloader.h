#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/download/job.h"
#include "bucket_sync/download/target_policy.h"
#include "bucket_sync/progress.h"
#include "bucket_sync/result.h"
#include "bucket_sync/state_store.h"

#include <cstdint>
#include <filesystem>
#include <functional>
#include <map>
#include <span>
#include <string>
#include <string_view>

namespace bucket_sync
{

class OwnershipRepository;

// Archive-specific downloader: direct OpenDAL stream, ranged stream and
// after-mode .part resume. Planning/publish stay outside; this class only owns
// archive transfer, extraction staging and state commit.
class ArchiveDownloader
{
public:
    using LogFn = std::function<void(std::string_view)>;
    using ReadRangeFn = std::function<bool(ByteSource &, std::uint64_t,
                                           std::span<std::byte>, std::string &)>;

    struct Context
    {
        const SyncOptions &options;
        StateStore &state;
        OwnershipRepository *ownership = nullptr;
        const TargetPolicy &targets;
        ProgressTracker &progress;
        const CancellationToken &token;
        ReadRangeFn read_range;
        LogFn log;
        bool unlimited_retry = false;
    };

    explicit ArchiveDownloader(Context context);

    // One archive already extracted into `staging`, not yet visible at target.
    struct StagedArchive
    {
        std::filesystem::path target;
        std::filesystem::path staging;
        std::string state_key;
        std::string identity;
        std::uint64_t size = 0;
        std::size_t entries = 0;
        bool manifest_ready = false;
        TargetGeneration target_generation;
        std::map<std::string, StateStore::ArchiveFile> files;
    };

    [[nodiscard]] bool Run(const DownloadJob &job, std::uint64_t index,
                           std::string &error);

    // Stage-only variant used by the target-group publisher. It extracts into
    // `staging` and returns the manifest without publishing or touching state.
    [[nodiscard]] bool RunStaged(const DownloadJob &job, std::uint64_t index,
                                 const std::filesystem::path &staging,
                                 StagedArchive &staged, std::string &error);

private:
    [[nodiscard]] bool RunMode(const DownloadJob &item, std::uint64_t index,
                               const std::filesystem::path &staging,
                               StagedArchive *staged, std::string &error);
    [[nodiscard]] bool DownloadArchiveDirect(const DownloadJob &item,
                                             std::uint64_t index,
                                             const std::filesystem::path &staging,
                                             StagedArchive *staged,
                                             std::string &error);
    [[nodiscard]] bool DownloadArchiveRangeStream(const DownloadJob &item,
                                                  std::uint64_t index,
                                                  const std::filesystem::path &staging,
                                                  StagedArchive *staged,
                                                  std::string &error);
    [[nodiscard]] bool FinishArchive(const DownloadJob &item,
                                     std::uint64_t index,
                                     const std::filesystem::path &target,
                                     const std::filesystem::path &staging,
                                     std::uint64_t size, std::size_t entries,
                                     std::chrono::steady_clock::time_point start,
                                     StagedArchive *staged,
                                     std::string &error);
    void Log(std::string_view message) const;

    Context context_;
};

} // namespace bucket_sync
