#pragma once

#include "bucket_sync/result.h"

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <memory>
#include <span>
#include <string>
#include <vector>

namespace bucket_sync
{

// Version banner of the statically linked archive stack (libarchive, zstd,
// zlib). It exists so the extension build fails loudly if any of the three
// archives is missing, and so the load log records what is actually linked.
[[nodiscard]] std::string ArchiveStackVersion();

// Push-based archive extractor. Compressed bytes are fed as they arrive from
// the network; a dedicated thread runs libarchive and writes regular files and
// directories below `destination` (normally a staging directory).
//
// Safety: absolute paths, `..` components, symlinks, hardlinks, devices and
// FIFOs are rejected. The destination itself is created recursively.
class ArchiveExtractor
{
public:
    // `raw_filename` names the output of a bare `.zst`/`.gz` stream (libarchive
    // exposes those as a single entry named "data"). Tar/zip archives keep
    // their entry names.
    explicit ArchiveExtractor(std::filesystem::path destination,
                              std::string raw_filename = {},
                              std::uint64_t queue_bytes = 4u * 1024u * 1024u);
    ~ArchiveExtractor();

    ArchiveExtractor(const ArchiveExtractor &) = delete;
    ArchiveExtractor &operator=(const ArchiveExtractor &) = delete;

    // Feeds a chunk. May block when the internal buffer is full. Returns false
    // once the extraction has failed or was cancelled.
    [[nodiscard]] bool Feed(std::span<const std::byte> bytes);

    // Zero-copy path: caller acquires a reusable buffer, fills it, then hands
    // ownership to the extractor. The buffer returns to the pool after
    // libarchive has consumed it.
    [[nodiscard]] std::vector<std::byte> AcquireBuffer(std::size_t size);
    [[nodiscard]] bool FeedOwned(std::vector<std::byte> bytes);

    // Signals EOF, waits for the extraction thread and returns its result.
    [[nodiscard]] Result<void> Finish();

    // Stops the extraction thread; Finish() still has to be called (or the
    // destructor runs it) to join.
    void Cancel();

    [[nodiscard]] std::size_t Entries() const;

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

} // namespace bucket_sync
