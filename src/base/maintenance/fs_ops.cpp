#include "bucket_sync/maintenance/fs_ops.h"

#include <array>
#include <filesystem>
#include <string>
#include <string_view>

namespace bucket_sync::maintenance_internal
{

std::string PathString(const std::filesystem::path &path)
{
    return path.string();
}

// Resume sidecars that the chunked pipeline may leave next to a target.
std::array<std::filesystem::path, 4>
PartialSidecars(const std::filesystem::path &target)
{
    const std::filesystem::path part =
        std::filesystem::path(target.string() + ".part");
    return {part, std::filesystem::path(part.string() + ".bitmap"),
            std::filesystem::path(part.string() + ".sha256"),
            std::filesystem::path(part.string() + ".durable")};
}

// Remote parts are recorded with their stable resolver identity (Steam
// publishedfileid / gamemaps id); older state records used the resolved URL.
bool IsRemotePartKey(std::string_view key)
{
    return key.rfind("http://", 0) == 0 || key.rfind("https://", 0) == 0 ||
           key.rfind("steam:", 0) == 0 || key.rfind("gamemaps:", 0) == 0;
}

// Removes one file; returns 1 when something was removed. A missing file is
// fine, a real error is reported through `error`.
std::size_t RemoveSidecar(const std::filesystem::path &path, std::string &error)
{
    std::error_code ec;
    if (std::filesystem::remove(path, ec))
        return 1;
    if (ec)
        error = "cannot remove " + path.string() + ": " + ec.message();
    return 0;
}

// Removes an extraction staging directory plus its `<staging>.part` archive
// temp file; returns the number of removed entries.
std::size_t RemoveExtractionStaging(const std::filesystem::path &staging,
                                    std::string &error)
{
    if (staging.empty())
        return 0;
    std::error_code ec;
    std::size_t removed =
        static_cast<std::size_t>(std::filesystem::remove_all(staging, ec));
    std::string message;
    if (ec)
        message = "cannot remove " + PathString(staging) + ": " + ec.message();
    std::string sidecar_error;
    removed += RemoveSidecar(std::filesystem::path(staging.string() + ".part"),
                             sidecar_error);
    removed += RemoveSidecar(
        std::filesystem::path(staging.string() + ".part.meta"), sidecar_error);
    if (message.empty())
        message = std::move(sidecar_error);
    if (!message.empty())
        error = std::move(message);
    return removed;
}

// Lexical containment check (no filesystem access): true when `path` is
// `root` itself or lies below it. An empty/"." root accepts everything.
bool IsUnderRoot(const std::filesystem::path &root,
                 const std::filesystem::path &path)
{
    const std::string root_norm = root.lexically_normal().string();
    if (root_norm.empty() || root_norm == ".")
        return true;
    const std::string path_norm = path.lexically_normal().string();
    if (path_norm == root_norm || root_norm == "/")
        return path_norm == root_norm || path_norm.rfind(root_norm, 0) == 0;
    return path_norm.size() > root_norm.size() &&
           path_norm.compare(0, root_norm.size(), root_norm) == 0 &&
           path_norm[root_norm.size()] == '/';
}

// Before deleting a manifest object, resolve symlinks in the parent chain.
// Lexical containment alone would let a symlinked directory escape target.
bool IsSafeRemovePath(const std::filesystem::path &target,
                      const std::filesystem::path &path)
{
    if (!IsUnderRoot(target, path))
        return false;
    std::error_code ec;
    const std::filesystem::path canonical_target =
        std::filesystem::weakly_canonical(target, ec);
    if (ec)
        return false;
    const std::filesystem::path canonical_path =
        std::filesystem::weakly_canonical(path, ec);
    if (ec)
        return false;
    return IsUnderRoot(canonical_target, canonical_path);
}

} // namespace bucket_sync::maintenance_internal
