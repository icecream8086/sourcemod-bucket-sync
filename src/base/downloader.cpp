#include "bucket_sync/downloader.h"

#include "bucket_sync/sha256.h"

#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <thread>
#include <vector>

namespace bucket_sync
{
namespace
{

class UniqueFd
{
public:
    explicit UniqueFd(int fd = -1) noexcept : fd_(fd) {}
    ~UniqueFd() { if (fd_ >= 0) ::close(fd_); }

    UniqueFd(const UniqueFd &) = delete;
    UniqueFd &operator=(const UniqueFd &) = delete;

    UniqueFd(UniqueFd &&other) noexcept : fd_(other.fd_) { other.fd_ = -1; }
    UniqueFd &operator=(UniqueFd &&other) noexcept
    {
        if (this != &other)
        {
            if (fd_ >= 0)
                ::close(fd_);
            fd_ = other.fd_;
            other.fd_ = -1;
        }
        return *this;
    }

    [[nodiscard]] int Get() const noexcept { return fd_; }
    [[nodiscard]] explicit operator bool() const noexcept { return fd_ >= 0; }

private:
    int fd_;
};

std::string PathString(const std::filesystem::path &path)
{
    return path.string();
}

} // namespace

std::size_t CleanupPartialFiles(const SyncConfig &config, std::string &error)
{
    std::size_t removed = 0;
    for (const SyncEntry &entry : config.files)
    {
        if (!entry.sync)
            continue;
        const std::filesystem::path target = config.options.root / entry.dest;
        const std::filesystem::path part = std::filesystem::path(target.string() + ".part");
        const std::filesystem::path bitmap =
            std::filesystem::path(part.string() + ".bitmap");

        for (const auto &path : {part, bitmap})
        {
            std::error_code ec;
            if (std::filesystem::remove(path, ec))
                ++removed;
            else if (ec)
                error = "cannot remove " + path.string() + ": " + ec.message();
        }
    }
    return removed;
}

std::size_t PruneDownloadedFiles(const SyncConfig &config, std::string &error)
{
    std::size_t removed = 0;
    for (const SyncEntry &entry : config.files)
    {
        const std::filesystem::path target = config.options.root / entry.dest;
        std::error_code ec;
        if (std::filesystem::remove(target, ec))
            ++removed;
        else if (ec)
            error = "cannot remove " + target.string() + ": " + ec.message();
    }
    return removed;
}

ChunkedDownloader::ChunkedDownloader(StorageBackend &backend, const SyncConfig &config,
                                     ProgressTracker &progress,
                                     const CancellationToken &token, LogFn logger)
    : backend_(backend), config_(config), progress_(progress), token_(token),
      logger_(std::move(logger))
{
}

void ChunkedDownloader::Log(std::string_view message) const
{
    if (!logger_)
        return;
    std::lock_guard lock(log_mutex_);
    logger_(message);
}

bool ChunkedDownloader::LoadBitmap(const std::string &path, std::uint64_t chunks,
                                   std::vector<std::uint8_t> &bitmap) const
{
    std::ifstream in(path, std::ios::binary);
    if (!in)
        return false;
    bitmap.assign(static_cast<std::size_t>(chunks), 0);
    in.read(reinterpret_cast<char *>(bitmap.data()),
            static_cast<std::streamsize>(bitmap.size()));
    return in.gcount() == static_cast<std::streamsize>(bitmap.size());
}

void ChunkedDownloader::SaveBitmap(const std::string &path,
                                   const std::vector<std::uint8_t> &bitmap) const
{
    std::ofstream out(path, std::ios::binary | std::ios::trunc);
    if (!out)
        return;
    out.write(reinterpret_cast<const char *>(bitmap.data()),
              static_cast<std::streamsize>(bitmap.size()));
}

bool ChunkedDownloader::Run(std::string &error)
{
    std::vector<std::uint64_t> sizes;
    sizes.reserve(config_.files.size());
    std::uint64_t total_bytes = 0;

    std::uint64_t enabled_files = 0;
    for (const SyncEntry &entry : config_.files)
    {
        if (!entry.sync)
            continue;
        ObjectInfo info;
        if (!backend_.Stat(entry.key, info, error))
            return false;
        sizes.push_back(info.size);
        total_bytes += info.size;
        ++enabled_files;
    }

    progress_.Begin(total_bytes, enabled_files);
    Log("run start files=" + std::to_string(enabled_files) +
        " bytes=" + std::to_string(total_bytes) +
        " chunk=" + std::to_string(config_.options.chunk_size) +
        " threads=" + std::to_string(config_.options.threads));

    std::uint64_t index = 0;
    for (const SyncEntry &entry : config_.files)
    {
        if (!entry.sync)
            continue;
        if (token_.IsCancelled())
        {
            error = "cancelled";
            progress_.SetState(SyncState::Cancelling);
            return false;
        }
        if (!DownloadFile(entry, index++, error))
            return false;
    }

    progress_.SetState(SyncState::Completed);
    return true;
}

bool ChunkedDownloader::DownloadFile(const SyncEntry &entry, std::uint64_t index,
                                     std::string &error)
{
    const std::string &key = entry.key;
    const std::filesystem::path target = config_.options.root / entry.dest;
    const std::filesystem::path part = std::filesystem::path(target.string() + ".part");
    const std::filesystem::path bitmap_path =
        std::filesystem::path(part.string() + ".bitmap");

    std::error_code ec;
    std::filesystem::create_directories(target.parent_path(), ec);

    ObjectInfo info;
    if (!backend_.Stat(key, info, error))
        return false;

    progress_.FileStarted(index);
    const auto file_start = std::chrono::steady_clock::now();
    Log("file start key=" + key + " size=" + std::to_string(info.size) +
        " chunks=" + std::to_string((info.size + config_.options.chunk_size - 1) /
                                    config_.options.chunk_size));

    if (entry.sha256 && std::filesystem::exists(target, ec))
    {
        std::string hash_error;
        const std::string existing = Sha256::FileHex(PathString(target), hash_error);
        if (hash_error.empty() && existing == *entry.sha256)
        {
            progress_.AddBytes(info.size);
            progress_.FileFinished();
            Log("file skipped (sha match) key=" + key);
            return true;
        }
    }

    const std::uint64_t chunk_size = config_.options.chunk_size;
    const std::uint64_t chunks = (info.size + chunk_size - 1) / chunk_size;

    std::vector<std::uint8_t> bitmap;
    if (!LoadBitmap(PathString(bitmap_path), chunks, bitmap))
        bitmap.assign(static_cast<std::size_t>(chunks), 0);

    UniqueFd fd(::open(part.c_str(), O_CREAT | O_RDWR, 0644));
    if (!fd)
    {
        error = "cannot open temp file: " + PathString(part);
        return false;
    }
    if (::ftruncate(fd.Get(), static_cast<off_t>(info.size)) != 0)
    {
        error = "cannot size temp file: " + PathString(part);
        return false;
    }

    ChunkPool buffers(static_cast<std::size_t>(chunk_size),
                      config_.options.buffer_chunks);
    std::atomic<std::uint64_t> next{0};
    std::atomic<bool> failed{false};
    std::mutex error_mutex;
    std::mutex bitmap_mutex;
    std::string thread_error;
    std::atomic<std::uint64_t> last_progress_ns{
        static_cast<std::uint64_t>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(
                std::chrono::steady_clock::now().time_since_epoch())
                .count())};
    std::atomic<bool> finished{false};

    const unsigned workers = std::max(
        1u, std::min<unsigned>(config_.options.threads,
                               static_cast<unsigned>(std::max<std::uint64_t>(chunks, 1))));

    auto worker = [&]() {
        while (!failed.load(std::memory_order_relaxed) && !token_.IsCancelled())
        {
            const std::uint64_t chunk = next.fetch_add(1, std::memory_order_relaxed);
            if (chunk >= chunks)
                return;
            if (bitmap[static_cast<std::size_t>(chunk)] != 0)
                continue;

            std::unique_ptr<std::byte[]> buffer;
            while (!buffer)
            {
                if (failed.load(std::memory_order_relaxed) || token_.IsCancelled())
                    return;
                buffer = buffers.TryAcquire();
                if (!buffer)
                    std::this_thread::sleep_for(std::chrono::milliseconds(1));
            }

            const std::uint64_t offset = chunk * chunk_size;
            const std::uint64_t length = std::min(chunk_size, info.size - offset);
            std::string read_error;
            bool read_ok = false;
            const unsigned attempts = config_.options.retries + 1;
            for (unsigned attempt = 0; attempt < attempts; ++attempt)
            {
                if (token_.IsCancelled() || failed.load(std::memory_order_relaxed))
                    break;
                const auto chunk_start = std::chrono::steady_clock::now();
                read_error.clear();
                read_ok = backend_.ReadRange(
                    key, offset,
                    std::span<std::byte>(buffer.get(),
                                         static_cast<std::size_t>(length)),
                    read_error);
                const auto chunk_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                    std::chrono::steady_clock::now() - chunk_start);
                if (read_ok)
                {
                    if (chunk_ms.count() >= static_cast<long long>(
                                                config_.options.slow_chunk_ms))
                    {
                        Log("slow chunk key=" + key + " off=" +
                            std::to_string(offset) + " len=" +
                            std::to_string(length) + " ms=" +
                            std::to_string(chunk_ms.count()));
                    }
                    break;
                }
                Log("chunk error key=" + key + " off=" + std::to_string(offset) +
                    " attempt=" + std::to_string(attempt + 1) + "/" +
                    std::to_string(attempts) + " ms=" +
                    std::to_string(chunk_ms.count()) + " err=" + read_error);
                if (attempt + 1 < attempts)
                {
                    const unsigned backoff = config_.options.retry_backoff_ms *
                                             (attempt + 1);
                    std::this_thread::sleep_for(std::chrono::milliseconds(backoff));
                }
            }

            if (!read_ok)
            {
                buffers.Release(std::move(buffer));
                std::lock_guard lock(error_mutex);
                if (thread_error.empty())
                    thread_error = read_error.empty() ? "read failed" : read_error;
                failed.store(true, std::memory_order_relaxed);
                return;
            }

            std::size_t written_total = 0;
            while (written_total < length)
            {
                const ssize_t written = ::pwrite(
                    fd.Get(), buffer.get() + written_total,
                    static_cast<std::size_t>(length - written_total),
                    static_cast<off_t>(offset + written_total));
                if (written <= 0)
                {
                    if (written < 0 && errno == EINTR)
                        continue;
                    buffers.Release(std::move(buffer));
                    std::lock_guard lock(error_mutex);
                    if (thread_error.empty())
                        thread_error = "write error at chunk " + std::to_string(chunk);
                    failed.store(true, std::memory_order_relaxed);
                    return;
                }
                written_total += static_cast<std::size_t>(written);
            }
            buffers.Release(std::move(buffer));

            {
                std::lock_guard lock(bitmap_mutex);
                bitmap[static_cast<std::size_t>(chunk)] = 1;
                SaveBitmap(PathString(bitmap_path), bitmap);
            }
            last_progress_ns.store(
                static_cast<std::uint64_t>(
                    std::chrono::duration_cast<std::chrono::nanoseconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count()),
                std::memory_order_relaxed);
            progress_.AddBytes(length);
        }
    };

    std::jthread monitor([&]() {
        const auto stall_ns =
            std::chrono::seconds(config_.options.stall_seconds);
        auto last_stall = std::chrono::steady_clock::now() -
                          std::chrono::seconds(config_.options.stall_seconds);
        while (!finished.load(std::memory_order_relaxed))
        {
            std::this_thread::sleep_for(std::chrono::milliseconds(500));
            if (finished.load(std::memory_order_relaxed) || failed.load() ||
                token_.IsCancelled())
                break;
            const auto now = std::chrono::steady_clock::now();
            const auto last = std::chrono::steady_clock::time_point(
                std::chrono::nanoseconds(static_cast<std::int64_t>(
                    last_progress_ns.load(std::memory_order_relaxed))));
            if (now - last >= stall_ns && now - last_stall >= stall_ns)
            {
                Log("stall key=" + key + " no_progress_ms=" +
                    std::to_string(std::chrono::duration_cast<std::chrono::milliseconds>(
                                       now - last)
                                       .count()) +
                    " next_chunk=" +
                    std::to_string(std::min<std::uint64_t>(next.load(), chunks)) +
                    "/" + std::to_string(chunks));
                last_stall = now;
            }
        }
    });

    std::vector<std::jthread> threads;
    threads.reserve(workers);
    for (unsigned i = 0; i < workers; ++i)
        threads.emplace_back(worker);
    for (auto &thread : threads)
        thread.join();
    finished.store(true, std::memory_order_relaxed);
    monitor.join();

    if (token_.IsCancelled())
    {
        progress_.SetState(SyncState::Cancelling);
        error = "cancelled";
        return false;
    }
    if (failed.load(std::memory_order_relaxed))
    {
        error = thread_error.empty() ? "download failed" : thread_error;
        return false;
    }

    if (::fsync(fd.Get()) != 0)
    {
        error = "fsync failed: " + PathString(part);
        return false;
    }

    if (config_.options.verify_sha256 && entry.sha256)
    {
        std::string hash_error;
        const std::string actual = Sha256::FileHex(PathString(part), hash_error);
        if (!hash_error.empty())
        {
            error = hash_error;
            return false;
        }
        if (actual != *entry.sha256)
        {
            error = "sha256 mismatch for " + entry.key;
            return false;
        }
    }

    std::filesystem::rename(part, target, ec);
    if (ec)
    {
        error = "cannot replace target " + PathString(target) + ": " + ec.message();
        return false;
    }
    std::filesystem::remove(bitmap_path, ec);
    progress_.FileFinished();
    const auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - file_start);
    Log("file done key=" + key + " ms=" + std::to_string(elapsed.count()) +
        " bytes=" + std::to_string(info.size) +
        " MBps=" +
        std::to_string(elapsed.count() > 0
                           ? (static_cast<double>(info.size) / 1048576.0) /
                                 (static_cast<double>(elapsed.count()) / 1000.0)
                           : 0.0));
    return true;
}

} // namespace bucket_sync
