#pragma once

#include <filesystem>
#include <string>

namespace bucket_sync
{

// Structural validation for a downloaded VPK. Verifies the header, directory
// tree bounds, and embedded entry offsets. It intentionally does not verify
// per-file CRC32 (would require a second full pass) nor external archive parts.
[[nodiscard]] bool ValidateVpk(const std::filesystem::path &path, std::string &error);

} // namespace bucket_sync
