#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/byte_source.h"
#include "bucket_sync/clock.h"
#include "bucket_sync/download/job.h"
#include "bucket_sync/download/target_policy.h"
#include "bucket_sync/progress.h"
#include "bucket_sync/result.h"
#include "bucket_sync/state_store.h"

#include <cstdint>
#include <functional>
#include <span>
#include <string>
#include <string_view>

namespace bucket_sync
{

class OwnershipRepository;

// Parallel chunk downloader for normal files. It owns the .part/digest/durable
// layout but not planning, resolution, archive extraction or publication.
class FileDownloader
{
public:
    using LogFn = std::function<void(std::string_view)>;

    struct Context
    {
        const SyncOptions &options;
        StateStore &state;
        OwnershipRepository &ownership;
        const TargetPolicy &targets;
        ProgressTracker &progress;
        const CancellationToken &token;
        LogFn log;
        bool unlimited_retry = false;
        const Clock &clock = SystemClockRef();
    };

    explicit FileDownloader(Context context);

    [[nodiscard]] Result<void> Run(const DownloadJob &job,
                                   std::uint64_t index);

private:
    [[nodiscard]] bool RunImpl(const DownloadJob &job, std::uint64_t index,
                               std::string &error);
    void Log(std::string_view message) const;

    Context context_;
};

} // namespace bucket_sync
