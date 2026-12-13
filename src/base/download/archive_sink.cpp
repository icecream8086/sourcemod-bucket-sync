#include "bucket_sync/download/archive_sink.h"

#include <utility>

namespace bucket_sync
{

ArchiveSink::ArchiveSink(std::filesystem::path staging,
                         std::string raw_filename,
                         std::uint64_t queue_bytes,
                         ProgressTracker &progress)
    : extractor_(std::move(staging), std::move(raw_filename), queue_bytes),
      progress_(progress)
{
}

Result<void> ArchiveSink::Consume(std::span<const std::byte> bytes)
{
    if (bytes.empty())
        return {};
    hasher_.Update(bytes);
    progress_.AddBytes(static_cast<std::uint64_t>(bytes.size()));
    if (!extractor_.Feed(bytes))
    {
        const Result<void> finish = extractor_.Finish();
        return Fail(finish ? "archive extraction failed"
                           : finish.error().message);
    }
    return {};
}

std::vector<std::byte> ArchiveSink::AcquireBuffer(std::size_t size)
{
    return extractor_.AcquireBuffer(size);
}

Result<void> ArchiveSink::ConsumeOwned(std::vector<std::byte> bytes)
{
    if (bytes.empty())
        return {};
    hasher_.Update(bytes);
    progress_.AddBytes(static_cast<std::uint64_t>(bytes.size()));
    if (!extractor_.FeedOwned(std::move(bytes)))
    {
        const Result<void> finish = extractor_.Finish();
        return Fail(finish ? "archive extraction failed"
                           : finish.error().message);
    }
    return {};
}

Result<void> ArchiveSink::Finish()
{
    return extractor_.Finish();
}

std::string ArchiveSink::DigestHex()
{
    return Sha256::Hex(hasher_.Final());
}

std::size_t ArchiveSink::Entries() const
{
    return extractor_.Entries();
}

void ArchiveSink::Cancel()
{
    extractor_.Cancel();
}

} // namespace bucket_sync
