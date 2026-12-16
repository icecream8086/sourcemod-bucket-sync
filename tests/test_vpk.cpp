#include "vpk.h"

#include <array>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <string_view>
#include <vector>

namespace
{
void Push32(std::vector<std::uint8_t> &v, std::uint32_t x)
{
    const std::array<std::uint8_t, 4> bytes{
        static_cast<std::uint8_t>(x), static_cast<std::uint8_t>(x >> 8),
        static_cast<std::uint8_t>(x >> 16),
        static_cast<std::uint8_t>(x >> 24)};
    v.insert(v.end(), bytes.begin(), bytes.end());
}
void Push16(std::vector<std::uint8_t> &v, std::uint16_t x)
{
    const std::array<std::uint8_t, 2> bytes{
        static_cast<std::uint8_t>(x), static_cast<std::uint8_t>(x >> 8)};
    v.insert(v.end(), bytes.begin(), bytes.end());
}
void PushStr(std::vector<std::uint8_t> &v, const char *s)
{
    std::vector<std::uint8_t> bytes;
    for (const char c : std::string_view(s))
        bytes.push_back(static_cast<std::uint8_t>(c));
    bytes.push_back(0);
    v.insert(v.end(), bytes.begin(), bytes.end());
}
bool Write(const std::filesystem::path &p, const std::vector<std::uint8_t> &v)
{
    std::ofstream out(p, std::ios::binary | std::ios::trunc);
    out.write(reinterpret_cast<const char *>(v.data()),
              static_cast<std::streamsize>(v.size()));
    return static_cast<bool>(out);
}
} // namespace

int main()
{
    namespace fs = std::filesystem;
    const fs::path dir = fs::temp_directory_path() / "bucket_vpk_test";
    std::error_code ec;
    fs::remove_all(dir, ec);
    fs::create_directories(dir);
    const fs::path good = dir / "good.vpk";

    std::vector<std::uint8_t> tree;
    PushStr(tree, "txt");
    PushStr(tree, "root");
    PushStr(tree, "a");
    Push32(tree, 0);      // crc
    Push16(tree, 0);      // preload
    Push16(tree, 0x7fff); // embedded
    Push32(tree, 0);      // offset
    Push32(tree, 3);      // length
    Push16(tree, 0xffff);

    std::vector<std::uint8_t> vpk;
    Push32(vpk, 0x55aa1234);
    Push32(vpk, 1);
    Push32(vpk, static_cast<std::uint32_t>(tree.size()));
    vpk.insert(vpk.end(), tree.begin(), tree.end());
    vpk.push_back('a');
    vpk.push_back('b');
    vpk.push_back('c');
    if (!Write(good, vpk))
        return 1;

    bucket_sync::Result<void> valid = bucket_sync::ValidateVpk(good);
    if (!valid)
    {
        std::cerr << "valid VPK rejected: " << valid.error().Format() << "\n";
        return 1;
    }

    const fs::path truncated = dir / "truncated.vpk";
    std::vector<std::uint8_t> bad = vpk;
    bad.pop_back();
    bad.pop_back();
    bad.pop_back();
    if (!Write(truncated, bad))
        return 1;
    if (bucket_sync::ValidateVpk(truncated))
    {
        std::cerr << "truncated VPK accepted\n";
        return 1;
    }

    fs::remove_all(dir, ec);
    std::cout << "vpk tests passed\n";
    return 0;
}
