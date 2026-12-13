#include "bucket_sync/fsync.h"

#include "bucket_sync/unique_fd.h"

#include <cerrno>
#include <cstring>
#include <fcntl.h>
#include <unistd.h>

namespace bucket_sync
{
namespace
{

std::filesystem::path ParentOrDot(const std::filesystem::path &path)
{
    const std::filesystem::path parent = path.parent_path();
    return parent.empty() ? std::filesystem::path(".") : parent;
}

} // namespace

bool FsyncFile(const std::filesystem::path &path, std::string &error)
{
    UniqueFd fd(::open(path.c_str(), O_RDONLY | O_CLOEXEC));
    if (!fd)
    {
        error = "cannot open for fsync: " + path.string() + ": " +
                std::strerror(errno);
        return false;
    }
    if (::fsync(fd.Get()) != 0)
    {
        error = "fsync failed: " + path.string() + ": " +
                std::strerror(errno);
        return false;
    }
    return true;
}

bool FsyncDirectory(const std::filesystem::path &path, std::string &error)
{
    const std::filesystem::path parent = ParentOrDot(path);
    UniqueFd fd(::open(parent.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC));
    if (!fd)
    {
        error = "cannot open directory for fsync: " + parent.string() + ": " +
                std::strerror(errno);
        return false;
    }
    if (::fsync(fd.Get()) != 0)
    {
        error = "directory fsync failed: " + parent.string() + ": " +
                std::strerror(errno);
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

    auto sync_one = [&](const std::filesystem::path &dir) {
        UniqueFd fd(::open(dir.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC));
        if (!fd)
        {
            error = "cannot open directory for fsync: " + dir.string() + ": " +
                    std::strerror(errno);
            return false;
        }
        if (::fsync(fd.Get()) != 0)
        {
            error = "directory fsync failed: " + dir.string() + ": " +
                    std::strerror(errno);
            return false;
        }
        return true;
    };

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
            if (!sync_one(it->path()))
                return false;
        }
        if (ec)
        {
            error = "cannot inspect tree for fsync: " + ec.message();
            return false;
        }
    }
    return sync_one(root);
}

} // namespace bucket_sync
