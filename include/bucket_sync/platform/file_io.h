#pragma once

#include "bucket_sync/result.h"

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <span>

namespace bucket_sync::platform
{

enum class FileOpenMode
{
    ReadOnly,
    ReadWriteCreate,
    WriteOnlyCreateTruncate,
};

// Move-only OS file handle. The libuv implementation keeps uv_file private so
// business modules do not depend on the platform library.
class FileHandle
{
public:
    FileHandle() = default;
    explicit FileHandle(int native) : native_(native) {}
    ~FileHandle();

    FileHandle(const FileHandle &) = delete;
    FileHandle &operator=(const FileHandle &) = delete;
    FileHandle(FileHandle &&other) noexcept;
    FileHandle &operator=(FileHandle &&other) noexcept;

    [[nodiscard]] int Native() const noexcept { return native_; }
    [[nodiscard]] int Get() const noexcept { return native_; }
    [[nodiscard]] bool Valid() const noexcept { return native_ >= 0; }
    explicit operator bool() const noexcept { return Valid(); }
    [[nodiscard]] int Release() noexcept;
    void Reset(int native = -1) noexcept;

private:
    int native_ = -1;
};

[[nodiscard]] Result<FileHandle> OpenFile(const std::filesystem::path &path,
                                          FileOpenMode mode);
[[nodiscard]] Result<std::size_t>
ReadAt(const FileHandle &file, std::uint64_t offset,
       std::span<std::byte> out);
[[nodiscard]] Result<void>
WriteAt(const FileHandle &file, std::uint64_t offset,
        std::span<const std::byte> bytes);
[[nodiscard]] Result<void> Truncate(const FileHandle &file,
                                    std::uint64_t size);
[[nodiscard]] Result<void> SyncFile(const FileHandle &file);
// Makes a directory namespace durable after rename/create. Platforms without
// an equivalent primitive must fail closed rather than silently succeed.
[[nodiscard]] Result<void> SyncDirectory(const std::filesystem::path &path);
[[nodiscard]] Result<std::uint64_t> FileSize(const FileHandle &file);
[[nodiscard]] Result<void> ExchangeDirectories(
    const std::filesystem::path &left, const std::filesystem::path &right);

} // namespace bucket_sync::platform
