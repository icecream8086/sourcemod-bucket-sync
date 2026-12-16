#pragma once

#include "bucket_sync/result.h"

#include <filesystem>

namespace bucket_sync
{

// Structural validation for a downloaded VPK. Verifies the header, directory
// tree bounds, and embedded entry offsets. It intentionally does not verify
// per-file CRC32 (would require a second full pass) nor external archive parts.
[[nodiscard]] Result<void> ValidateVpk(const std::filesystem::path &path);

} // namespace bucket_sync
