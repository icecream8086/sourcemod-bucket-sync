#include "publisher.h"

#include "bucket_sync/archive_manifest.h"
#include "bucket_sync/download/target_policy.h"
#include "fsync.h"
#include "bucket_sync/platform/file_io.h"
#include "bucket_sync/sha256.h"
#include "vpk.h"

#include <set>

namespace bucket_sync
{

std::string PathString(const std::filesystem::path &path)
{
    return path.string();
}
bool CopyTargetTree(const std::filesystem::path &target,
                    const std::filesystem::path &merge, std::string &error)
{
    std::error_code ec;
    std::filesystem::create_directories(merge, ec);
    if (ec)
    {
        error = "cannot create merge directory " + PathString(merge) + ": " +
                ec.message();
        return false;
    }

    std::filesystem::recursive_directory_iterator it(
        target, std::filesystem::directory_options::skip_permission_denied, ec);
    const std::filesystem::recursive_directory_iterator end;
    for (; it != end; it.increment(ec))
    {
        if (ec)
        {
            error = "cannot walk extraction target: " + ec.message();
            return false;
        }
        const std::filesystem::path relative =
            std::filesystem::relative(it->path(), target, ec);
        if (ec)
        {
            error = "cannot resolve target path: " + ec.message();
            return false;
        }
        const std::filesystem::path destination = merge / relative;
        const std::filesystem::file_status status =
            std::filesystem::symlink_status(it->path(), ec);
        if (ec)
        {
            error = "cannot stat " + PathString(it->path()) + ": " +
                    ec.message();
            return false;
        }
        if (std::filesystem::is_symlink(status))
        {
            error = "extraction target contains a symlink: " +
                    PathString(it->path());
            return false;
        }
        if (std::filesystem::is_directory(status))
        {
            std::filesystem::create_directories(destination, ec);
            if (ec)
            {
                error = "cannot create " + PathString(destination) + ": " +
                        ec.message();
                return false;
            }
            continue;
        }
        if (!std::filesystem::is_regular_file(status))
        {
            error = "extraction target contains a non-regular file: " +
                    PathString(it->path());
            return false;
        }
        if (!destination.parent_path().empty())
            std::filesystem::create_directories(destination.parent_path(), ec);
        if (ec)
        {
            error = "cannot create parent of " + PathString(destination) + ": " +
                    ec.message();
            return false;
        }
        std::filesystem::create_hard_link(it->path(), destination, ec);
        if (ec)
        {
            ec.clear();
            std::filesystem::copy_file(it->path(), destination,
                                       std::filesystem::copy_options::overwrite_existing,
                                       ec);
            if (ec)
            {
                error = "cannot copy " + PathString(it->path()) + ": " +
                        ec.message();
                return false;
            }
        }
    }
    return true;
}

bool SwapDirectories(const std::filesystem::path &left,
                     const std::filesystem::path &right, std::string &error)
{
    Result<void> exchanged = platform::ExchangeDirectories(left, right);
    if (exchanged)
        return true;
    error = "cannot atomically swap " + PathString(left) + " and " +
            PathString(right) + ": " + exchanged.error().Format();
    return false;
}

bool BuildArchiveManifest(
    const std::filesystem::path &target,
    std::map<std::string, StateStore::ArchiveFile> &files, std::string &error)
{
    std::error_code ec;
    std::filesystem::recursive_directory_iterator it(
        target, std::filesystem::directory_options::skip_permission_denied, ec);
    const std::filesystem::recursive_directory_iterator end;
    for (; it != end; it.increment(ec))
    {
        if (ec)
        {
            error = "cannot walk extracted tree: " + ec.message();
            return false;
        }
        const std::filesystem::file_status status =
            std::filesystem::symlink_status(it->path(), ec);
        if (ec)
        {
            error = "cannot stat " + PathString(it->path()) + ": " +
                    ec.message();
            return false;
        }
        if (it->path().filename() == kArchiveGenerationFileName &&
            it->path().parent_path() == target)
            continue;
        if (std::filesystem::is_directory(status))
        {
            const std::filesystem::path relative =
                std::filesystem::relative(it->path(), target, ec);
            if (ec)
            {
                error = "cannot resolve extracted directory: " + ec.message();
                return false;
            }
            StateStore::ArchiveFile record;
            record.directory = true;
            files[relative.generic_string()] = std::move(record);
            continue;
        }
        if (!std::filesystem::is_regular_file(status))
        {
            error = "extracted tree contains a non-regular file: " +
                    PathString(it->path());
            return false;
        }
        const std::filesystem::path relative =
            std::filesystem::relative(it->path(), target, ec);
        if (ec)
        {
            error = "cannot resolve extracted path: " + ec.message();
            return false;
        }
        StateStore::ArchiveFile record;
        record.size = static_cast<std::uint64_t>(
            std::filesystem::file_size(it->path(), ec));
        if (ec)
        {
            error = "cannot size " + PathString(it->path()) + ": " +
                    ec.message();
            return false;
        }
        std::string hash_error;
        record.sha256 = Sha256::FileHex(PathString(it->path()), hash_error);
        if (!hash_error.empty())
        {
            error = "cannot hash " + PathString(it->path()) + ": " + hash_error;
            return false;
        }
        files[relative.generic_string()] = std::move(record);
    }
    return true;
}

bool ValidateStagedVpks(const std::filesystem::path &staging,
                        std::string &error)
{
    std::error_code ec;
    std::filesystem::recursive_directory_iterator it(
        staging, std::filesystem::directory_options::skip_permission_denied, ec);
    const std::filesystem::recursive_directory_iterator end;
    for (; it != end; it.increment(ec))
    {
        if (ec)
        {
            error = "cannot walk staging directory: " + ec.message();
            return false;
        }
        const std::filesystem::file_status status =
            std::filesystem::symlink_status(it->path(), ec);
        if (ec)
        {
            error = "cannot stat " + PathString(it->path()) + ": " +
                    ec.message();
            return false;
        }
        if (std::filesystem::is_directory(status))
            continue;
        const std::filesystem::path &path = it->path();
        const std::string extension = path.extension().string();
        if (!std::filesystem::is_regular_file(status) ||
            (extension != ".vpk" && extension != ".VPK"))
            continue;
        Result<void> valid = ValidateVpk(path);
        if (!valid)
        {
            error = "VPK validation failed for " + PathString(path) + ": " +
                    valid.error().Format();
            return false;
        }
    }
    return true;
}

bool PublishExtracted(const std::filesystem::path &staging,
                                         const std::filesystem::path &target,
                                         std::string &error)
{
    std::error_code ec;
    if (!ValidateStagedVpks(staging, error))
        return false;
    const std::filesystem::path merge = TargetPolicy::merge_for(target);
    const std::filesystem::file_status target_status =
        std::filesystem::symlink_status(target, ec);
    if (!ec && std::filesystem::is_symlink(target_status))
    {
        error = "extraction target is a symlink: " + PathString(target);
        return false;
    }
    if (std::filesystem::exists(target_status) &&
        !std::filesystem::is_directory(target_status))
    {
        error = "extraction target is not a directory: " + PathString(target);
        return false;
    }

    // New target: one rename publishes the whole tree atomically. An existing
    // target is merged file-by-file (unrelated files stay); a crash during that
    // merge can leave a mix, which is reported in ARCHIVE-STACK.md.
    if (!std::filesystem::exists(target, ec))
    {
        if (!target.parent_path().empty())
            std::filesystem::create_directories(target.parent_path(), ec);
        if (ec)
        {
            error = "cannot create parent of " + PathString(target) + ": " +
                    ec.message();
            return false;
        }
        // Directory entries below staging must be durable before the rename
        // makes the tree visible.
        Result<void> synced = FsyncTree(staging);
        if (!synced)
        {
            error = synced.error().message;
            return false;
        }
        std::filesystem::rename(staging, target, ec);
        if (ec)
        {
            error = "cannot publish " + PathString(target) + ": " + ec.message();
            return false;
        }
        // Persist the namespace entry before reporting the target as published.
        synced = FsyncDirectory(target);
        if (!synced)
        {
            error = synced.error().message;
            return false;
        }
        return true;
    }

    // Existing target: build a complete merged tree next to it, overlay the
    // staged files, then exchange the two directories atomically. A failure
    // or crash before the exchange leaves the old target untouched.
    std::filesystem::remove_all(merge, ec);
    if (ec)
    {
        error = "cannot remove stale merge directory " + PathString(merge) + ": " +
                ec.message();
        return false;
    }
    if (!CopyTargetTree(target, merge, error))
    {
        std::filesystem::remove_all(merge, ec);
        return false;
    }

    std::filesystem::recursive_directory_iterator it(
        staging, std::filesystem::directory_options::skip_permission_denied, ec);
    const std::filesystem::recursive_directory_iterator end;
    for (; it != end; it.increment(ec))
    {
        if (ec)
        {
            error = "cannot walk staging directory: " + ec.message();
            std::filesystem::remove_all(merge, ec);
            return false;
        }
        const std::filesystem::path relative =
            std::filesystem::relative(it->path(), staging, ec);
        if (ec)
        {
            error = "cannot resolve staged path: " + ec.message();
            std::filesystem::remove_all(merge, ec);
            return false;
        }
        const std::filesystem::path destination = merge / relative;
        if (it->is_directory(ec))
        {
            std::filesystem::create_directories(destination, ec);
            if (ec)
            {
                error = "cannot create " + PathString(destination) + ": " +
                        ec.message();
                std::filesystem::remove_all(merge, ec);
                return false;
            }
            continue;
        }
        if (!it->is_regular_file(ec))
        {
            error = "staged entry is not a regular file: " +
                    PathString(it->path());
            std::filesystem::remove_all(merge, ec);
            return false;
        }
        if (!destination.parent_path().empty())
            std::filesystem::create_directories(destination.parent_path(), ec);
        if (ec)
        {
            error = "cannot create parent of " + PathString(destination) + ": " +
                    ec.message();
            std::filesystem::remove_all(merge, ec);
            return false;
        }
        std::filesystem::rename(it->path(), destination, ec);
        if (ec)
        {
            error = "cannot publish " + PathString(destination) + ": " +
                    ec.message();
            std::filesystem::remove_all(merge, ec);
            return false;
        }
    }

    // Persist the merged tree's internal directory entries before exposing it
    // via RENAME_EXCHANGE.
    Result<void> synced = FsyncTree(merge);
    if (!synced)
    {
        error = synced.error().message;
        std::filesystem::remove_all(merge, ec);
        return false;
    }
    if (!SwapDirectories(target, merge, error))
    {
        std::filesystem::remove_all(merge, ec);
        return false;
    }
    // The exchange is atomic in the namespace, but not durable until the
    // containing directory is fsynced.
    synced = FsyncDirectory(target);
    if (!synced)
    {
        error = synced.error().message;
        return false;
    }

    // `merge` now holds the old target; removing it is best effort because the
    // new target is already fully published and atomic.
    std::filesystem::remove_all(merge, ec);
    std::filesystem::remove_all(staging, ec);
    return true;
}

bool PublishMergedTree(const std::filesystem::path &target,
                       const std::vector<std::filesystem::path> &overlays,
                       std::string &error)
{
    if (overlays.empty())
    {
        error = "no archive overlays to publish";
        return false;
    }
    std::error_code ec;
    const std::filesystem::file_status target_status =
        std::filesystem::symlink_status(target, ec);
    if (!ec && std::filesystem::is_symlink(target_status))
    {
        error = "extraction target is a symlink: " + PathString(target);
        return false;
    }
    if (std::filesystem::exists(target_status) &&
        !std::filesystem::is_directory(target_status))
    {
        error = "extraction target is not a directory: " + PathString(target);
        return false;
    }

    for (const auto &staging : overlays)
    {
        if (!ValidateStagedVpks(staging, error))
            return false;
    }

    const std::filesystem::path merge = TargetPolicy::merge_for(target);
    std::filesystem::remove_all(merge, ec);
    if (ec)
    {
        error = "cannot remove stale merge directory " + PathString(merge) +
                ": " + ec.message();
        return false;
    }

    const bool exists = std::filesystem::exists(target, ec);
    if (exists && !CopyTargetTree(target, merge, error))
    {
        std::filesystem::remove_all(merge, ec);
        return false;
    }
    if (!exists)
    {
        if (!target.parent_path().empty())
            std::filesystem::create_directories(target.parent_path(), ec);
        if (ec)
        {
            error = "cannot create parent of " + PathString(target) + ": " +
                    ec.message();
            return false;
        }
        std::filesystem::create_directories(merge, ec);
        if (ec)
        {
            error = "cannot create merge directory " + PathString(merge) + ": " +
                    ec.message();
            return false;
        }
    }

    std::set<std::string> written;
    for (const auto &staging : overlays)
    {
        std::filesystem::recursive_directory_iterator it(
            staging, std::filesystem::directory_options::skip_permission_denied,
            ec);
        const std::filesystem::recursive_directory_iterator end;
        for (; it != end; it.increment(ec))
        {
            if (ec)
            {
                error = "cannot walk staging directory: " + ec.message();
                std::filesystem::remove_all(merge, ec);
                return false;
            }
            const std::filesystem::path relative =
                std::filesystem::relative(it->path(), staging, ec);
            if (ec)
            {
                error = "cannot resolve staged path: " + ec.message();
                std::filesystem::remove_all(merge, ec);
                return false;
            }
            const std::filesystem::path destination = merge / relative;
            if (it->is_directory(ec))
            {
                std::filesystem::create_directories(destination, ec);
                if (ec)
                {
                    error = "cannot create " + PathString(destination) + ": " +
                            ec.message();
                    std::filesystem::remove_all(merge, ec);
                    return false;
                }
                continue;
            }
            if (!it->is_regular_file(ec))
            {
                error = "staged entry is not a regular file: " +
                        PathString(it->path());
                std::filesystem::remove_all(merge, ec);
                return false;
            }
            const std::string normalized = relative.lexically_normal().string();
            if (!written.insert(normalized).second)
            {
                error = "overlapping archive file ownership: " + normalized;
                std::filesystem::remove_all(merge, ec);
                return false;
            }
            if (!destination.parent_path().empty())
                std::filesystem::create_directories(destination.parent_path(),
                                                    ec);
            if (ec)
            {
                error = "cannot create parent of " + PathString(destination) +
                        ": " + ec.message();
                std::filesystem::remove_all(merge, ec);
                return false;
            }
            std::filesystem::rename(it->path(), destination, ec);
            if (ec)
            {
                error = "cannot publish " + PathString(destination) + ": " +
                        ec.message();
                std::filesystem::remove_all(merge, ec);
                return false;
            }
        }
    }

    Result<void> synced = FsyncTree(merge);
    if (!synced)
    {
        error = synced.error().message;
        std::filesystem::remove_all(merge, ec);
        return false;
    }

    if (!exists)
    {
        std::filesystem::rename(merge, target, ec);
        if (ec)
        {
            error = "cannot publish " + PathString(target) + ": " +
                    ec.message();
            return false;
        }
        synced = FsyncDirectory(target);
        if (!synced)
        {
            error = synced.error().message;
            return false;
        }
    }
    else
    {
        if (!SwapDirectories(target, merge, error))
        {
            std::filesystem::remove_all(merge, ec);
            return false;
        }
        synced = FsyncDirectory(target);
        if (!synced)
        {
            error = synced.error().message;
            return false;
        }
        std::filesystem::remove_all(merge, ec);
    }

    for (const auto &staging : overlays)
        std::filesystem::remove_all(staging, ec);
    return true;
}
} // namespace bucket_sync
