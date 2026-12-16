#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/clock.h"
#include "bucket_sync/config.h"
#include "bucket_sync/download/job.h"
#include "bucket_sync/download/target_policy.h"
#include "bucket_sync/remote.h"
#include "bucket_sync/state_store.h"

#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <string_view>
#include <vector>

namespace bucket_sync
{

// Turns SyncEntry declarations into concrete DownloadJobs: object keys,
// resolved remote parts, target collisions, archive manifest skip and remote
// resolve retry. It never downloads bytes.
class JobBuilder
{
public:
    using LogFn = std::function<void(std::string_view)>;

    struct Context
    {
        const SyncConfig &config;
        const TargetPolicy &targets;
        StateStore &state;
        const CancellationToken &token;
        std::function<std::unique_ptr<ByteSource>(const std::string &)> make_source;
        RemoteResolver *resolver = nullptr;
        LogFn log;
        bool unlimited_retry = false;
        const Clock &clock = SystemClockRef();
    };

    explicit JobBuilder(Context context);

    [[nodiscard]] Result<void> Build(std::vector<DownloadJob> &items);

private:
    [[nodiscard]] bool BuildImpl(std::vector<DownloadJob> &items,
                                 std::string &error);
    [[nodiscard]] bool ArchiveTreeCurrent(const SyncEntry &entry,
                                          std::string_view state_key,
                                          std::uint64_t source_size,
                                          std::string_view identity) const;
    [[nodiscard]] bool ResolveWithRetry(const RemoteUrl &url, FetchPlan &plan,
                                        std::string &error);
    void Log(std::string_view message) const;

    Context context_;
};

} // namespace bucket_sync
