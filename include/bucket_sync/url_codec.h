#pragma once

#include <string>
#include <string_view>

namespace bucket_sync
{

// dest filenames are URL-decoded by default (RFC 3986), so a config can write
// %20 without creating a literal "%20" file. Object keys stay raw because
// OpenDAL escapes them for HTTP. Set [sync].filename_encoding = "raw" to
// disable filename decoding.
[[nodiscard]] bool DecodeUrlKey(std::string_view input, std::string &output,
                                std::string &error);

// Percent-encode a path segment for diagnostics/state display.
[[nodiscard]] std::string EncodeUrlPathSegment(std::string_view input);

} // namespace bucket_sync
