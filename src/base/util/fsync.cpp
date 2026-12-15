#include "bucket_sync/fsync.h"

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

std::string ErrorText(const Error &error)
{
    return error.Format();
}

} // namespace

bool FsyncFile(const std::filesystem::path &path, std::string &error)
{
    Result<platform::FileHandle> file =
        platform::OpenFile(path, platform::FileOpenMode::ReadOnly);
    if (!file)
    {
        error = "cannot open for fsync: " + path.string() + ": " +
                ErrorText(file.error());
        return false;
    }
    Result<void> synced = platform::SyncFile(*file);
    if (!synced)
    {
        error = "fsync failed: " + path.string() + ": " +
                ErrorText(synced.error());
        return false;
    }
    return true;
}

bool FsyncDirectory(const std::filesystem::path &path, std::string &error)
{
    const std::filesystem::path parent = ParentOrDot(path);
    Result<void> synced = platform::SyncDirectory(parent);
    if (!synced)
    {
        error = "directory fsync failed: " + parent.string() + ": " +
                ErrorText(synced.error());
        return false;
    }
    return true;
}

bool FsyncTree(const std::filesystem::path &root, std::string &error)
{
    std::error_code ec;
    if (!std::filesystem::is_directory(root, ec))
    {
        error = "fsync tree root is not a directory: " + root.string();
        return false;
    }

    // fsync children first, then the root; every directory entry in the new
    // tree must be durable before rename/exchange makes the root visible.
    std::filesystem::recursive_directory_iterator it(
        root, std::filesystem::directory_options::skip_permission_denied, ec);
    const std::filesystem::recursive_directory_iterator end;
    if (ec)
    {
        error = "cannot walk tree for fsync: " + ec.message();
        return false;
    }
    for (; it != end; it.increment(ec))
    {
        if (ec)
        {
            error = "cannot walk tree for fsync: " + ec.message();
            return false;
        }
        if (it->is_regular_file(ec))
        {
            // File data must be durable before the tree is renamed; fsyncing
            // only directories persists names, not contents.
            if (!FsyncFile(it->path(), error))
                return false;
        }
        else if (it->is_directory(ec))
        {
            Result<void> synced = platform::SyncDirectory(it->path());
            if (!synced)
            {
                error = "directory fsync failed: " + it->path().string() +
                        ": " + ErrorText(synced.error());
                return false;
            }
        }
        if (ec)
        {
            error = "cannot inspect tree for fsync: " + ec.message();
            return false;
        }
    }
    Result<void> synced = platform::SyncDirectory(root);
    if (!synced)
    {
        error = "directory fsync failed: " + root.string() + ": " +
                ErrorText(synced.error());
        return false;
    }
    return true;
}

} // namespace bucket_sync
