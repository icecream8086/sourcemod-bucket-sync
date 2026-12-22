#include "bucket_sync/platform/file_io.h"

#include <uv.h>

#include <algorithm>
#include <cerrno>
#include <climits>
#include <cstring>
#include <string>
#include <string_view>
#include <utility>

#if defined(__linux__)
#include <fcntl.h>
#include <sys/syscall.h>
#include <unistd.h>
#endif

namespace bucket_sync::platform
{
namespace
{

std::string Utf8Path(const std::filesystem::path &path)
{
#if defined(_WIN32)
    const std::u8string text = path.u8string();
    return std::string(reinterpret_cast<const char *>(text.data()), text.size());
#else
    return path.string();
#endif
}

tl::unexpected<Error> UvFailure(std::string_view operation, int code)
{
    return Fail(ErrorKind::Io, std::string(operation) + ": " +
                                  uv_strerror(code));
}

void CloseNative(int native) noexcept
{
    if (native < 0)
        return;
    uv_fs_t request{};
    (void)uv_fs_close(nullptr, &request, native, nullptr);
    uv_fs_req_cleanup(&request);
}

} // namespace

FileHandle::~FileHandle()
{
    CloseNative(native_);
}

FileHandle::FileHandle(FileHandle &&other) noexcept : native_(other.native_)
{
    other.native_ = -1;
}

FileHandle &FileHandle::operator=(FileHandle &&other) noexcept
{
    if (this != &other)
    {
        CloseNative(native_);
        native_ = other.native_;
        other.native_ = -1;
    }
    return *this;
}

int FileHandle::Release() noexcept
{
    const int native = native_;
    native_ = -1;
    return native;
}

void FileHandle::Reset(int native) noexcept
{
    if (native_ != native)
    {
        CloseNative(native_);
        native_ = native;
    }
}

Result<FileHandle> OpenFile(const std::filesystem::path &path,
                            FileOpenMode mode)
{
    const std::string name = Utf8Path(path);
    int flags = UV_FS_O_RDONLY;
    if (mode == FileOpenMode::ReadWriteCreate)
        flags = UV_FS_O_RDWR | UV_FS_O_CREAT;
    else if (mode == FileOpenMode::WriteOnlyCreateTruncate)
        flags = UV_FS_O_WRONLY | UV_FS_O_CREAT | UV_FS_O_TRUNC;
    uv_fs_t request{};
    const int result =
        uv_fs_open(nullptr, &request, name.c_str(), flags, 0644, nullptr);
    uv_fs_req_cleanup(&request);
    if (result < 0)
        return UvFailure("open " + path.string(), result);
    return FileHandle(result);
}

Result<std::size_t> ReadAt(const FileHandle &file, std::uint64_t offset,
                           std::span<std::byte> out)
{
    if (!file.Valid())
        return Fail(ErrorKind::InvalidArgument, "invalid file handle");
    if (out.empty())
        return std::size_t{0};
    if (offset > static_cast<std::uint64_t>(INT64_MAX))
        return Fail(ErrorKind::InvalidArgument, "file offset overflow");
    if (out.size() > static_cast<std::size_t>(INT_MAX))
        return Fail(ErrorKind::InvalidArgument, "read buffer too large");

    uv_buf_t buffer{};
    buffer.base = reinterpret_cast<char *>(out.data());
    buffer.len = out.size();
    uv_fs_t request{};
    const int result = uv_fs_read(
        nullptr, &request, file.Native(), &buffer, 1,
        static_cast<int64_t>(offset), nullptr);
    uv_fs_req_cleanup(&request);
    if (result < 0)
        return UvFailure("read file", result);
    return static_cast<std::size_t>(result);
}

Result<void> WriteAt(const FileHandle &file, std::uint64_t offset,
                     std::span<const std::byte> bytes)
{
    if (!file.Valid())
        return Fail(ErrorKind::InvalidArgument, "invalid file handle");
    std::size_t written = 0;
    while (written < bytes.size())
    {
        const std::span<const std::byte> rest = bytes.subspan(written);
        if (rest.size() > static_cast<std::size_t>(INT_MAX))
            return Fail(ErrorKind::InvalidArgument, "write buffer too large");
        if (offset + written > static_cast<std::uint64_t>(INT64_MAX))
            return Fail(ErrorKind::InvalidArgument, "file offset overflow");
        uv_buf_t buffer{};
        buffer.base = reinterpret_cast<char *>(
            const_cast<std::byte *>(rest.data()));
        buffer.len = rest.size();
        uv_fs_t request{};
        const int result = uv_fs_write(
            nullptr, &request, file.Native(), &buffer, 1,
            static_cast<int64_t>(offset + written), nullptr);
        uv_fs_req_cleanup(&request);
        if (result == UV_EINTR)
            continue;
        if (result < 0)
            return UvFailure("write file", result);
        if (result == 0)
            return Fail(ErrorKind::Io, "write file: no progress");
        written += static_cast<std::size_t>(result);
    }
    return {};
}

Result<void> Truncate(const FileHandle &file, std::uint64_t size)
{
    if (!file.Valid())
        return Fail(ErrorKind::InvalidArgument, "invalid file handle");
    if (size > static_cast<std::uint64_t>(INT64_MAX))
        return Fail(ErrorKind::InvalidArgument, "file size overflow");
    uv_fs_t request{};
    const int result = uv_fs_ftruncate(
        nullptr, &request, file.Native(), static_cast<int64_t>(size), nullptr);
    uv_fs_req_cleanup(&request);
    if (result < 0)
        return UvFailure("truncate file", result);
    return {};
}

Result<void> SyncFile(const FileHandle &file)
{
    if (!file.Valid())
        return Fail(ErrorKind::InvalidArgument, "invalid file handle");
    uv_fs_t request{};
    const int result =
        uv_fs_fsync(nullptr, &request, file.Native(), nullptr);
    uv_fs_req_cleanup(&request);
    if (result < 0)
        return UvFailure("sync file", result);
    return {};
}

Result<void> SyncDirectory(const std::filesystem::path &path)
{
#if defined(_WIN32)
    // Windows has no POSIX directory fsync. Until a Windows-specific
    // durability protocol is implemented and checked against the crash model,
    // fail closed instead of silently weakening the publication guarantees.
    (void)path;
    return Fail(ErrorKind::Internal,
                "directory durability is not implemented on Windows");
#else
    const std::string name = Utf8Path(path);
    uv_fs_t request{};
    const int opened =
        uv_fs_open(nullptr, &request, name.c_str(), UV_FS_O_RDONLY, 0, nullptr);
    uv_fs_req_cleanup(&request);
    if (opened < 0)
        return UvFailure("open directory " + path.string(), opened);
    const int result = uv_fs_fsync(nullptr, &request, opened, nullptr);
    uv_fs_req_cleanup(&request);
    uv_fs_t close_request{};
    (void)uv_fs_close(nullptr, &close_request, opened, nullptr);
    uv_fs_req_cleanup(&close_request);
    if (result < 0)
        return UvFailure("sync directory " + path.string(), result);
    return {};
#endif
}

Result<std::uint64_t> FileSize(const FileHandle &file)
{
    if (!file.Valid())
        return Fail(ErrorKind::InvalidArgument, "invalid file handle");
    uv_fs_t request{};
    const int result =
        uv_fs_fstat(nullptr, &request, file.Native(), nullptr);
    const std::uint64_t size =
        result >= 0 ? static_cast<std::uint64_t>(request.statbuf.st_size) : 0;
    uv_fs_req_cleanup(&request);
    if (result < 0)
        return UvFailure("stat file", result);
    return size;
}

Result<void> ExchangeDirectories(const std::filesystem::path &left,
                                 const std::filesystem::path &right)
{
#if defined(__linux__) && defined(SYS_renameat2)
    const std::string left_name = Utf8Path(left);
    const std::string right_name = Utf8Path(right);
    const long result =
        ::syscall(SYS_renameat2, AT_FDCWD, left_name.c_str(), AT_FDCWD,
                  right_name.c_str(), 1u << 1u);
    if (result == 0)
        return {};
    return Fail(ErrorKind::Io,
                "cannot atomically exchange " + left.string() + " and " +
                    right.string() + ": " + std::strerror(errno));
#else
    (void)left;
    (void)right;
    return Fail(ErrorKind::Internal,
                "atomic directory exchange is not supported on this platform");
#endif
}

} // namespace bucket_sync::platform
