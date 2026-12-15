#include "bucket_sync/platform/file_io.h"

#include <array>
#include <cstddef>
#include <filesystem>
#include <iostream>
#include <string>
#include <string_view>

namespace
{

int g_failures = 0;

void Check(bool condition, std::string_view what)
{
    if (!condition)
    {
        std::cerr << "FAIL: " << what << '\n';
        ++g_failures;
    }
}

class TempDir
{
public:
    TempDir()
    {
        const std::filesystem::path base =
            std::filesystem::temp_directory_path();
        for (int attempt = 0; attempt < 100; ++attempt)
        {
            const std::filesystem::path candidate =
                base / ("bucket_sync_platform_" + std::to_string(attempt));
            std::error_code ec;
            if (std::filesystem::create_directory(candidate, ec))
            {
                path_ = candidate;
                break;
            }
        }
    }

    ~TempDir()
    {
        std::error_code ec;
        std::filesystem::remove_all(path_, ec);
    }

    TempDir(const TempDir &) = delete;
    TempDir &operator=(const TempDir &) = delete;

    [[nodiscard]] const std::filesystem::path &Path() const { return path_; }

private:
    std::filesystem::path path_;
};

} // namespace

int main()
{
    TempDir temp;
    const std::filesystem::path path = temp.Path() / "file.bin";
    const auto opened =
        bucket_sync::platform::OpenFile(path,
                                        bucket_sync::platform::FileOpenMode::
                                            ReadWriteCreate);
    Check(opened.has_value(), "open file");
    if (!opened)
        return 1;

    const std::array<std::byte, 7> bytes = {
        std::byte{1}, std::byte{2}, std::byte{3}, std::byte{4},
        std::byte{5}, std::byte{6}, std::byte{7}};
    Check(bucket_sync::platform::WriteAt(*opened, 3, bytes).has_value(),
          "write at offset");
    Check(bucket_sync::platform::SyncFile(*opened).has_value(),
          "sync file");
    const auto size = bucket_sync::platform::FileSize(*opened);
    Check(size.has_value() && *size == 10, "file size");

    std::array<std::byte, 4> out{};
    const auto read = bucket_sync::platform::ReadAt(*opened, 3, out);
    Check(read.has_value() && *read == 4, "read at offset");
    Check(out[0] == std::byte{1} && out[3] == std::byte{4},
          "read bytes match");

    Check(bucket_sync::platform::Truncate(*opened, 2).has_value(),
          "truncate file");
    const auto truncated = bucket_sync::platform::FileSize(*opened);
    Check(truncated.has_value() && *truncated == 2,
          "file truncated to size");
    Check(bucket_sync::platform::SyncDirectory(temp.Path()).has_value(),
          "sync directory");

    std::array<std::byte, 2> after{};
    const auto eof = bucket_sync::platform::ReadAt(*opened, 2, after);
    Check(eof.has_value() && *eof == 0, "read at EOF");

    if (g_failures != 0)
    {
        std::cerr << g_failures << " test(s) failed\n";
        return 1;
    }
    std::cout << "platform file tests passed\n";
    return 0;
}
