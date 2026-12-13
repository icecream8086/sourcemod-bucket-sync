#pragma once

#include "bucket_sync/byte_source.h"
#include "bucket_sync/config.h"

#include <cstddef>
#include <cstdint>
#include <memory>
#include <span>
#include <string>
#include <string_view>

namespace bucket_sync
{

struct ReaderTuning
{
    std::uint64_t concurrent = 2;
    std::uint64_t chunk = 8u * 1024u * 1024u;
    std::uint64_t prefetch = 8;
};

struct ObjectInfo
{
    std::uint64_t size = 0;
    // Optional source identity for resume decisions (OpenDAL etag/version).
    // Empty when the backend does not expose one.
    std::string etag;
    std::int64_t last_modified_ms = -1;
};

// Storage abstraction: S3/WebDAV via OpenDAL now, HTTP/SigV4 later. All methods
// are blocking and must only be called from worker threads.
class StorageBackend
{
public:
    virtual ~StorageBackend() = default;

    [[nodiscard]] virtual bool Stat(std::string_view key, ObjectInfo &info,
                                    std::string &error) = 0;

    // Reads exactly out.size() bytes at offset. Returns false on short read.
    [[nodiscard]] virtual bool ReadRange(std::string_view key, std::uint64_t offset,
                                         std::span<std::byte> out,
                                         std::string &error) = 0;

    // True streaming through OpenDAL's blocking reader. The backend owns
    // prefetch/concurrency/chunk sizing; the downloader must not reimplement
    // range scheduling when this succeeds.
    [[nodiscard]] virtual std::unique_ptr<ByteStream>
    OpenReader(std::string_view key, const ReaderTuning &tuning,
               std::string &error)
    {
        (void)key;
        (void)tuning;
        error = "this backend does not support streaming readers";
        return nullptr;
    }
};

// Creates the backend described by [storage]. Returns nullptr and fills error
// when the backend type is unsupported or the native library is unavailable.
[[nodiscard]] std::unique_ptr<StorageBackend> CreateBackend(const StorageConfig &config,
                                                            std::string &error);

} // namespace bucket_sync
