#pragma once

#include "bucket_sync/download/job.h"
#include "bucket_sync/progress.h"
#include "bucket_sync/result.h"
#include "bucket_sync/sha256.h"

#include <cstdint>
#include <filesystem>
#include <fstream>
#include <memory>
#include <span>
#include <string>

namespace bucket_sync
{

// Sequential file sink used by after-mode archives (and later by any streamed
// file). It owns the .part file, the SHA-256 state and progress; resume offset
// is hashed from the existing prefix before appending.
class FileSink final : public ByteSink
{
public:
    static Result<std::unique_ptr<FileSink>>
    Open(std::filesystem::path path, std::uint64_t resume_bytes,
         std::uint64_t total_bytes, ProgressTracker &progress,
         std::uint64_t hash_buffer_bytes);

    [[nodiscard]] Result<void>
    Consume(std::span<const std::byte> bytes) override;
    [[nodiscard]] Result<void> Finish() override;

    [[nodiscard]] std::string DigestHex();
    [[nodiscard]] std::uint64_t BytesWritten() const { return written_; }

private:
    FileSink(std::filesystem::path path, std::ofstream out,
             std::uint64_t total_bytes, ProgressTracker &progress);

    std::filesystem::path path_;
    std::ofstream out_;
    ProgressTracker &progress_;
    std::uint64_t total_bytes_ = 0;
    std::uint64_t written_ = 0;
    Sha256 hasher_;
};

} // namespace bucket_sync
