#include "bucket_sync/downloader.h"
#include "bucket_sync/archive_manifest.h"
#include "bucket_sync/download/archive_downloader.h"
#include "archive_sink.h"
#include "bucket_sync/download/file_downloader.h"
#include "file_sink.h"
#include "bucket_sync/download/job_builder.h"
#include "publisher.h"
#include "resume_store.h"
#include "retry.h"
#include "sequential.h"
#ifdef BUCKET_ARCHIVE_ENABLED
#include "bucket_sync/archive.h"
#endif
#include "vpk.h"
#include "bucket_sync/memory.h"

#include "bucket_sync/sha256.h"

#include <array>
#include <cctype>
#include <cstring>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <limits>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

namespace bucket_sync
{
namespace
{

// Forced runs retry retryable errors indefinitely. Backend errors are plain
// strings (OpenDAL/curl), so classify the obvious permanent failures by text;
// anything else keeps retrying. This is deliberately conservative: a false
// "retryable" only costs time, a false "unrecoverable" aborts a forced run.
// ByteSource over one object key. Backend errors are plain strings, so they are
// wrapped verbatim: logs and tests rely on the exact "not found" wording.
class BackendByteSource final : public ByteSource
{
public:
    BackendByteSource(StorageBackend &backend, std::string key,
                      ReaderTuning tuning = {})
        : backend_(backend), key_(std::move(key)), tuning_(tuning)
    {
    }

    [[nodiscard]] std::string_view Name() const override { return key_; }

    [[nodiscard]] std::string Identity() const override { return identity_; }

    [[nodiscard]] Result<std::uint64_t> Size() override
    {
        if (size_)
            return *size_;
        Result<ObjectInfo> measured = backend_.Stat(key_);
        if (!measured)
            return tl::make_unexpected(measured.error());
        const ObjectInfo &info = *measured;
        std::string identity;
        if (!info.etag.empty())
            identity = "etag:" + info.etag;
        if (info.last_modified_ms >= 0)
        {
            if (!identity.empty())
                identity += "|";
            identity += "mtime:" + std::to_string(info.last_modified_ms);
        }
        identity_ = std::move(identity);
        size_ = info.size;
        return info.size;
    }

    [[nodiscard]] Result<void> ReadRange(std::uint64_t offset,
                                         std::span<std::byte> out) override
    {
        return backend_.ReadRange(key_, offset, out);
    }

    [[nodiscard]] Result<std::unique_ptr<ByteStream>> OpenStream() override
    {
        return backend_.OpenReader(key_, tuning_);
    }

private:
    StorageBackend &backend_;
    std::string key_;
    ReaderTuning tuning_;
    std::string identity_;
    std::optional<std::uint64_t> size_;
};

} // namespace

ChunkedDownloader::ChunkedDownloader(StorageBackend &backend, const SyncConfig &config,
                                     ProgressTracker &progress,
                                     const CancellationToken &token, LogFn logger,
                                     bool unlimited_retry,
                                     RemoteResolver *resolver,
                                     OwnershipRepository ownership,
                                     const Clock &clock)
    : backend_(backend), config_(config), targets_(config),
      ownership_(std::move(ownership)),
      state_(ownership_.StatePath()),
      progress_(progress), token_(token), logger_(std::move(logger)),
      unlimited_retry_(unlimited_retry), resolver_(resolver), clock_(clock)
{
}

void ChunkedDownloader::Log(std::string_view message) const
{
    if (!logger_)
        return;
    std::lock_guard lock(log_mutex_);
    logger_(message);
}

StateKey
ChunkedDownloader::StateKeyFor(const std::filesystem::path &target) const
{
    return targets_.state_key(target);
}

namespace
{

} // namespace

Result<void> ChunkedDownloader::Run()
{
    std::string error;
    if (token_.IsCancelled())
    {
        progress_.SetState(SyncState::Cancelling);
        return Fail("cancelled");
    }
    if (ownership_.HasPath())
    {
        Result<StateStore> loaded = ownership_.LoadState();
        if (loaded)
            state_ = std::move(*loaded);
        else
            Log("state manifest ignored: " + loaded.error().Format());
    }

    // Plan everything (resolve remote entries, validate targets) before
    // progress.Begin so a planning failure cannot leave the UI showing a
    // partial run.
    std::vector<DownloadJob> items;
    if (!BuildDownloadJobs(items, error))
    {
        if (token_.IsCancelled())
        {
            progress_.SetState(SyncState::Cancelling);
            return Fail("cancelled");
        }
        return Fail(error.empty() ? "cannot plan downloads" : error);
    }
    if (token_.IsCancelled())
    {
        progress_.SetState(SyncState::Cancelling);
        return Fail("cancelled");
    }

    std::uint64_t total_bytes = 0;
    for (DownloadJob &item : items)
    {
        if (token_.IsCancelled())
        {
            progress_.SetState(SyncState::Cancelling);
            return Fail("cancelled");
        }
        std::uint64_t size = 0;
        if (!SizeWithRetry(*item.source, size, error))
        {
            if (token_.IsCancelled())
            {
                progress_.SetState(SyncState::Cancelling);
                return Fail("cancelled");
            }
            return Fail(error.empty() ? "stat failed" : error);
        }
        total_bytes += size;
    }

    const std::uint64_t enabled_files = items.size();
    progress_.Begin(total_bytes, enabled_files);
    Log("run mem before " + FormatMemory(ReadMemoryStats()));
    Log("run start files=" + std::to_string(enabled_files) +
        " bytes=" + std::to_string(total_bytes) +
        " chunk=" + std::to_string(config_.options.download.chunk_size) +
        " threads=" + std::to_string(config_.options.download.threads));

    std::vector<GroupMember> files;
    std::vector<std::pair<std::filesystem::path, std::vector<GroupMember>>>
        groups;
    {
        std::map<std::string, std::size_t> group_index;
        for (std::size_t index = 0; index < items.size(); ++index)
        {
            const DownloadJob &item = items[index];
            if (item.extract == ExtractMode::None)
            {
                files.push_back(GroupMember{&item,
                                            static_cast<std::uint64_t>(index)});
                continue;
            }
            const std::filesystem::path normalized =
                item.target.lexically_normal();
            const std::string key = normalized.string();
            auto found = group_index.find(key);
            if (found == group_index.end())
            {
                group_index.emplace(key, groups.size());
                groups.push_back({normalized, {}});
                found = group_index.find(key);
            }
            groups[found->second].second.push_back(
                GroupMember{&item, static_cast<std::uint64_t>(index)});
        }
    }

    for (const auto &group : groups)
    {
        if (token_.IsCancelled())
        {
            progress_.SetState(SyncState::Cancelling);
            return Fail("cancelled");
        }
        if (!DownloadArchiveGroup(group.first, group.second, error))
        {
            TrimAllocator();
            Log("run mem after failure " + FormatMemory(ReadMemoryStats()));
            return Fail(error.empty() ? "download failed" : error);
        }
        TrimAllocator();
        Log("run mem after group " + FormatMemory(ReadMemoryStats()));
    }

    for (const GroupMember &member : files)
    {
        if (token_.IsCancelled())
        {
            progress_.SetState(SyncState::Cancelling);
            return Fail("cancelled");
        }
        if (!DownloadWork(*member.job, member.index, error))
        {
            TrimAllocator();
            Log("run mem after failure " + FormatMemory(ReadMemoryStats()));
            return Fail(error.empty() ? "download failed" : error);
        }
        TrimAllocator();
        Log("run mem after file " + FormatMemory(ReadMemoryStats()));
    }

    TrimAllocator();
    Log("run mem after " + FormatMemory(ReadMemoryStats()));
    progress_.SetState(SyncState::Completed);
    return {};
}

bool ChunkedDownloader::BuildDownloadJobs(std::vector<DownloadJob> &items,
                                          std::string &error)
{
    JobBuilder::Context context{
        .config = config_,
        .targets = targets_,
        .state = state_,
        .token = token_,
        .make_source =
            [this](const std::string &key) -> std::unique_ptr<ByteSource> {
                return std::make_unique<BackendByteSource>(
                    backend_, key,
                    ReaderTuning{
                        .concurrent = config_.options.download.threads,
                        .chunk = config_.options.download.chunk_size,
                        .prefetch = config_.options.download.buffer_chunks,
                    });
            },
        .resolver = resolver_,
        .log = [this](std::string_view message) { Log(message); },
        .unlimited_retry = unlimited_retry_,
        .clock = clock_,
    };
    JobBuilder builder(std::move(context));
    Result<void> built = builder.Build(items);
    if (!built)
    {
        error = built.error().Format();
        return false;
    }
    return true;
}

bool ChunkedDownloader::SizeWithRetry(ByteSource &source, std::uint64_t &size,
                                      std::string &error)
{
    const SyncOptions &options = config_.options;
    unsigned attempt = 0;
    while (true)
    {
        if (token_.IsCancelled())
        {
            error = "cancelled";
            return false;
        }

        const auto started = clock_.Now();
        Result<std::uint64_t> measured = source.Size();
        const auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
            clock_.Now() - started);
        if (measured)
        {
            size = *measured;
            return true;
        }
        const Error &failure = measured.error();
        std::string message = failure.message;
        // Same policy as the old Stat loop: normal runs fail immediately,
        // forced runs retry unless the error is permanent.
        if (!unlimited_retry_ || IsUnrecoverableError(failure))
        {
            error = std::move(message);
            return false;
        }

        const unsigned exponent = std::min<unsigned>(attempt, 20);
        std::uint64_t backoff = std::min<std::uint64_t>(
            options.download.retry_backoff_max_ms,
            static_cast<std::uint64_t>(options.download.retry_backoff_ms) *
                (std::uint64_t{1} << exponent));
        if (backoff == 0)
            backoff = 1;
        Log("size retry source=" + std::string(source.Name()) + " attempt=" +
            std::to_string(attempt + 1) + " ms=" + std::to_string(backoff) +
            " err=" + message + " elapsed_ms=" + std::to_string(elapsed.count()));
        SleepUnlessCancelled(token_, backoff, clock_);
        ++attempt;
    }
}

bool ChunkedDownloader::DownloadWork(const DownloadJob &item, std::uint64_t index,
                                     std::string &error)
{
    if (item.extract != ExtractMode::None)
    {
#ifdef BUCKET_ARCHIVE_ENABLED
        ArchiveDownloader::Context archive_context{
            .options = config_.options,
            .state = state_,
            .ownership = ownership_,
            .targets = targets_,
            .progress = progress_,
            .token = token_,
            .read_range =
                [this](ByteSource &source, std::uint64_t offset,
                       std::span<std::byte> out) -> Result<void> {
                std::string read_error;
                if (!ReadRangeWithRetry(source, offset, out, read_error))
                    return Fail(read_error.empty() ? "range read failed"
                                                   : read_error);
                return {};
            },
            .log = [this](std::string_view message) { Log(message); },
            .unlimited_retry = unlimited_retry_,
            .clock = clock_,
        };
        ArchiveDownloader downloader(std::move(archive_context));
        Result<void> run = downloader.Run(item, index);
        if (!run)
        {
            error = run.error().message;
            return false;
        }
        return true;
#else
        error = "archive extraction requested but the archive stack is not built";
        return false;
#endif
    }

    FileDownloader::Context context{
        .options = config_.options,
        .state = state_,
        .ownership = ownership_,
        .targets = targets_,
        .progress = progress_,
        .token = token_,
        .log = [this](std::string_view message) { Log(message); },
        .unlimited_retry = unlimited_retry_,
        .clock = clock_,
    };
    FileDownloader downloader(std::move(context));
    Result<void> run = downloader.Run(item, index);
    if (!run)
    {
        error = run.error().message;
        return false;
    }
    return true;
}
bool ChunkedDownloader::DownloadArchiveGroup(
    const std::filesystem::path &target,
    const std::vector<GroupMember> &members, std::string &error)
{
#ifdef BUCKET_ARCHIVE_ENABLED
    // A single archive keeps the established staging path (after-mode resume
    // and sidecar cleanup are observable API), and is already one transaction.
    if (members.size() == 1)
        return DownloadWork(*members.front().job, members.front().index, error);

    const std::filesystem::path group_root =
        std::filesystem::path(target.string() + ".group.tmp");
    std::error_code ec;
    std::filesystem::remove_all(group_root, ec);
    std::filesystem::create_directories(group_root, ec);
    if (ec)
    {
        error = "cannot create group staging " + group_root.string() + ": " +
                ec.message();
        return false;
    }
    auto cleanup = [&]() {
        std::error_code ignored;
        std::filesystem::remove_all(group_root, ignored);
    };

    ArchiveDownloader::Context archive_context{
        .options = config_.options,
        .state = state_,
        .ownership = ownership_,
        .targets = targets_,
        .progress = progress_,
        .token = token_,
        .read_range =
            [this](ByteSource &source, std::uint64_t offset,
                   std::span<std::byte> out) -> Result<void> {
            std::string read_error;
            if (!ReadRangeWithRetry(source, offset, out, read_error))
                return Fail(read_error.empty() ? "range read failed"
                                               : read_error);
            return {};
        },
        .log = [this](std::string_view message) { Log(message); },
        .unlimited_retry = unlimited_retry_,
    };

    std::vector<ArchiveDownloader::StagedArchive> staged;
    std::vector<std::filesystem::path> overlays;
    staged.reserve(members.size());
    overlays.reserve(members.size());
    for (const GroupMember &member : members)
    {
        if (token_.IsCancelled())
        {
            cleanup();
            error = "cancelled";
            return false;
        }
        const std::filesystem::path staging =
            group_root / std::to_string(member.index);
        ArchiveDownloader downloader(archive_context);
        ArchiveDownloader::StagedArchive result;
        Result<void> staged_result =
            downloader.RunStaged(*member.job, member.index, staging, result);
        if (!staged_result)
        {
            cleanup();
            error = staged_result.error().message;
            return false;
        }
        overlays.push_back(result.staging);
        staged.push_back(std::move(result));
        // Staged archives count as completed download units; the whole group
        // is still published as one transaction afterwards.
        progress_.FileFinished();
    }

    StateStore::ArchiveEntries manifest_entries;
    for (const auto &item : staged)
    {
        if (!item.manifest_ready)
        {
            cleanup();
            error = "archive manifest failed for key=" + item.state_key;
            return false;
        }
        manifest_entries.emplace(
            item.state_key,
            MakeArchiveManifestEntry(item.state_key, item.size,
                                     item.identity, item.files));
    }

    const TargetGeneration generation =
        AssignArchiveGeneration(manifest_entries);
    if (!staged.empty() &&
        !WriteArchiveGenerationMarker(staged.front().staging, generation.View(),
                                      error))
    {
        cleanup();
        return false;
    }

    ArchiveManifestStore manifests = ownership_.Manifests();
    std::filesystem::path manifest_temp;
    if (!manifests.WriteTemp(target, manifest_entries, manifest_temp, error))
    {
        cleanup();
        return false;
    }

    if (!PublishMergedTree(target, overlays, error))
    {
        std::error_code ignored;
        std::filesystem::remove(manifest_temp, ignored);
        cleanup();
        return false;
    }

    if (!manifests.Commit(manifest_temp, target, error))
    {
        cleanup();
        return false;
    }

    if (state_.HasPath())
    {
        for (const auto &item : staged)
        {
            auto record = MakeArchiveManifestEntry(
                item.state_key, item.size, item.identity, item.files);
            record.target_generation = generation;
            state_.UpdateArchive(
                std::string(targets_.state_key(target).View()),
                item.state_key,
                                 std::move(record));
        }
        Result<void> saved = ownership_.SaveState(state_);
        if (!saved)
            Log("archive group state save failed: " + saved.error().Format());
    }

    cleanup();
    Log("archive group done target=" + target.string() + " keys=" +
        std::to_string(staged.size()));
    return true;
#else
    (void)target;
    (void)members;
    error = "archive extraction requested but the archive stack is not built";
    return false;
#endif
}

bool ChunkedDownloader::ReadRangeWithRetry(ByteSource &source,
                                           std::uint64_t offset,
                                           std::span<std::byte> out,
                                           std::string &error)
{
    const SyncOptions &options = config_.options;
    const unsigned attempts = options.download.retries + 1;
    const auto retry_deadline = clock_.Now() +
                                std::chrono::seconds(options.download.retry_budget_seconds);
    unsigned attempt = 0;
    std::string last_error;
    while (true)
    {
        if (token_.IsCancelled())
        {
            error = "cancelled";
            return false;
        }
        if (!unlimited_retry_)
        {
            if (attempt >= attempts)
                break;
            if (options.download.retry_budget_seconds > 0 &&
                clock_.Now() >= retry_deadline)
                break;
        }

        const Result<void> read = source.ReadRange(offset, out);
        if (read)
            return true;
        const Error &failure = read.error();
        const std::string read_error = failure.message;
        last_error = read_error;
        if (IsUnrecoverableError(failure))
        {
            error = read_error;
            return false;
        }

        std::string attempt_label;
        if (unlimited_retry_)
        {
            attempt_label = "/unbounded";
        }
        else
        {
            attempt_label = "/";
            attempt_label += std::to_string(attempts);
        }
        std::string message = "range error source=";
        message += source.Name();
        message += " off=";
        message += std::to_string(offset);
        message += " attempt=";
        message += std::to_string(attempt + 1);
        message += attempt_label;
        message += " err=";
        message += read_error;
        Log(message);
        const unsigned exponent = std::min<unsigned>(attempt, 20);
        std::uint64_t backoff = std::min<std::uint64_t>(
            options.download.retry_backoff_max_ms,
            static_cast<std::uint64_t>(options.download.retry_backoff_ms) *
                (std::uint64_t{1} << exponent));
        if (backoff == 0)
            backoff = 1;
        if (!unlimited_retry_ && options.download.retry_budget_seconds > 0 &&
            clock_.Now() +
                    std::chrono::milliseconds(backoff) >=
                retry_deadline)
            break;
        SleepUnlessCancelled(token_, backoff, clock_);
        ++attempt;
    }
    if (last_error.empty())
        error = "range read failed";
    else
        error = std::move(last_error);
    return false;
}



} // namespace bucket_sync
