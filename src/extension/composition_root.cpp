#include "bucket_sync/extension/composition_root.h"

#include "bucket_sync/async.h"
#ifdef BUCKET_ARCHIVE_ENABLED
#include "bucket_sync/archive.h"
#endif
#include "bucket_sync/backend.h"
#include "bucket_sync/clock.h"
#include "bucket_sync/config.h"
#include "bucket_sync/extension/config_service.h"
#include "bucket_sync/extension/config_store.h"
#include "bucket_sync/extension/diagnostics.h"
#include "bucket_sync/extension/event_adapters.h"
#include "bucket_sync/extension/maintenance.h"
#include "bucket_sync/extension/run_controller.h"
#include "bucket_sync/extension/status_query_service.h"
#include "bucket_sync/extension/sync_service.h"
#include "bucket_sync/http.h"
#include "bucket_sync/progress.h"
#include "bucket_sync/remote.h"
#include "bucket_sync/extension/runtime_paths.h"

#include <memory>
#include <utility>

namespace bucket_sync
{

SyncDependencies MakeDefaultSyncDependencies()
{
    return SyncDependencies{
        [](const StorageConfig &config) { return CreateBackend(config); },
        [] { return MakeCurlHttpTransport(); },
        [](HttpTransport &http, RemoteConfig config,
           std::function<void(std::string_view)> logger) {
            return MakeRemoteResolver(http, std::move(config),
                                      std::move(logger));
        },
        [](std::filesystem::path state_path) {
            return OwnershipRepository(std::move(state_path));
        }};
}

struct ExtensionRuntime::Impl
{
    explicit Impl(RuntimePaths paths)
        : event_sink_(diagnostics_),
          deps_(MakeDefaultSyncDependencies()),
          config_service_(config_store_, diagnostics_),
          progress_(clock_),
          status_service_(config_store_, progress_),
          run_controller_(&event_sink_),
          sync_service_(config_service_, progress_, run_controller_,
                        event_sink_, deps_, clock_),
          maintenance_(config_store_, run_controller_, event_sink_,
                       deps_.make_ownership)
    {
        diagnostics_started_ = diagnostics_.Start(paths.log_file.string().c_str());
        config_store_.SetRuntimePaths(std::move(paths));

        worker_pool_ = std::make_unique<WorkerPool>(
            2, 64, [this](std::string_view message) {
                diagnostics_.Error("worker: " + std::string(message));
                progress_.SetState(SyncState::Failed);
            });
        (void)worker_pool_->TrySubmit(
            [this](CancellationToken &) { (void)config_service_.Load(); });
#ifdef BUCKET_ARCHIVE_ENABLED
        diagnostics_.Info("archive stack: " + ArchiveStackVersion());
#endif
    }

    ~Impl() { Shutdown(); }

    void Shutdown()
    {
        if (shut_down_)
            return;
        shut_down_ = true;
        if (worker_pool_)
        {
            worker_pool_->RequestStop();
            worker_pool_->Join();
            worker_pool_.reset();
        }
        run_controller_.Finish();
        diagnostics_.Stop();
    }

    Diagnostics diagnostics_;
    DiagnosticsEventSink event_sink_;
    ConfigStore config_store_;
    SyncDependencies deps_;
    ConfigService config_service_;
    SystemClock clock_;
    ProgressTracker progress_;
    StatusQueryService status_service_;
    RunController run_controller_;
    SyncApplicationService sync_service_;
    MaintenanceService maintenance_;
    // Declared last: destruction stops/joins workers before their dependencies.
    std::unique_ptr<WorkerPool> worker_pool_;
    bool diagnostics_started_ = false;
    bool shut_down_ = false;
};

ExtensionRuntime::ExtensionRuntime(RuntimePaths paths)
    : impl_(std::make_unique<Impl>(std::move(paths)))
{
}

ExtensionRuntime::~ExtensionRuntime() = default;

bool ExtensionRuntime::DiagnosticsStarted() const noexcept
{
    return impl_->diagnostics_started_;
}

int ExtensionRuntime::Start(bool force, bool players_present,
                            std::vector<std::string> filters)
{
    if (!force && players_present)
        return 0;
    if (!impl_->worker_pool_)
        return -1;
    return impl_->sync_service_.Start(*impl_->worker_pool_, force,
                                      std::move(filters));
}

void ExtensionRuntime::Cancel()
{
    impl_->sync_service_.Cancel();
}

void ExtensionRuntime::OnPlayerJoined()
{
    impl_->sync_service_.OnPlayerJoined();
}

int ExtensionRuntime::Clean(std::string filter)
{
    if (!impl_->worker_pool_)
        return -1;
    return impl_->maintenance_.Clean(*impl_->worker_pool_, std::move(filter));
}

int ExtensionRuntime::Prune(std::string filter)
{
    if (!impl_->worker_pool_)
        return -1;
    return impl_->maintenance_.Prune(*impl_->worker_pool_, std::move(filter));
}

int ExtensionRuntime::ResetConf()
{
    if (!impl_->worker_pool_)
        return -1;
    return impl_->maintenance_.ResetConf(*impl_->worker_pool_);
}

bool ExtensionRuntime::ReloadAsync()
{
    if (!impl_->worker_pool_)
        return false;
    return impl_->worker_pool_->TrySubmit(
        [impl = impl_.get()](CancellationToken &) {
            (void)impl->config_service_.Load();
        });
}

std::size_t ExtensionRuntime::FileCount() const
{
    return impl_->config_store_.FileCount();
}

std::optional<std::size_t>
ExtensionRuntime::FileIndex(std::string_view key) const
{
    return impl_->config_service_.FileIndex(key);
}

FileStatusViewModel ExtensionRuntime::FileStatus(int index) const
{
    return impl_->status_service_.FileStatus(index);
}

StatusViewModel ExtensionRuntime::Status() const
{
    return impl_->status_service_.Status();
}

int ExtensionRuntime::State() const
{
    return static_cast<int>(impl_->progress_.Snapshot().state);
}

void ExtensionRuntime::LastError(char *buffer, std::size_t maxlen) const
{
    impl_->diagnostics_.LastError(buffer, maxlen);
}

unsigned ExtensionRuntime::IdleSeconds() const
{
    return impl_->config_store_.IdleSeconds();
}

void ExtensionRuntime::Shutdown()
{
    if (impl_)
        impl_->Shutdown();
}

} // namespace bucket_sync
