#pragma once

#include "bucket_sync/result.h"

#include <cstdint>
#include <memory>
#include <span>
#include <string_view>

namespace bucket_sync
{

// Sequential byte stream. EOF is Read() returning 0 without an error.
class ByteStream
{
public:
    virtual ~ByteStream() = default;
    [[nodiscard]] virtual Result<std::size_t>
    Read(std::span<std::byte> out) = 0;
};

// Random-access byte stream behind one sync entry. Object keys are backed by
// the storage backend; resolved remote URLs are backed by HTTP range requests.
// Size() is allowed to probe the network once and is then cached.
class ByteSource
{
public:
    virtual ~ByteSource() = default;

    [[nodiscard]] virtual std::string_view Name() const = 0;
    [[nodiscard]] virtual Result<std::uint64_t> Size() = 0;
    [[nodiscard]] virtual Result<void>
    ReadRange(std::uint64_t offset, std::span<std::byte> out) = 0;

    // Preferred true streaming path. Object keys return an OpenDAL reader;
    // sources that only support ranges return nullptr and set error.
    [[nodiscard]] virtual std::unique_ptr<ByteStream>
    OpenStream(std::string *error = nullptr)
    {
        if (error != nullptr)
            *error = "streaming is not supported by this source";
        return nullptr;
    }

    // Optional strong identity (etag/version). Empty means "unknown"; callers
    // must not resume a partial archive without one.
    [[nodiscard]] virtual std::string Identity() const
    {
        return std::string(Name());
    }
};

} // namespace bucket_sync
