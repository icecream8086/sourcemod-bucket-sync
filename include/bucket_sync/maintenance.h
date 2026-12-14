#pragma once

#include "bucket_sync/config.h"

#include <cstddef>
#include <functional>
#include <string>
#include <string_view>

namespace bucket_sync
{

// Removes stale .part / .part.bitmap / .part.sha256 / .part.durable files and
// extraction staging for every configured entry. Never touches final targets.
// `still_configured` is an optional late recheck before destructive GC.
[[nodiscard]] std::size_t CleanupPartialFiles(
    const SyncConfig &config, std::string &error,
    const std::function<bool(std::string_view)> &still_configured = {});

// Prunes final targets for configured entries. File targets are exact; archive
// and remote collection targets delete only manifest-owned objects.
[[nodiscard]] std::size_t PruneDownloadedFiles(const SyncConfig &config,
                                               std::string &error);

} // namespace bucket_sync
