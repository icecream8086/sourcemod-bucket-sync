#include "resume_store.h"

#include "bucket_sync/platform/file_io.h"

#include <algorithm>
#include <span>

namespace bucket_sync
{

constexpr std::array<std::byte, 4> kChunkDigestMagic{
    std::byte{0x42}, std::byte{0x53}, std::byte{0x48}, std::byte{0x31}};
constexpr std::size_t kDigestHeaderSize = 4 + 8 + 8;

void PutLe64(std::span<std::byte, 8> out, std::uint64_t value)
{
    for (unsigned i = 0; i < 8; ++i)
        out[i] = static_cast<std::byte>(value >> (i * 8));
}

std::uint64_t ReadLe64(std::span<const std::byte, 8> in)
{
    std::uint64_t value = 0;
    for (unsigned i = 0; i < 8; ++i)
        value |= static_cast<std::uint64_t>(std::to_integer<unsigned>(in[i]))
                 << (i * 8);
    return value;
}

bool ReadAt(const platform::FileHandle &fd, std::span<std::byte> bytes,
            std::uint64_t offset)
{
    std::size_t done = 0;
    while (done < bytes.size())
    {
        const auto chunk = bytes.subspan(done);
        const auto read =
            platform::ReadAt(fd, offset + done, chunk);
        if (!read || *read == 0)
            return false;
        done += *read;
    }
    return true;
}

bool WriteAt(const platform::FileHandle &fd, std::span<const std::byte> bytes,
             std::uint64_t offset)
{
    return platform::WriteAt(fd, offset, bytes).has_value();
}

bool DigestStore::Open(const std::string &path, std::uint64_t chunk_size,
                       std::uint64_t chunks, std::vector<ChunkDigest> &slots,
                       std::string &error, bool &fresh)
{
    auto opened = platform::OpenFile(
        path, platform::FileOpenMode::ReadWriteCreate);
    if (!opened)
    {
        error = "cannot open digest sidecar: " + path;
        return false;
    }
    fd_ = std::move(*opened);

    const auto file_size = platform::FileSize(fd_);
    if (!file_size)
    {
        error = "cannot stat digest sidecar: " + path;
        return false;
    }
    const std::uint64_t wanted =
        kDigestHeaderSize + chunks * static_cast<std::uint64_t>(32);
    bool valid = *file_size >= wanted;
    if (valid)
    {
        std::array<std::byte, kDigestHeaderSize> header{};
        valid = ReadAt(fd_, std::span<std::byte>(header), 0) &&
                std::equal(kChunkDigestMagic.begin(), kChunkDigestMagic.end(),
                           header.begin()) &&
                ReadLe64(std::span(header).subspan<4, 8>()) == chunk_size &&
                ReadLe64(std::span(header).subspan<12, 8>()) == chunks;
    }

    std::vector<ChunkDigest> loaded(
        static_cast<std::size_t>(chunks), ChunkDigest{});
    fresh = !valid;
    if (!valid)
    {
        if (!platform::Truncate(fd_, wanted))
        {
            error = "cannot resize digest sidecar: " + path;
            return false;
        }
        std::array<std::byte, kDigestHeaderSize> header{};
        std::copy(kChunkDigestMagic.begin(), kChunkDigestMagic.end(),
                  header.begin());
        PutLe64(std::span(header).subspan<4, 8>(), chunk_size);
        PutLe64(std::span(header).subspan<12, 8>(), chunks);
        if (!WriteAt(fd_, std::span<const std::byte>(header), 0) || !Sync(error))
        {
            error = "cannot initialize digest sidecar: " + path;
            return false;
        }
        slots = std::move(loaded);
        return true;
    }

    for (std::size_t i = 0; i < loaded.size(); ++i)
    {
        if (!ReadAt(fd_, std::span<std::byte>(loaded[i]),
                    kDigestHeaderSize + i * 32))
        {
            error = "cannot read digest record " + std::to_string(i);
            return false;
        }
    }
    slots = std::move(loaded);
    return true;
}

bool DigestStore::Write(std::uint64_t chunk, const ChunkDigest &digest,
                        std::string &error)
{
    if (!fd_)
    {
        error = "digest sidecar is not open";
        return false;
    }
    if (!WriteAt(fd_, std::span<const std::byte>(digest),
                 kDigestHeaderSize + chunk * 32))
    {
        error = "cannot write digest record " + std::to_string(chunk);
        return false;
    }
    return true;
}

bool DigestStore::Sync(std::string &error)
{
    if (!platform::SyncFile(fd_))
    {
        error = "cannot fsync digest sidecar";
        return false;
    }
    return true;
}

bool DurableStore::Open(const std::string &path, std::uint64_t chunks,
                        std::string &error)
{
    auto opened = platform::OpenFile(
        path, platform::FileOpenMode::ReadWriteCreate);
    if (!opened)
    {
        error = "cannot open durable marker: " + path;
        return false;
    }
    fd_ = std::move(*opened);
    bitmap_.assign(static_cast<std::size_t>(chunks), 0);
    const auto file_size = platform::FileSize(fd_);
    if (!file_size)
    {
        error = "cannot stat durable marker: " + path;
        return false;
    }
    if (*file_size != chunks)
    {
        if (!platform::Truncate(fd_, chunks) || !Sync(error))
        {
            error = "cannot initialize durable marker: " + path;
            return false;
        }
        return true;
    }
    if (chunks > 0 && !ReadAt(fd_, std::as_writable_bytes(std::span(bitmap_)), 0))
    {
        error = "cannot read durable marker: " + path;
        return false;
    }
    return true;
}

bool DurableStore::IsDurable(std::uint64_t chunk) const
{
    return chunk < bitmap_.size() &&
           bitmap_[static_cast<std::size_t>(chunk)] != 0;
}

bool DurableStore::Reset(std::string &error)
{
    std::fill(bitmap_.begin(), bitmap_.end(), std::uint8_t{0});
    if (!bitmap_.empty() &&
        !WriteAt(fd_, std::as_bytes(std::span(bitmap_)), 0))
    {
        error = "cannot reset durable marker";
        return false;
    }
    return Sync(error);
}

bool DurableStore::Clear(const std::vector<std::uint64_t> &chunks,
                         std::string &error)
{
    bool changed = false;
    for (const auto chunk : chunks)
    {
        if (chunk < bitmap_.size() &&
            bitmap_[static_cast<std::size_t>(chunk)] != 0)
        {
            bitmap_[static_cast<std::size_t>(chunk)] = 0;
            changed = true;
        }
    }
    if (!changed)
        return true;
    if (!bitmap_.empty() &&
        !WriteAt(fd_, std::as_bytes(std::span(bitmap_)), 0))
    {
        error = "cannot clear durable marker";
        return false;
    }
    return Sync(error);
}

bool DurableStore::Mark(const std::vector<std::uint64_t> &chunks,
                        std::string &error)
{
    bool changed = false;
    for (const auto chunk : chunks)
    {
        if (chunk < bitmap_.size() &&
            bitmap_[static_cast<std::size_t>(chunk)] == 0)
        {
            bitmap_[static_cast<std::size_t>(chunk)] = 1;
            changed = true;
        }
    }
    if (!changed)
        return true;
    if (!bitmap_.empty() &&
        !WriteAt(fd_, std::as_bytes(std::span(bitmap_)), 0))
    {
        error = "cannot write durable marker";
        return false;
    }
    return Sync(error);
}

bool DurableStore::Sync(std::string &error)
{
    if (!platform::SyncFile(fd_))
    {
        error = "cannot fsync durable marker";
        return false;
    }
    return true;
}

DigestQueue::DigestQueue(std::size_t capacity)
    : items_(capacity), capacity_(capacity)
{
}

bool DigestQueue::Push(const DigestRecord &value)
{
    std::unique_lock lock(mutex_);
    room_.wait(lock, [&] { return closed_ || size_ < capacity_; });
    if (closed_)
        return false;
    items_[tail_] = value;
    tail_ = (tail_ + 1) % capacity_;
    ++size_;
    item_.notify_one();
    return true;
}

bool DigestQueue::Pop(DigestRecord &value)
{
    std::unique_lock lock(mutex_);
    item_.wait(lock, [&] { return closed_ || size_ > 0; });
    if (size_ == 0)
        return false;
    value = items_[head_];
    head_ = (head_ + 1) % capacity_;
    --size_;
    room_.notify_one();
    return true;
}

void DigestQueue::Close()
{
    std::lock_guard lock(mutex_);
    closed_ = true;
    room_.notify_all();
    item_.notify_all();
}

bool IsZeroDigest(const ChunkDigest &digest)
{
    for (const auto byte : digest)
    {
        if (byte != std::byte{0})
            return false;
    }
    return true;
}

} // namespace bucket_sync
