#include "bucket_sync/vpk.h"

#include <cstdint>
#include <cstring>
#include <fstream>
#include <limits>
#include <vector>

namespace bucket_sync
{
namespace
{

constexpr std::uint32_t kVpkMagic = 0x55aa1234u;
constexpr std::uint16_t kArchiveEmbedded = 0x7fffu;
constexpr std::uint16_t kTreeTerminator = 0xffffu;

std::uint16_t Le16(const std::uint8_t *p)
{
    return static_cast<std::uint16_t>(p[0] | (p[1] << 8));
}

std::uint32_t Le32(const std::uint8_t *p)
{
    return static_cast<std::uint32_t>(p[0]) |
           (static_cast<std::uint32_t>(p[1]) << 8) |
           (static_cast<std::uint32_t>(p[2]) << 16) |
           (static_cast<std::uint32_t>(p[3]) << 24);
}

bool ReadString(const std::vector<std::uint8_t> &tree, std::size_t &offset,
                std::string &out)
{
    const std::size_t start = offset;
    while (offset < tree.size() && tree[offset] != 0)
        ++offset;
    if (offset >= tree.size())
        return false;
    out.assign(reinterpret_cast<const char *>(tree.data() + start), offset - start);
    ++offset;
    return true;
}

} // namespace

bool ValidateVpk(const std::filesystem::path &path, std::string &error)
{
    std::ifstream in(path, std::ios::binary);
    if (!in)
    {
        error = "cannot open VPK: " + path.string();
        return false;
    }
    in.seekg(0, std::ios::end);
    const auto end = in.tellg();
    if (end < 12)
    {
        error = "VPK smaller than header: " + path.string();
        return false;
    }
    const auto file_size = static_cast<std::uint64_t>(end);
    in.seekg(0);

    std::uint8_t header[28]{};
    in.read(reinterpret_cast<char *>(header), 12);
    if (!in)
    {
        error = "cannot read VPK header: " + path.string();
        return false;
    }
    if (Le32(header) != kVpkMagic)
    {
        error = "bad VPK magic: " + path.string();
        return false;
    }
    const std::uint32_t version = Le32(header + 4);
    std::uint64_t header_size = 0;
    if (version == 1)
    {
        header_size = 12;
    }
    else if (version == 2)
    {
        header_size = 28;
        in.read(reinterpret_cast<char *>(header + 12), 16);
        if (!in)
        {
            error = "cannot read VPK v2 header: " + path.string();
            return false;
        }
    }
    else
    {
        error = "unsupported VPK version " + std::to_string(version);
        return false;
    }

    const std::uint64_t tree_size = Le32(header + 8);
    if (tree_size > file_size || header_size + tree_size > file_size)
    {
        error = "VPK tree exceeds file: " + path.string();
        return false;
    }
    if (tree_size > 512ull * 1024 * 1024)
    {
        error = "VPK tree too large: " + path.string();
        return false;
    }

    in.seekg(static_cast<std::streamoff>(header_size));
    std::vector<std::uint8_t> tree(static_cast<std::size_t>(tree_size));
    in.read(reinterpret_cast<char *>(tree.data()), static_cast<std::streamsize>(tree.size()));
    if (!in)
    {
        error = "cannot read VPK tree: " + path.string();
        return false;
    }

    const std::uint64_t data_offset = header_size + tree_size;
    std::size_t offset = 0;
    while (offset + 2 <= tree.size())
    {
        if (Le16(tree.data() + offset) == kTreeTerminator)
            return true;

        std::string extension;
        std::string directory;
        std::string filename;
        if (!ReadString(tree, offset, extension) ||
            !ReadString(tree, offset, directory) ||
            !ReadString(tree, offset, filename))
        {
            error = "truncated VPK directory tree: " + path.string();
            return false;
        }

        if (offset + 16 > tree.size())
        {
            error = "truncated VPK entry: " + path.string();
            return false;
        }
        const std::uint16_t preload = Le16(tree.data() + offset + 4);
        const std::uint16_t archive = Le16(tree.data() + offset + 6);
        const std::uint32_t entry_offset = Le32(tree.data() + offset + 8);
        const std::uint32_t entry_length = Le32(tree.data() + offset + 12);
        offset += 16;

        if (preload > 0)
        {
            if (offset + preload > tree.size())
            {
                error = "VPK preload exceeds tree: " + path.string();
                return false;
            }
            offset += preload;
        }

        if (archive == kArchiveEmbedded)
        {
            const std::uint64_t begin = data_offset + entry_offset;
            const std::uint64_t end_entry = begin + entry_length;
            if (end_entry < begin || end_entry > file_size)
            {
                error = "VPK embedded file exceeds archive: " + path.string();
                return false;
            }
        }
    }

    error = "VPK directory tree missing terminator: " + path.string();
    return false;
}

} // namespace bucket_sync
