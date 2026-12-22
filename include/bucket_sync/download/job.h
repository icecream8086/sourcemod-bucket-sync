#pragma once

#include "bucket_sync/byte_source.h"
#include "bucket_sync/config.h"

#include <cstdint>
#include <filesystem>
#include <memory>
#include <optional>
#include <span>
#include <string>

namespace bucket_sync
{

// One concrete output produced by a sync run. Object keys and resolved remote
// parts differ only in their ByteSource; state identity binds the configured
// entry to the concrete part.
struct DownloadJob
{
    std::string label; // object key or part URL, for logs and errors
    std::string display_key; // stable configured source label for status UI
    // Manifest identity. Object keys use the key; remote parts bind the
    // configured page URL to the concrete part so a cached run can skip
    // resolution and still prove the file belongs to this entry.
    std::string state_key;
    std::filesystem::path target; // absolute destination file
    std::optional<std::string> sha256; // expected digest of this file
    ExtractMode extract = ExtractMode::None;
    std::unique_ptr<ByteSource> source;
    std::string archive_name; // filename used for bare-gz single names
    bool renamed = false;     // destination basename differs (log hint)
};

// Consumer for sequential bytes. FileSink/ArchiveSink implement policy, while
// a single sequential engine owns retry/progress/cancel.
class ByteSink
{
public:
    virtual ~ByteSink() = default;
    [[nodiscard]] virtual Result<void> Consume(std::span<const std::byte> bytes) = 0;
    [[nodiscard]] virtual Result<void> Finish() = 0;
};

} // namespace bucket_sync
