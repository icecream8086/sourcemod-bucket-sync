#pragma once

#include <filesystem>
#include <string>

namespace bucket_sync
{

// Durability helpers for crash consistency. A rename/replace is only durable
// after the containing directory is fsynced; state files also need their own
// fsync before the rename.
[[nodiscard]] bool FsyncFile(const std::filesystem::path &path,
                             std::string &error);
[[nodiscard]] bool FsyncDirectory(const std::filesystem::path &path,
                                  std::string &error);

// Fsync every directory in a freshly built tree (staging/merge) before the
// tree is renamed/exchanged. Directory entries created below the root need
// their own fsync; fsyncing only the target parent is not sufficient.
[[nodiscard]] bool FsyncTree(const std::filesystem::path &root,
                             std::string &error);

} // namespace bucket_sync
