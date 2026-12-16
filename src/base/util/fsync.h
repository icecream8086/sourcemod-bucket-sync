#pragma once

#include "bucket_sync/result.h"

#include <filesystem>

namespace bucket_sync
{

// Durability helpers for crash consistency. A rename/replace is only durable
// after the containing directory is fsynced; state files also need their own
// fsync before the rename.
[[nodiscard]] Result<void> FsyncFile(const std::filesystem::path &path);
[[nodiscard]] Result<void> FsyncDirectory(const std::filesystem::path &path);

// Fsync every directory in a freshly built tree (staging/merge) before the
// tree is renamed/exchanged. Directory entries created below the root need
// their own fsync; fsyncing only the target parent is not sufficient.
[[nodiscard]] Result<void> FsyncTree(const std::filesystem::path &root);

} // namespace bucket_sync
