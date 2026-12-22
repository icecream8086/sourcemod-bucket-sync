#include "bucket_sync/config.h"

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <string>
#include <string_view>
#include <system_error>

#include <unistd.h>

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t *data,
                                      std::size_t size)
{
    const std::string_view input(reinterpret_cast<const char *>(data), size);
    bucket_sync::ConfigError error;
    (void)bucket_sync::ExpandEnvironment(input, error);

    static const std::filesystem::path path =
        std::filesystem::temp_directory_path() /
        ("bucket_sync_fuzz_toml_" + std::to_string(::getpid()));
    {
        std::ofstream out(path, std::ios::binary | std::ios::trunc);
        out.write(reinterpret_cast<const char *>(data),
                  static_cast<std::streamsize>(size));
    }
    (void)bucket_sync::LoadSyncMap(path, error);
    std::error_code ec;
    std::filesystem::remove(path, ec);
    return 0;
}
