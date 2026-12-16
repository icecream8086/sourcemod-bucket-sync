#include "bucket_sync/download/file_downloader.h"

#include "resume_store.h"
#include "retry.h"
#include "fsync.h"
#include "bucket_sync/guarded_task.h"
#include "bucket_sync/ownership_repository.h"
#include "bucket_sync/platform/file_io.h"
#include "bucket_sync/sha256.h"
#include "vpk.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <memory>
#include <thread>
#include <vector>

namespace bucket_sync
{
namespace
{

std::string PathString(const std::filesystem::path &path)
{
    return path.string();
}

} // namespace

FileDownloader::FileDownloader(Context context) : context_(std::move(context))
{
}

void FileDownloader::Log(std::string_view message) const
{
    if (context_.log)
        context_.log(message);
}

Result<void> FileDownloader::Run(const DownloadJob &item, std::uint64_t index)
{
    std::string error;
    if (!RunImpl(item, index, error))
        return Fail(error.empty() ? "file download failed" : error);
    return {};
}

bool FileDownloader::RunImpl(const DownloadJob &item, std::uint64_t index,
                             std::string &error)
{
    if (item.extract != ExtractMode::None)
    {
        error = "FileDownloader received an archive job";
        return false;
    }
    const SyncOptions &options = context_.options;

    const std::string &key = item.label;
    const std::filesystem::path target = item.target;
    const std::filesystem::path part = std::filesystem::path(target.string() + ".part");
    const std::filesystem::path bitmap_path =
        std::filesystem::path(part.string() + ".bitmap");
    const std::filesystem::path digest_path =
        std::filesystem::path(part.string() + ".sha256");
    const std::filesystem::path durable_path =
        std::filesystem::path(part.string() + ".durable");

    std::error_code ec;
    std::filesystem::create_directories(target.parent_path(), ec);

    const Result<std::uint64_t> measured_size = item.source->Size();
    if (!measured_size)
    {
        error = measured_size.error().message;
        return false;
    }
    const std::uint64_t size = *measured_size;

    context_.progress.FileStarted(index, size, item.display_key);
    const auto file_start = context_.clock.Now();
    Log(std::string("file start key=") + key + " dest=" + PathString(target) +
        " mode=" + (item.renamed ? "rename" : "overwrite") +
        " size=" + std::to_string(size) +
        " chunks=" + std::to_string((size + options.download.chunk_size - 1) /
                                    options.download.chunk_size));

    if (std::filesystem::exists(target, ec))
    {
        std::string hash_error;
        const std::string existing = Sha256::FileHex(PathString(target), hash_error);
        if (hash_error.empty())
        {
            const std::string dest_key =
                std::string(context_.targets.state_key(target).View());
            const bool expected_match = item.sha256 && existing == *item.sha256;
            bool migrated = false;
            const bool state_match =
                context_.state.HasPath() &&
                context_.state.MatchOrMigrate(dest_key, item.state_key, size,
                                              existing, &migrated);
            if (state_match && migrated)
            {
                Result<void> saved =
                    context_.ownership.SaveState(context_.state);
                if (!saved)
                    Log("state migration save failed: " +
                        saved.error().Format());
            }
            if (expected_match || state_match)
            {
                context_.progress.AddBytes(size);
                context_.progress.FileFinished();
                Log(std::string("file skipped (") +
                    (expected_match ? "sha match" : "state match") +
                    ") key=" + key);
                return true;
            }
        }
    }

    const std::uint64_t chunk_size = options.download.chunk_size;
    const std::uint64_t chunks = (size + chunk_size - 1) / chunk_size;

    // Old versions wrote a bitmap sidecar; the digest file is now the only
    // resume source, so stale bitmap files are removed.
    std::filesystem::remove(bitmap_path, ec);

    auto opened = platform::OpenFile(
        part, platform::FileOpenMode::ReadWriteCreate);
    if (!opened)
    {
        error = "cannot open temp file: " + PathString(part) + ": " +
                opened.error().Format();
        return false;
    }
    platform::FileHandle fd = std::move(*opened);
    if (!platform::Truncate(fd, size))
    {
        error = "cannot size temp file: " + PathString(part);
        return false;
    }

    std::vector<ChunkDigest> digests;
    DigestStore digest_store;
    std::string digest_error;
    bool digest_fresh = false;
    if (!digest_store.Open(PathString(digest_path), chunk_size, chunks, digests,
                           digest_error, digest_fresh))
    {
        error = digest_error;
        return false;
    }

    DurableStore durable;
    std::string durable_error;
    if (!durable.Open(PathString(durable_path), chunks, durable_error))
    {
        error = durable_error;
        return false;
    }
    if (digest_fresh && !durable.Reset(durable_error))
    {
        error = durable_error;
        return false;
    }

    std::vector<std::atomic<std::uint8_t>> ready(
        static_cast<std::size_t>(chunks));
    for (std::size_t i = 0; i < chunks; ++i)
        ready[i].store(0, std::memory_order_relaxed);

    // Digest records are the source of truth; re-hash each surviving record
    // before treating it as progress. A torn/zero record is simply re-downloaded.
    std::vector<std::byte> verify_buffer(static_cast<std::size_t>(chunk_size));
    std::vector<std::uint64_t> newly_verified;
    std::vector<std::uint64_t> stale_durable;
    for (std::uint64_t chunk = 0; chunk < chunks; ++chunk)
    {
        if (IsZeroDigest(digests[static_cast<std::size_t>(chunk)]))
        {
            if (durable.IsDurable(chunk))
                stale_durable.push_back(chunk);
            continue;
        }
        if (durable.IsDurable(chunk))
        {
            ready[static_cast<std::size_t>(chunk)].store(
                1, std::memory_order_release);
            continue;
        }
        const std::uint64_t offset = chunk * chunk_size;
        const std::uint64_t length = std::min(chunk_size, size - offset);
        if (!ReadAt(fd,
                    std::span(verify_buffer).first(
                        static_cast<std::size_t>(length)),
                    offset))
            continue;
        const auto actual = Sha256::Hash(
            std::span<const std::byte>(verify_buffer).first(
                static_cast<std::size_t>(length)));
        if (actual == digests[static_cast<std::size_t>(chunk)])
        {
            ready[static_cast<std::size_t>(chunk)].store(
                1, std::memory_order_release);
            newly_verified.push_back(chunk);
        }
    }
    if (!stale_durable.empty())
    {
        std::string marker_error;
        if (!durable.Clear(stale_durable, marker_error))
            Log("durable marker clear failed: " + marker_error);
    }
    if (!newly_verified.empty())
    {
        if (platform::SyncFile(fd).has_value())
        {
            std::string marker_error;
            if (!durable.Mark(newly_verified, marker_error))
                Log("durable marker update failed: " + marker_error);
        }
    }

    ChunkPool buffers(static_cast<std::size_t>(chunk_size),
                      options.download.buffer_chunks);
    DigestQueue queue(256);
    std::atomic<std::uint64_t> next{0};
    std::atomic<bool> failed{false};
    std::atomic<unsigned> failed_chunks{0};
    std::atomic<unsigned> consecutive_failures{0};
    std::mutex error_mutex;
    std::string thread_error;
    std::atomic<std::uint64_t> last_progress_ns{
        static_cast<std::uint64_t>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(
                context_.clock.Now().time_since_epoch())
                .count())};
    std::atomic<bool> finished{false};

    const unsigned workers = std::max(
        1u, std::min<unsigned>(options.download.threads,
                               static_cast<unsigned>(std::max<std::uint64_t>(chunks, 1))));

    auto report_thread_exception = [&](std::string_view message) {
        {
            std::lock_guard lock(error_mutex);
            if (thread_error.empty())
                thread_error = std::string(message);
        }
        failed.store(true, std::memory_order_relaxed);
        queue.Close();
    };

    auto worker = [&]() {
        while (!failed.load(std::memory_order_relaxed) && !context_.token.IsCancelled())
        {
            const std::uint64_t chunk = next.fetch_add(1, std::memory_order_relaxed);
            if (chunk >= chunks)
                return;
            if (ready[static_cast<std::size_t>(chunk)].load(
                    std::memory_order_acquire) != 0)
            {
                const std::uint64_t offset = chunk * chunk_size;
                context_.progress.AddBytes(std::min(chunk_size, size - offset));
                continue;
            }

            ChunkPool::ChunkBuffer buffer;
            while (!buffer)
            {
                if (failed.load(std::memory_order_relaxed) || context_.token.IsCancelled())
                    return;
                buffer = buffers.TryAcquire();
                if (!buffer)
                    context_.clock.SleepFor(std::chrono::milliseconds(1));
            }

            const std::uint64_t offset = chunk * chunk_size;
            const std::uint64_t length = std::min(chunk_size, size - offset);
            std::string read_error;
            Error read_failure;
            bool read_ok = false;
            const unsigned attempts = options.download.retries + 1;
            const auto retry_started = context_.clock.Now();
            const auto retry_deadline = retry_started +
                std::chrono::seconds(options.download.retry_budget_seconds);
            unsigned attempt = 0;
            while (true)
            {
                if (context_.token.IsCancelled() || failed.load(std::memory_order_relaxed))
                    break;
                if (!context_.unlimited_retry)
                {
                    if (attempt >= attempts)
                        break;
                    if (options.download.retry_budget_seconds > 0 &&
                        context_.clock.Now() >= retry_deadline)
                        break;
                }
                const auto chunk_start = context_.clock.Now();
                read_error.clear();
                read_failure = {};
                const Result<void> read = item.source->ReadRange(
                    offset, buffer.bytes.first(
                                static_cast<std::size_t>(length)));
                read_ok = read.has_value();
                if (!read_ok)
                {
                    read_failure = read.error();
                    read_error = read_failure.message;
                }
                const auto chunk_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                    context_.clock.Now() - chunk_start);
                if (read_ok)
                {
                    if (chunk_ms.count() >= static_cast<long long>(
                                                options.download.slow_chunk_ms))
                    {
                        Log("slow chunk key=" + key + " off=" +
                            std::to_string(offset) + " len=" +
                            std::to_string(length) + " ms=" +
                            std::to_string(chunk_ms.count()));
                    }
                    consecutive_failures.store(0, std::memory_order_relaxed);
                    break;
                }
                const std::string attempt_label =
                    context_.unlimited_retry ? "/unbounded" : "/" + std::to_string(attempts);
                Log("chunk error key=" + key + " off=" + std::to_string(offset) +
                    " attempt=" + std::to_string(attempt + 1) + attempt_label +
                    " ms=" + std::to_string(chunk_ms.count()) +
                    " err=" + read_error);
                if (IsUnrecoverableError(read_failure))
                {
                    Log("unrecoverable chunk error key=" + key +
                        " off=" + std::to_string(offset) + " err=" + read_error);
                    break;
                }
                const unsigned exponent = std::min<unsigned>(attempt, 20);
                const std::uint64_t factor = std::uint64_t{1} << exponent;
                std::uint64_t backoff = std::min<std::uint64_t>(
                    options.download.retry_backoff_max_ms,
                    static_cast<std::uint64_t>(options.download.retry_backoff_ms) * factor);
                if (backoff == 0)
                    backoff = 1; // never busy-loop on a zero backoff
                if (!context_.unlimited_retry && options.download.retry_budget_seconds > 0 &&
                    context_.clock.Now() +
                            std::chrono::milliseconds(backoff) >=
                        retry_deadline)
                    break;
                SleepUnlessCancelled(context_.token, backoff,
                                     context_.clock);
                ++attempt;
            }

            if (!read_ok)
            {
                buffers.Release(buffer);
                if (context_.token.IsCancelled())
                    return;
                if (IsUnrecoverableError(read_failure))
                {
                    std::lock_guard lock(error_mutex);
                    if (thread_error.empty())
                        thread_error = "unrecoverable: " + read_error;
                    failed.store(true, std::memory_order_relaxed);
                    queue.Close();
                    return;
                }
                const unsigned consecutive =
                    consecutive_failures.fetch_add(1, std::memory_order_relaxed) + 1;
                const unsigned total_failed =
                    failed_chunks.fetch_add(1, std::memory_order_relaxed) + 1;
                Log("chunk gave up key=" + key + " off=" + std::to_string(offset) +
                    " failed=" + std::to_string(total_failed) + " consecutive=" +
                    std::to_string(consecutive) + " err=" + read_error);
                if (!context_.unlimited_retry &&
                    consecutive >= options.download.consecutive_failures)
                {
                    std::lock_guard lock(error_mutex);
                    if (thread_error.empty())
                        thread_error = "too many consecutive chunk failures: " +
                                       read_error;
                    failed.store(true, std::memory_order_relaxed);
                    queue.Close();
                    return;
                }
                continue;
            }

            const auto write_started = context_.clock.Now();
            const std::span<std::byte> write_buffer =
                buffer.bytes.first(static_cast<std::size_t>(length));
            const auto write_result =
                platform::WriteAt(fd, offset, write_buffer);
            if (!write_result)
            {
                buffers.Release(buffer);
                std::lock_guard lock(error_mutex);
                if (thread_error.empty())
                    thread_error = "write error at chunk " +
                                   std::to_string(chunk) + ": " +
                                   write_result.error().Format();
                failed.store(true, std::memory_order_relaxed);
                queue.Close();
                return;
            }
            const auto write_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                context_.clock.Now() - write_started);
            if (write_ms.count() >= 1000)
                Log("slow write key=" + key + " off=" + std::to_string(offset) +
                    " ms=" + std::to_string(write_ms.count()));

            const ChunkDigest chunk_digest = Sha256::Hash(
                std::span<const std::byte>(buffer.bytes).first(
                    static_cast<std::size_t>(length)));
            buffers.Release(buffer);

            DigestRecord record{chunk, chunk_digest};
            if (!queue.Push(record))
                return;
            ready[static_cast<std::size_t>(chunk)].store(
                1, std::memory_order_release);

            last_progress_ns.store(
                static_cast<std::uint64_t>(
                    std::chrono::duration_cast<std::chrono::nanoseconds>(
                        context_.clock.Now().time_since_epoch())
                        .count()),
                std::memory_order_relaxed);
            context_.progress.AddBytes(length);
        }
    };

    auto persister_body = [&]() {
        DigestRecord record;
        std::vector<std::uint64_t> batch;
        auto last_sync = context_.clock.Now();
        std::string persist_error;
        while (queue.Pop(record))
        {
            if (!digest_store.Write(record.chunk, record.digest, persist_error))
            {
                std::lock_guard error_lock(error_mutex);
                if (thread_error.empty())
                    thread_error = persist_error;
                failed.store(true, std::memory_order_relaxed);
                queue.Close();
                return;
            }
            batch.push_back(record.chunk);
            const auto now = context_.clock.Now();
            if (batch.size() >= 64 || now - last_sync >= std::chrono::milliseconds(100))
            {
                if (!digest_store.Sync(persist_error) || !platform::SyncFile(fd) ||
                    !durable.Mark(batch, persist_error))
                {
                    std::lock_guard error_lock(error_mutex);
                    if (thread_error.empty())
                        thread_error = persist_error.empty() ? "durable marker sync failed"
                                                              : persist_error;
                    failed.store(true, std::memory_order_relaxed);
                    queue.Close();
                    return;
                }
                batch.clear();
                last_sync = now;
            }
        }
        if (!batch.empty() && !failed.load(std::memory_order_relaxed))
        {
            if (!digest_store.Sync(persist_error) || !platform::SyncFile(fd) ||
                !durable.Mark(batch, persist_error))
            {
                std::lock_guard error_lock(error_mutex);
                if (thread_error.empty())
                    thread_error = persist_error.empty() ? "durable marker sync failed"
                                                          : persist_error;
                failed.store(true, std::memory_order_relaxed);
            }
        }
    };
    std::jthread persister([&]() {
        RunGuarded("chunk persister", persister_body, report_thread_exception);
    });

    auto monitor_body = [&]() {
        const auto stall_ns =
            std::chrono::seconds(options.download.stall_seconds);
        auto last_stall = context_.clock.Now() -
                          std::chrono::seconds(options.download.stall_seconds);
        while (!finished.load(std::memory_order_relaxed))
        {
            context_.clock.SleepFor(std::chrono::milliseconds(500));
            if (finished.load(std::memory_order_relaxed) || failed.load() ||
                context_.token.IsCancelled())
                break;
            const auto now = context_.clock.Now();
            const auto last = std::chrono::steady_clock::time_point(
                std::chrono::nanoseconds(static_cast<std::int64_t>(
                    last_progress_ns.load(std::memory_order_relaxed))));
            if (now - last >= stall_ns && now - last_stall >= stall_ns)
            {
                Log("stall key=" + key + " no_context_.progressms=" +
                    std::to_string(std::chrono::duration_cast<std::chrono::milliseconds>(
                                       now - last)
                                       .count()) +
                    " next_chunk=" +
                    std::to_string(std::min<std::uint64_t>(next.load(), chunks)) +
                    "/" + std::to_string(chunks));
                last_stall = now;
            }
        }
    };
    std::jthread monitor([&]() {
        RunGuarded("chunk monitor", monitor_body, report_thread_exception);
    });

    std::vector<std::jthread> threads;
    threads.reserve(workers);
    for (unsigned i = 0; i < workers; ++i)
        threads.emplace_back([&]() {
            RunGuarded("chunk worker", worker, report_thread_exception);
        });
    for (auto &thread : threads)
        thread.join();
    queue.Close();
    persister.join();
    finished.store(true, std::memory_order_relaxed);
    monitor.join();

    if (context_.token.IsCancelled())
    {
        context_.progress.SetState(SyncState::Cancelling);
        error = "cancelled";
        return false;
    }
    if (failed.load(std::memory_order_relaxed))
    {
        error = thread_error.empty() ? "download failed" : thread_error;
        return false;
    }
    if (failed_chunks.load(std::memory_order_relaxed) > 0)
    {
        error = std::to_string(failed_chunks.load(std::memory_order_relaxed)) +
                " chunk(s) failed; partial file kept for resume";
        return false;
    }

    if (!platform::SyncFile(fd))
    {
        error = "fsync failed: " + PathString(part);
        return false;
    }

    std::string hash_error;
    const std::string actual_hash = Sha256::FileHex(PathString(part), hash_error);
    if (!hash_error.empty())
    {
        error = hash_error;
        return false;
    }
    Log("file hash key=" + key + " sha256=" + actual_hash);
    if (options.download.verify_sha256 && item.sha256 && actual_hash != *item.sha256)
    {
        std::filesystem::remove(bitmap_path, ec);
        std::filesystem::remove(digest_path, ec);
        error = "sha256 mismatch for " + key + " expected=" + *item.sha256 +
                " actual=" + actual_hash;
        return false;
    }

    // VPKs are easy to spot only by extension; validate structure before the
    // atomic rename so a truncated/torn download never replaces a good map.
    const std::string ext = item.target.extension().string();
    if (ext == ".vpk" || ext == ".VPK")
    {
        Result<void> valid = ValidateVpk(part);
        if (!valid)
        {
            std::filesystem::remove(bitmap_path, ec);
            std::filesystem::remove(digest_path, ec);
            error = "VPK validation failed for " + key + ": " +
                    valid.error().Format();
            return false;
        }
    }

    std::filesystem::rename(part, target, ec);
    if (ec)
    {
        error = "cannot replace target " + PathString(target) + ": " + ec.message();
        return false;
    }
    // Rename is atomic in the namespace, but only durable after the parent
    // directory is fsynced.
    Result<void> synced = FsyncDirectory(target);
    if (!synced)
    {
        error = synced.error().message;
        return false;
    }
    std::filesystem::remove(bitmap_path, ec);
    std::filesystem::remove(digest_path, ec);
    std::filesystem::remove(durable_path, ec);
    if (context_.state.HasPath())
    {
        context_.state.Update(
            std::string(context_.targets.state_key(target).View()),
            item.state_key, size, actual_hash);
        Result<void> saved = context_.ownership.SaveState(context_.state);
        if (!saved)
            Log("state manifest save failed: " + saved.error().Format());
    }
    context_.progress.FileFinished();
    const auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
        context_.clock.Now() - file_start);
    Log("file done key=" + key + " ms=" + std::to_string(elapsed.count()) +
        " bytes=" + std::to_string(size) +
        " MBps=" +
        std::to_string(elapsed.count() > 0
                           ? (static_cast<double>(size) / 1048576.0) /
                                 (static_cast<double>(elapsed.count()) / 1000.0)
                           : 0.0));
    return true;
}

} // namespace bucket_sync
