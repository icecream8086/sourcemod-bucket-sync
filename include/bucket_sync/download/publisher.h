#pragma once

#include "bucket_sync/state_store.h"

#include <filesystem>
#include <map>
#include <string>
#include <vector>

namespace bucket_sync
{

// Publishes a staged extraction tree to its final directory. An existing
// target is merged (unrelated files stay) through a sibling merge tree and an
// atomic directory exchange; a new target is a single rename.
[[nodiscard]] bool PublishExtracted(const std::filesystem::path &staging,
                                    const std::filesystem::path &target,
                                    std::string &error);

// Publishes several staged archive trees into one target with a single
// rename/exchange. Files owned by two overlays are rejected; unmanaged files
// already in target are preserved.
[[nodiscard]] bool
PublishMergedTree(const std::filesystem::path &target,
                  const std::vector<std::filesystem::path> &overlays,
                  std::string &error);

// Records the files that belong to the archive in `target` (not unrelated
// files already living in a shared destination).
[[nodiscard]] bool BuildArchiveManifest(
    const std::filesystem::path &target,
    std::map<std::string, StateStore::ArchiveFile> &files, std::string &error);

} // namespace bucket_sync
