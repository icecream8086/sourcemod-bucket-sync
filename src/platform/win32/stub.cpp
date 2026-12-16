#include "bucket_sync/platform/dynamic_library.h"
#include "bucket_sync/platform/file_io.h"
#include "bucket_sync/platform/memory_stats.h"

#include <string>
#include <utility>

namespace bucket_sync::platform
{
namespace
{

[[nodiscard]] tl::unexpected<Error> NotImplemented(const char *operation)
{
    return tl::make_unexpected(
        Error{std::string("Windows platform scaffold: ") + operation +
                  " is not implemented",
              0, 0, ErrorKind::Internal});
}

} // namespace

FileHandle::~FileHandle() = default;

int FileHandle::Release() noexcept
{
    return -1;
}

void FileHandle::Reset(int) noexcept {}

Result<FileHandle> OpenFile(const std::filesystem::path &,
                            FileOpenMode)
{
    return NotImplemented("OpenFile");
}

Result<std::size_t> ReadAt(const FileHandle &, std::uint64_t,
                           std::span<std::byte>)
{
    return NotImplemented("ReadAt");
}

Result<void> WriteAt(const FileHandle &, std::uint64_t,
                     std::span<const std::byte>)
{
    return NotImplemented("WriteAt");
}

Result<void> Truncate(const FileHandle &, std::uint64_t)
{
    return NotImplemented("Truncate");
}

Result<void> SyncFile(const FileHandle &)
{
    return NotImplemented("SyncFile");
}

Result<void> SyncDirectory(const std::filesystem::path &)
{
    return NotImplemented("SyncDirectory");
}

Result<std::uint64_t> FileSize(const FileHandle &)
{
    return NotImplemented("FileSize");
}

Result<void> ExchangeDirectories(const std::filesystem::path &,
                                 const std::filesystem::path &)
{
    return NotImplemented("ExchangeDirectories");
}

struct DynamicLibrary::Impl
{
};

DynamicLibrary::DynamicLibrary() = default;
DynamicLibrary::~DynamicLibrary() = default;
DynamicLibrary::DynamicLibrary(DynamicLibrary &&) noexcept = default;
DynamicLibrary &DynamicLibrary::operator=(DynamicLibrary &&) noexcept = default;

Result<DynamicLibrary> DynamicLibrary::Open(const std::filesystem::path &)
{
    return NotImplemented("DynamicLibrary::Open");
}

Result<void *> DynamicLibrary::Symbol(std::string_view) const
{
    return NotImplemented("DynamicLibrary::Symbol");
}

bool DynamicLibrary::Valid() const noexcept
{
    return false;
}

Result<std::filesystem::path> CurrentModulePath(const void *)
{
    return NotImplemented("CurrentModulePath");
}

Result<std::uint64_t> ResidentSetSizeBytes()
{
    return NotImplemented("ResidentSetSizeBytes");
}

std::optional<MemoryStats> ReadMemoryStats()
{
    return std::nullopt;
}

} // namespace bucket_sync::platform
