#include "bucket_sync/download/file_sink.h"

#include <algorithm>
#include <cstring>
#include <vector>

namespace bucket_sync
{

FileSink::FileSink(std::filesystem::path path, std::ofstream out,
                   std::uint64_t total_bytes, ProgressTracker &progress)
    : path_(std::move(path)), out_(std::move(out)), progress_(progress),
      total_bytes_(total_bytes)
{
}

Result<std::unique_ptr<FileSink>>
FileSink::Open(std::filesystem::path path, std::uint64_t resume_bytes,
               std::uint64_t total_bytes, ProgressTracker &progress,
               std::uint64_t hash_buffer_bytes)
{
    if (resume_bytes > total_bytes)
        return Fail("resume offset exceeds total size");

    std::error_code ec;
    std::filesystem::create_directories(path.parent_path(), ec);
    if (ec)
        return Fail("cannot create sink parent: " + ec.message());

    Sha256 hasher;
    if (resume_bytes > 0)
    {
        const std::uint64_t existing = std::filesystem::file_size(path, ec);
        if (ec || existing != resume_bytes)
            return Fail("partial file size changed: expected " +
                        std::to_string(resume_bytes) + ", got " +
                        std::to_string(existing));
        std::ifstream in(path, std::ios::binary);
        if (!in)
            return Fail("cannot open partial file " + path.string());

        const std::uint64_t buffer_size =
            std::max<std::uint64_t>(1, hash_buffer_bytes);
        std::vector<std::byte> buffer(static_cast<std::size_t>(buffer_size));
        std::uint64_t remaining = resume_bytes;
        while (remaining > 0)
        {
            const std::size_t want = static_cast<std::size_t>(
                std::min<std::uint64_t>(remaining, buffer.size()));
            in.read(reinterpret_cast<char *>(buffer.data()),
                    static_cast<std::streamsize>(want));
            const std::streamsize got = in.gcount();
            if (got <= 0)
                return Fail("cannot hash partial file prefix");
            hasher.Update(std::span<const std::byte>(buffer).first(
                static_cast<std::size_t>(got)));
            remaining -= static_cast<std::uint64_t>(got);
        }
    }

    std::ofstream out(path, std::ios::binary |
                                (resume_bytes > 0 ? std::ios::app
                                                  : std::ios::trunc));
    if (!out)
        return Fail("cannot open sink " + path.string());

    auto sink = std::unique_ptr<FileSink>(
        new FileSink(std::move(path), std::move(out), total_bytes, progress));
    sink->hasher_ = std::move(hasher);
    sink->written_ = resume_bytes;
    if (resume_bytes > 0)
        progress.AddBytes(resume_bytes);
    return sink;
}

Result<void> FileSink::Consume(std::span<const std::byte> bytes)
{
    if (bytes.empty())
        return {};
    if (written_ + bytes.size() > total_bytes_)
        return Fail("file sink write exceeds expected size");

    out_.write(reinterpret_cast<const char *>(bytes.data()),
               static_cast<std::streamsize>(bytes.size()));
    if (!out_)
        return Fail("cannot write " + path_.string());
    hasher_.Update(bytes);
    written_ += bytes.size();
    progress_.AddBytes(bytes.size());
    return {};
}

Result<void> FileSink::Finish()
{
    out_.flush();
    if (!out_)
        return Fail("cannot flush " + path_.string());
    out_.close();
    if (!out_)
        return Fail("cannot close " + path_.string());
    if (written_ != total_bytes_)
        return Fail("file sink short write: " + std::to_string(written_) +
                    " of " + std::to_string(total_bytes_));
    return {};
}

std::string FileSink::DigestHex()
{
    return Sha256::Hex(hasher_.Final());
}

} // namespace bucket_sync
