#pragma once

#include "bucket_sync/config.h"

#include <cstddef>
#include <cstdint>
#include <memory>
#include <span>
#include <string>
#include <string_view>

namespace bucket_sync
{

struct ObjectInfo
{
    std::uint64_t size = 0;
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
};

// Creates the backend described by [storage]. Returns nullptr and fills error
// when the backend type is unsupported or the native library is unavailable.
[[nodiscard]] std::unique_ptr<StorageBackend> CreateBackend(const StorageConfig &config,
                                                            std::string &error);

} // namespace bucket_sync
