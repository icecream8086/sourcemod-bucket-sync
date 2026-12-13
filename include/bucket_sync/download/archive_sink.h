#pragma once

#include "bucket_sync/archive.h"
#include "bucket_sync/download/job.h"
#include "bucket_sync/progress.h"
#include "bucket_sync/sha256.h"

#include <cstdint>
#include <filesystem>
#include <string>
#include <vector>

namespace bucket_sync
{

// ByteSink that feeds compressed bytes to libarchive while hashing and
// advancing progress. It owns no target/state/publish policy.
class ArchiveSink final : public ByteSink
{
public:
    ArchiveSink(std::filesystem::path staging, std::string raw_filename,
                std::uint64_t queue_bytes, ProgressTracker &progress);

    [[nodiscard]] Result<void>
    Consume(std::span<const std::byte> bytes) override;
    [[nodiscard]] std::vector<std::byte> AcquireBuffer(std::size_t size);
    [[nodiscard]] Result<void> ConsumeOwned(std::vector<std::byte> bytes);
    [[nodiscard]] Result<void> Finish() override;

    [[nodiscard]] std::string DigestHex();
    [[nodiscard]] std::size_t Entries() const;
    void Cancel();

private:
    ArchiveExtractor extractor_;
    ProgressTracker &progress_;
    Sha256 hasher_;
};

} // namespace bucket_sync
