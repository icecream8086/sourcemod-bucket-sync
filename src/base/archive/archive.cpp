#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include "bucket_sync/archive.h"
#include "bucket_sync/guarded_task.h"
#include "bucket_sync/unique_fd.h"

#include <archive.h>
#include <archive_entry.h>
#include <zlib.h>
#include <zstd.h>

#include <atomic>
#include <cerrno>
#include <condition_variable>
#include <cstring>
#include <deque>
#include <fcntl.h>
#include <locale.h>
#include <mutex>
#include <string_view>
#include <thread>
#include <unistd.h>
#include <vector>

namespace bucket_sync
{
namespace
{

// libarchive converts archive-header names to the process/thread locale. srcds
// commonly runs with LC_ALL=C, where UTF-8 pax names fail with "Pathname can't
// be converted from UTF-8 to current locale". Keep the UTF-8 thread locale
// local to the extraction worker so the game/SourceMod global locale is
// untouched.
class ScopedUtf8Locale
{
public:
    ScopedUtf8Locale()
    {
        locale_ = newlocale(LC_ALL_MASK, "C.UTF-8", nullptr);
        if (locale_ != nullptr)
            previous_ = uselocale(locale_);
    }

    ~ScopedUtf8Locale()
    {
        if (previous_ != nullptr)
            uselocale(previous_);
        if (locale_ != nullptr)
            freelocale(locale_);
    }

    ScopedUtf8Locale(const ScopedUtf8Locale &) = delete;
    ScopedUtf8Locale &operator=(const ScopedUtf8Locale &) = delete;

private:
    locale_t locale_ = nullptr;
    locale_t previous_ = nullptr;
};

std::string ArchiveError(struct archive *a)
{
    const char *message = archive_error_string(a);
    return message ? message : "unknown libarchive error";
}

} // namespace

std::string ArchiveStackVersion()
{
    return std::string(archive_version_string()) + " | zstd " +
           ZSTD_versionString() + " | zlib " + zlibVersion();
}

struct ArchiveExtractor::Impl
{
    Impl(std::filesystem::path destination, std::string raw_filename,
         std::uint64_t queue_bytes)
        : destination_(std::move(destination)),
          raw_filename_(std::move(raw_filename)),
          queue_limit_(static_cast<std::size_t>(
              std::max<std::uint64_t>(1, queue_bytes)))
    {
        std::error_code ec;
        std::filesystem::create_directories(destination_, ec);
        if (ec)
        {
            SetError("cannot create staging directory " + destination_.string() +
                 ": " + ec.message());
            return;
        }
        worker_ = std::jthread([this] {
            RunGuarded("archive worker", [this] { Run(); },
                       [this](std::string_view message) {
                           SetError(std::string(message));
                       });
        });
    }

    ~Impl()
    {
        Cancel();
        (void)Finish();
    }

    bool Feed(std::span<const std::byte> bytes)
    {
        if (bytes.empty())
            return true;
        std::vector<std::byte> chunk(bytes.begin(), bytes.end());
        return FeedOwned(std::move(chunk));
    }

    std::vector<std::byte> AcquireBuffer(std::size_t size)
    {
        std::lock_guard lock(mutex_);
        if (!free_buffers_.empty())
        {
            std::vector<std::byte> buffer = std::move(free_buffers_.back());
            free_buffers_.pop_back();
            if (buffer.size() < size)
                buffer.resize(size);
            return buffer;
        }
        return std::vector<std::byte>(size);
    }

    bool FeedOwned(std::vector<std::byte> chunk)
    {
        if (chunk.empty())
            return true;

        std::unique_lock lock(mutex_);
        // At least one chunk must fit even when it is larger than the limit.
        space_cv_.wait(lock, [this, &chunk] {
            return cancelled_ || failed_ || producer_done_ ||
                   queued_bytes_ == 0 ||
                   queued_bytes_ + active_bytes_ + chunk.size() <= queue_limit_;
        });
        if (cancelled_ || failed_ || producer_done_)
            return false;
        queued_bytes_ += chunk.size();
        chunks_.push_back(std::move(chunk));
        data_cv_.notify_one();
        return true;
    }

    Result<void> Finish()
    {
        {
            std::lock_guard lock(mutex_);
            producer_done_ = true;
        }
        data_cv_.notify_all();
        space_cv_.notify_all();
        if (worker_.joinable())
            worker_.join();

        std::lock_guard lock(mutex_);
        if (failed_)
            return bucket_sync::Fail(error_.empty() ? "archive extraction failed"
                                                    : error_);
        if (cancelled_)
            return bucket_sync::Fail("archive extraction cancelled");
        return {};
    }

    void Cancel()
    {
        {
            std::lock_guard lock(mutex_);
            cancelled_ = true;
            producer_done_ = true;
        }
        data_cv_.notify_all();
        space_cv_.notify_all();
    }

    [[nodiscard]] std::size_t Entries() const
    {
        return entries_.load(std::memory_order_relaxed);
    }

private:
    static int OpenCallback(struct archive *, void *)
    {
        return ARCHIVE_OK;
    }

    static la_ssize_t ReadCallback(struct archive *, void *client_data,
                                   const void **buffer)
    {
        auto *self = static_cast<Impl *>(client_data);
        std::unique_lock lock(self->mutex_);
        self->data_cv_.wait(lock, [self] {
            return self->cancelled_ || self->failed_ ||
                   !self->chunks_.empty() || self->producer_done_;
        });
        if (self->cancelled_ || self->failed_)
            return -1;
        if (self->chunks_.empty())
        {
            *buffer = nullptr;
            return 0;
        }

        std::vector<std::byte> previous = std::move(self->active_chunk_);
        self->active_chunk_ = std::move(self->chunks_.front());
        self->chunks_.pop_front();
        self->queued_bytes_ -= self->active_chunk_.size();
        self->active_bytes_ += self->active_chunk_.size();
        // libarchive is done with the previous chunk once it asks for the next.
        if (!previous.empty())
        {
            self->active_bytes_ -= previous.size();
            self->free_buffers_.push_back(std::move(previous));
        }
        self->space_cv_.notify_all();
        *buffer = self->active_chunk_.data();
        return static_cast<la_ssize_t>(self->active_chunk_.size());
    }

    static int CloseCallback(struct archive *, void *)
    {
        return ARCHIVE_OK;
    }

    void SetError(std::string message)
    {
        {
            std::lock_guard lock(mutex_);
            if (!failed_)
                error_ = std::move(message);
            failed_ = true;
            producer_done_ = true;
        }
        data_cv_.notify_all();
        space_cv_.notify_all();
    }

    [[nodiscard]] bool ResolvePath(std::string_view name,
                                   std::filesystem::path &out)
    {
        if (name.empty())
        {
            SetError("archive entry has an empty path");
            return false;
        }
        const std::filesystem::path relative{std::string(name)};
        if (relative.is_absolute())
        {
            SetError("archive entry uses an absolute path: " + std::string(name));
            return false;
        }
        for (const auto &part : relative)
        {
            if (part == "..")
            {
                SetError("archive entry escapes the destination: " +
                     std::string(name));
                return false;
            }
        }
        out = destination_ / relative.lexically_normal();
        return true;
    }

    bool ExtractEntry(struct archive *a, struct archive_entry *entry)
    {
        std::string name;
        if (const char *raw = archive_entry_pathname(entry))
            name = raw;
        const auto filetype = archive_entry_filetype(entry);

        // Bare .zst/.gz streams are exposed by libarchive as "data".
        if (filetype == AE_IFREG && name == "data" && !raw_filename_.empty())
            name = raw_filename_;

        std::filesystem::path target;
        if (!ResolvePath(name, target))
            return false;

        if (archive_entry_symlink(entry) != nullptr)
        {
            SetError("archive entry is a symlink: " + name);
            return false;
        }
        if (archive_entry_hardlink(entry) != nullptr)
        {
            SetError("archive entry is a hardlink: " + name);
            return false;
        }

        if (filetype == AE_IFDIR)
        {
            std::error_code ec;
            std::filesystem::create_directories(target, ec);
            if (ec)
            {
                SetError("cannot create directory " + target.string() + ": " +
                     ec.message());
                return false;
            }
            return true;
        }
        if (filetype != AE_IFREG)
        {
            SetError("archive entry is not a regular file: " + name);
            return false;
        }

        std::error_code ec;
        if (!target.parent_path().empty())
            std::filesystem::create_directories(target.parent_path(), ec);
        if (ec)
        {
            SetError("cannot create parent of " + target.string() + ": " +
                 ec.message());
            return false;
        }

        UniqueFd fd(::open(target.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644));
        if (!fd)
        {
            SetError("cannot open " + target.string() + ": " + std::strerror(errno));
            return false;
        }

        bool ok = true;
        while (true)
        {
            const void *buffer = nullptr;
            std::size_t size = 0;
            la_int64_t offset = 0;
            const int status = archive_read_data_block(a, &buffer, &size, &offset);
            if (status == ARCHIVE_EOF)
                break;
            if (status != ARCHIVE_OK)
            {
                SetError("read " + name + ": " + ArchiveError(a));
                ok = false;
                break;
            }

            // libarchive hands us a pointer + size; this is the FFI boundary.
            // Cast narrowly and immediately convert to a bounded span.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wunsafe-buffer-usage-in-container"
            const std::span<const char> bytes(
                static_cast<const char *>(buffer), size);
#pragma clang diagnostic pop
            std::size_t written_total = 0;
            la_int64_t position = offset;
            while (ok && written_total < bytes.size())
            {
                const std::span<const char> chunk = bytes.subspan(written_total);
                const ssize_t written =
                    ::pwrite(fd.Get(), chunk.data(), chunk.size(),
                             static_cast<off_t>(position + written_total));
                if (written <= 0)
                {
                    SetError("write " + target.string() + ": " +
                         std::strerror(errno));
                    ok = false;
                    break;
                }
                written_total += static_cast<std::size_t>(written);
            }
            if (!ok)
                break;
        }

        if (!ok)
            return false;

        entries_.fetch_add(1, std::memory_order_relaxed);
        return true;
    }

    void Run()
    {
        ScopedUtf8Locale locale_guard;
        struct archive *a = archive_read_new();
        if (a == nullptr)
        {
            SetError("archive_read_new failed");
            return;
        }

        archive_read_support_filter_gzip(a);
        archive_read_support_filter_zstd(a);
        archive_read_support_format_tar(a);
        archive_read_support_format_zip(a);
        // raw is only valid for a bare .zst/.gz single-file stream. Enabling
        // it for tar modes would turn arbitrary bytes into a published "data"
        // file instead of failing the archive.
        if (!raw_filename_.empty())
            archive_read_support_format_raw(a);

        if (archive_read_open(a, this, OpenCallback, ReadCallback,
                              CloseCallback) != ARCHIVE_OK)
        {
            SetError("archive open: " + ArchiveError(a));
            archive_read_free(a);
            return;
        }

        while (true)
        {
            {
                std::lock_guard lock(mutex_);
                if (cancelled_ || failed_)
                    break;
            }
            struct archive_entry *entry = nullptr;
            const int status = archive_read_next_header(a, &entry);
            if (status == ARCHIVE_EOF)
                break;
            if (status != ARCHIVE_OK)
            {
                SetError("archive header: " + ArchiveError(a));
                break;
            }
            if (!ExtractEntry(a, entry))
                break;
        }

        archive_read_free(a);
    }

    std::filesystem::path destination_;
    std::string raw_filename_;

    mutable std::mutex mutex_;
    std::condition_variable data_cv_;
    std::condition_variable space_cv_;
    std::deque<std::vector<std::byte>> chunks_;
    std::vector<std::byte> active_chunk_;
    std::vector<std::vector<std::byte>> free_buffers_;
    std::size_t queued_bytes_ = 0;
    std::size_t active_bytes_ = 0;
    std::size_t queue_limit_ = 0;
    bool producer_done_ = false;
    bool cancelled_ = false;
    bool failed_ = false;
    std::string error_;
    std::atomic<std::size_t> entries_{0};
    std::jthread worker_;
};

ArchiveExtractor::ArchiveExtractor(std::filesystem::path destination,
                                   std::string raw_filename,
                                   std::uint64_t queue_bytes)
    : impl_(std::make_unique<Impl>(std::move(destination),
                                   std::move(raw_filename), queue_bytes))
{
}

ArchiveExtractor::~ArchiveExtractor() = default;

bool ArchiveExtractor::Feed(std::span<const std::byte> bytes)
{
    return impl_->Feed(bytes);
}

std::vector<std::byte> ArchiveExtractor::AcquireBuffer(std::size_t size)
{
    return impl_->AcquireBuffer(size);
}

bool ArchiveExtractor::FeedOwned(std::vector<std::byte> bytes)
{
    return impl_->FeedOwned(std::move(bytes));
}

Result<void> ArchiveExtractor::Finish()
{
    return impl_->Finish();
}

void ArchiveExtractor::Cancel()
{
    impl_->Cancel();
}

std::size_t ArchiveExtractor::Entries() const
{
    return impl_->Entries();
}

} // namespace bucket_sync
