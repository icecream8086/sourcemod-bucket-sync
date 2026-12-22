#include "url_codec.h"

#include <cstddef>
#include <cstdint>
#include <string_view>

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t *data,
                                      std::size_t size)
{
    const std::string_view input(reinterpret_cast<const char *>(data), size);
    const bucket_sync::Result<std::string> decoded =
        bucket_sync::DecodeUrlKey(input);
    if (decoded)
        (void)bucket_sync::EncodeUrlPathSegment(*decoded);
    return 0;
}
