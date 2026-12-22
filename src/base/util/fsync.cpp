#include "fsync.h"

#include "bucket_sync/platform/file_io.h"

namespace bucket_sync
{
namespace
{

std::filesystem::path ParentOrDot(const std::filesystem::path &path)
{
    const std::filesystem::path parent = path.parent_path();
    return parent.empty() ? std::filesystem::path(".") : parent;
}

Error WithPrefix(Error error, const std::string &prefix)
{
    error.message = prefix + error.Format();
    return error;
}

} // namespace

Result<void> FsyncFile(const std::filesystem::path &path)
{
    Result<platform::FileHandle> file =
        platform::OpenFile(path, platform::FileOpenMode::ReadOnly);
    if (!file)
        return Fail(WithPrefix(
            file.error(), "cannot open for fsync: " + path.string() + ": "));
    Result<void> synced = platform::SyncFile(*file);
    if (!synced)
        return Fail(WithPrefix(
            synced.error(), "fsync failed: " + path.string() + ": "));
    return {};
}

Result<void> FsyncDirectory(const std::filesystem::path &path)
{
    const std::filesystem::path parent = ParentOrDot(path);
    Result<void> synced = platform::SyncDirectory(parent);
    if (!synced)
        return Fail(WithPrefix(synced.error(), "directory fsync failed: " +
                                                   parent.string() + ": "));
    return {};
}

Result<void> FsyncTree(const std::filesystem::path &root)
{
    std::error_code ec;
    if (!std::filesystem::is_directory(root, ec))
        return Fail(ErrorKind::InvalidArgument,
                    "fsync tree root is not a directory: " + root.string());

    // fsync children first, then the root; every directory entry in the new
    // tree must be durable before rename/exchange makes the root visible.
    std::filesystem::recursive_directory_iterator it(
        root, std::filesystem::directory_options::skip_permission_denied, ec);
    const std::filesystem::recursive_directory_iterator end;
    if (ec)
        return Fail(ErrorKind::Io,
                    "cannot walk tree for fsync: " + ec.message());
    for (; it != end; it.increment(ec))
    {
        if (ec)
            return Fail(ErrorKind::Io,
                        "cannot walk tree for fsync: " + ec.message());
        if (it->is_regular_file(ec))
        {
            // File data must be durable before the tree is renamed; fsyncing
            // only directories persists names, not contents.
            Result<void> synced = FsyncFile(it->path());
            if (!synced)
                return Fail(synced.error());
        }
        else if (it->is_directory(ec))
        {
            Result<void> synced = platform::SyncDirectory(it->path());
            if (!synced)
                return Fail(WithPrefix(synced.error(),
                                       "directory fsync failed: " +
                                           it->path().string() + ": "));
        }
        if (ec)
            return Fail(ErrorKind::Io,
                        "cannot inspect tree for fsync: " + ec.message());
    }
    Result<void> synced = platform::SyncDirectory(root);
    if (!synced)
        return Fail(WithPrefix(synced.error(), "directory fsync failed: " +
                                                   root.string() + ": "));
    return {};
}

} // namespace bucket_sync
