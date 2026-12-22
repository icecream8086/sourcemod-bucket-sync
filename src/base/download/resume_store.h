#pragma once

#include "bucket_sync/platform/file_io.h"

#include <array>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <span>
#include <string>
#include <vector>

namespace bucket_sync
{

using ChunkDigest = std::array<std::byte, 32>;

// Fixed-width digest table next to a .part file. Records are written at fixed
// offsets so workers never rewrite the whole table.
class DigestStore
{
public:
    [[nodiscard]] bool Open(const std::string &path, std::uint64_t chunk_size,
                            std::uint64_t chunks, std::vector<ChunkDigest> &slots,
                            std::string &error, bool &fresh);
    [[nodiscard]] bool Write(std::uint64_t chunk, const ChunkDigest &digest,
                             std::string &error);
    [[nodiscard]] bool Sync(std::string &error);

private:
    platform::FileHandle fd_;
};

// Optional fast-start marker: a bit is set only after data and digest were
// fsynced. Missing/torn markers only cost a re-hash.
class DurableStore
{
public:
    [[nodiscard]] bool Open(const std::string &path, std::uint64_t chunks,
                            std::string &error);
    [[nodiscard]] bool IsDurable(std::uint64_t chunk) const;
    [[nodiscard]] bool Reset(std::string &error);
    [[nodiscard]] bool Clear(const std::vector<std::uint64_t> &chunks,
                             std::string &error);
    [[nodiscard]] bool Mark(const std::vector<std::uint64_t> &chunks,
                            std::string &error);
    [[nodiscard]] bool Sync(std::string &error);

private:
    platform::FileHandle fd_;
    std::vector<std::uint8_t> bitmap_;
};

struct DigestRecord
{
    std::uint64_t chunk = 0;
    ChunkDigest digest{};
};

class DigestQueue
{
public:
    explicit DigestQueue(std::size_t capacity);
    [[nodiscard]] bool Push(const DigestRecord &value);
    [[nodiscard]] bool Pop(DigestRecord &value);
    void Close();

private:
    std::mutex mutex_;
    std::condition_variable room_;
    std::condition_variable item_;
    std::vector<DigestRecord> items_;
    std::size_t capacity_ = 0;
    std::size_t head_ = 0;
    std::size_t tail_ = 0;
    std::size_t size_ = 0;
    bool closed_ = false;
};

[[nodiscard]] bool IsZeroDigest(const ChunkDigest &digest);

// Positional IO used by the chunk verifier and the stores above.
[[nodiscard]] bool ReadAt(const platform::FileHandle &fd, std::span<std::byte> data,
                          std::uint64_t offset);
[[nodiscard]] bool WriteAt(const platform::FileHandle &fd, std::span<const std::byte> data,
                           std::uint64_t offset);

} // namespace bucket_sync
