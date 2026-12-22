#include "vpk.h"

#include <array>
#include <cstdint>
#include <fstream>
#include <limits>
#include <span>
#include <vector>

namespace bucket_sync
{
namespace
{

constexpr std::uint32_t kVpkMagic = 0x55aa1234u;
constexpr std::uint16_t kArchiveEmbedded = 0x7fffu;
constexpr std::uint16_t kTreeTerminator = 0xffffu;

std::uint16_t Le16(std::span<const std::uint8_t> p)
{
    return static_cast<std::uint16_t>(
        static_cast<std::uint16_t>(p[0]) |
        static_cast<std::uint16_t>(static_cast<std::uint16_t>(p[1]) << 8u));
}

std::uint32_t Le32(std::span<const std::uint8_t> p)
{
    return static_cast<std::uint32_t>(p[0]) |
           (static_cast<std::uint32_t>(p[1]) << 8u) |
           (static_cast<std::uint32_t>(p[2]) << 16u) |
           (static_cast<std::uint32_t>(p[3]) << 24u);
}

bool ReadString(std::span<const std::uint8_t> tree, std::size_t &offset,
                std::string &out)
{
    const std::size_t start = offset;
    while (offset < tree.size() && tree[offset] != 0)
        ++offset;
    if (offset >= tree.size())
        return false;
    const auto chars = tree.subspan(start, offset - start);
    out.assign(reinterpret_cast<const char *>(chars.data()), chars.size());
    ++offset;
    return true;
}

} // namespace

Result<void> ValidateVpk(const std::filesystem::path &path)
{
    std::ifstream in(path, std::ios::binary);
    if (!in)
    {
        return Fail(ErrorKind::Io,
                    "cannot open VPK: " + path.string());
    }
    in.seekg(0, std::ios::end);
    const auto end = in.tellg();
    if (end < 12)
    {
        return Fail(ErrorKind::InvalidArgument,
                    "VPK smaller than header: " + path.string());
    }
    const auto file_size = static_cast<std::uint64_t>(end);
    in.seekg(0);

    std::array<std::uint8_t, 28> header{};
    auto header_span = std::span(header);
    in.read(reinterpret_cast<char *>(header.data()), 12);
    if (!in)
    {
        return Fail(ErrorKind::Io,
                    "cannot read VPK header: " + path.string());
    }
    if (Le32(header_span.first(4)) != kVpkMagic)
    {
        return Fail(ErrorKind::InvalidArgument,
                    "bad VPK magic: " + path.string());
    }
    const std::uint32_t version = Le32(header_span.subspan(4, 4));
    std::uint64_t header_size = 0;
    if (version == 1)
    {
        header_size = 12;
    }
    else if (version == 2)
    {
        header_size = 28;
        const auto v2 = header_span.subspan(12, 16);
        in.read(reinterpret_cast<char *>(v2.data()),
                static_cast<std::streamsize>(v2.size()));
        if (!in)
        {
            return Fail(ErrorKind::Io,
                        "cannot read VPK v2 header: " + path.string());
        }
    }
    else
    {
        return Fail(ErrorKind::InvalidArgument,
                    "unsupported VPK version " + std::to_string(version));
    }

    const std::uint64_t tree_size = Le32(header_span.subspan(8, 4));
    if (tree_size > file_size || header_size + tree_size > file_size)
    {
        return Fail(ErrorKind::InvalidArgument,
                    "VPK tree exceeds file: " + path.string());
    }
    if (tree_size > 512ull * 1024 * 1024)
    {
        return Fail(ErrorKind::InvalidArgument,
                    "VPK tree too large: " + path.string());
    }

    in.seekg(static_cast<std::streamoff>(header_size));
    std::vector<std::uint8_t> tree(static_cast<std::size_t>(tree_size));
    in.read(reinterpret_cast<char *>(tree.data()),
            static_cast<std::streamsize>(tree.size()));
    if (!in)
    {
        return Fail(ErrorKind::Io,
                    "cannot read VPK tree: " + path.string());
    }

    const std::uint64_t data_offset = header_size + tree_size;
    const std::span<const std::uint8_t> tree_span(tree);
    std::size_t offset = 0;
    while (offset + 2 <= tree_span.size())
    {
        if (Le16(tree_span.subspan(offset)) == kTreeTerminator)
            return {};

        std::string extension;
        std::string directory;
        std::string filename;
        if (!ReadString(tree_span, offset, extension) ||
            !ReadString(tree_span, offset, directory) ||
            !ReadString(tree_span, offset, filename))
        {
            return Fail(ErrorKind::InvalidArgument,
                        "truncated VPK directory tree: " + path.string());
        }

        if (offset + 16 > tree_span.size())
        {
            return Fail(ErrorKind::InvalidArgument,
                        "truncated VPK entry: " + path.string());
        }
        const auto entry = tree_span.subspan(offset, 16);
        const std::uint16_t preload = Le16(entry.subspan(4, 2));
        const std::uint16_t archive = Le16(entry.subspan(6, 2));
        const std::uint32_t entry_offset = Le32(entry.subspan(8, 4));
        const std::uint32_t entry_length = Le32(entry.subspan(12, 4));
        offset += 16;

        if (preload > 0)
        {
            if (offset + preload > tree_span.size())
            {
                return Fail(ErrorKind::InvalidArgument,
                            "VPK preload exceeds tree: " + path.string());
            }
            offset += preload;
        }

        if (archive == kArchiveEmbedded)
        {
            const std::uint64_t begin = data_offset + entry_offset;
            const std::uint64_t end_entry = begin + entry_length;
            if (end_entry < begin || end_entry > file_size)
            {
                return Fail(ErrorKind::InvalidArgument,
                            "VPK embedded file exceeds archive: " +
                                path.string());
            }
        }
    }

    return Fail(ErrorKind::InvalidArgument,
                "VPK directory tree missing terminator: " + path.string());
}

} // namespace bucket_sync
