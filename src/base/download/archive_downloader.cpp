#include "bucket_sync/download/archive_downloader.h"
#include "bucket_sync/ownership_repository.h"

#include "bucket_sync/archive_manifest.h"
#include "bucket_sync/archive.h"
#include "bucket_sync/download/archive_sink.h"
#include "bucket_sync/download/file_sink.h"
#include "bucket_sync/download/publisher.h"
#include "bucket_sync/download/retry.h"
#include "bucket_sync/download/sequential.h"
#include "bucket_sync/sha256.h"

#include <algorithm>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <limits>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <system_error>
#include <vector>

namespace bucket_sync
{
namespace
{
#ifdef BUCKET_ARCHIVE_ENABLED
std::string PathString(const std::filesystem::path &path)
{
    return path.string();
}

// A queue smaller than one read buffer forces strict lock-step: the reader
// cannot get a second chunk ready while libarchive consumes the first. Keep at
// least two chunks of queue by default; the configured value remains a floor.
std::uint64_t ArchiveQueueBytes(const SyncOptions &options)
{
    const std::uint64_t chunk = options.download.chunk_size;
    const std::uint64_t two_chunks =
        chunk > std::numeric_limits<std::uint64_t>::max() / 2
            ? std::numeric_limits<std::uint64_t>::max()
            : chunk * 2;
    return std::max(options.archive.queue_bytes, two_chunks);
}

// Archive-specific copy loop: acquire an owned buffer from the extractor's
// pool, read directly into it, then hand ownership to libarchive. No extra
// 8 MiB Feed copy per chunk.
Result<void> SequentialCopyArchive(
    const SequentialRead &read, ArchiveSink &sink,
    const CancellationToken &token, std::uint64_t chunk_size)
{
    const std::size_t size = static_cast<std::size_t>(
        std::max<std::uint64_t>(1, chunk_size));
    while (true)
    {
        if (token.IsCancelled())
            return Fail("cancelled");
        std::vector<std::byte> buffer = sink.AcquireBuffer(size);
        Result<std::size_t> got = read(buffer);
        if (!got)
            return Fail(got.error().message);
        if (*got == 0)
            return {};
        if (*got > buffer.size())
            return Fail("archive read returned more bytes than the buffer");
        buffer.resize(*got);
        Result<void> consumed = sink.ConsumeOwned(std::move(buffer));
        if (!consumed)
            return consumed;
    }
}

std::string SingleArchiveFileName(std::string_view key)
{
    std::string name = std::filesystem::path(std::string(key)).filename().string();    std::string lower = name;
    std::transform(lower.begin(), lower.end(), lower.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    if (lower.size() >= 8 && lower.compare(lower.size() - 8, 8, ".tar.zst") == 0)
        return {};
    if (lower.size() >= 7 && lower.compare(lower.size() - 7, 7, ".tar.gz") == 0)
        return {};
    if (lower.size() >= 4 && lower.compare(lower.size() - 4, 4, ".zst") == 0)
        return name.substr(0, name.size() - 4);
    if (lower.size() >= 3 && lower.compare(lower.size() - 3, 3, ".gz") == 0)
        return name.substr(0, name.size() - 3);
    return name;
}

// A partially downloaded after-mode archive is only reusable when it belongs
// to the same source identity and total size. The sidecar is also removed by
// sync clean (see RemoveExtractionStaging).
std::filesystem::path ArchiveMetaPath(const std::filesystem::path &archive_temp)
{
    return std::filesystem::path(archive_temp.string() + ".meta");
}

struct ArchiveMeta
{
    std::uint64_t size = 0;
    std::string identity;
    std::string state_key;
};

bool WriteArchiveMeta(const std::filesystem::path &archive_temp,
                      std::string_view label, std::uint64_t size,
                      std::string_view identity, std::string_view state_key)
{
    std::ofstream out(ArchiveMetaPath(archive_temp),
                      std::ios::binary | std::ios::trunc);
    if (!out)
        return false;
    out << label << '\n' << size << '\n' << identity << '\n'
        << state_key << '\n';
    return static_cast<bool>(out);
}

[[nodiscard]] std::optional<ArchiveMeta>
ReadArchiveMeta(const std::filesystem::path &archive_temp, std::string_view label)
{
    std::ifstream in(ArchiveMetaPath(archive_temp), std::ios::binary);
    if (!in)
        return std::nullopt;
    ArchiveMeta meta;
    std::string stored_label;
    std::getline(in, stored_label);
    if (!(in >> meta.size))
        return std::nullopt;
    in.ignore(std::numeric_limits<std::streamsize>::max(), '\n');
    std::getline(in, meta.identity);
    std::getline(in, meta.state_key);
    if (meta.state_key.empty())
        meta.state_key = stored_label;
    if (stored_label != label)
        return std::nullopt;
    return meta;
}
#endif
} // namespace

ArchiveDownloader::ArchiveDownloader(Context context)
    : context_(std::move(context))
{
}

void ArchiveDownloader::Log(std::string_view message) const
{
    if (context_.log)
        context_.log(message);
}
#ifdef BUCKET_ARCHIVE_ENABLED

bool ArchiveDownloader::FinishArchive(
    const DownloadJob &item, std::uint64_t, const std::filesystem::path &target,
    const std::filesystem::path &staging, std::uint64_t size,
    std::size_t entries, std::chrono::steady_clock::time_point start,
    StagedArchive *staged, std::string &error)
{
    std::map<std::string, StateStore::ArchiveFile> manifest;
    std::string manifest_error;
    const bool manifest_ready =
        BuildArchiveManifest(staging, manifest, manifest_error);
    if (!manifest_ready)
    {
        error = "archive manifest failed: " + manifest_error;
        return false;
    }
    StateStore::ArchiveEntry record = MakeArchiveManifestEntry(
        item.state_key, size, item.source->Identity(), manifest);
    StateStore::ArchiveEntries manifest_entries;
    manifest_entries.emplace(item.state_key, record);
    const TargetGeneration generation =
        AssignArchiveGeneration(manifest_entries);
    record.target_generation = generation;

    if (staged != nullptr)
    {
        staged->target = target;
        staged->staging = staging;
        staged->state_key = item.state_key;
        staged->identity = item.source->Identity();
        staged->size = size;
        staged->entries = entries;
        staged->manifest_ready = manifest_ready;
        staged->target_generation = generation;
        staged->files = std::move(manifest);
        const auto elapsed =
            std::chrono::duration_cast<std::chrono::milliseconds>(
                std::chrono::steady_clock::now() - start);
        Log("archive staged key=" + item.label + " files=" +
            std::to_string(entries) + " ms=" + std::to_string(elapsed.count()));
        return true;
    }

    if (!WriteArchiveGenerationMarker(staging, generation, error))
        return false;

    ArchiveManifestStore manifests =
        context_.ownership
            ? context_.ownership->Manifests()
            : OwnershipRepository(context_.options.state_path).Manifests();
    std::filesystem::path manifest_temp;
    if (!manifests.WriteTemp(target, manifest_entries, manifest_temp, error))
        return false;

    if (!PublishExtracted(staging, target, error))
    {
        std::error_code ignored;
        std::filesystem::remove(manifest_temp, ignored);
        return false;
    }

    if (!manifests.Commit(manifest_temp, target, error))
        return false;

    if (context_.state.HasPath())
    {
        context_.state.UpdateArchive(context_.targets.state_key(target),
                                     item.state_key, std::move(record));
        Result<void> saved =
            context_.ownership
                ? context_.ownership->SaveState(context_.state)
                : OwnershipRepository(context_.options.state_path)
                      .SaveState(context_.state);
        if (!saved)
            Log("archive state save failed: " + saved.error().Format());
    }
    context_.progress.FileFinished();
    const auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - start);
    Log("archive done key=" + item.label + " files=" +
        std::to_string(entries) + " ms=" + std::to_string(elapsed.count()));
    return true;
}

bool ArchiveDownloader::DownloadArchiveDirect(
    const DownloadJob &item, std::uint64_t index,
    const std::filesystem::path &staging, StagedArchive *staged,
    std::string &error)
{
    const SyncOptions &options = context_.options;
    const std::filesystem::path target = item.target;
    if (staging.empty())
    {
        error = "extraction dest has no directory name: " + PathString(target);
        return false;
    }

    std::error_code ec;
    std::filesystem::remove_all(staging, ec);
    std::filesystem::create_directories(target.parent_path(), ec);
    if (ec)
    {
        error = "cannot create staging parent: " + ec.message();
        return false;
    }

    auto remove_staging = [&]() {
        std::error_code ignored;
        std::filesystem::remove_all(staging, ignored);
    };

    const Result<std::uint64_t> measured_size = item.source->Size();
    if (!measured_size)
    {
        error = measured_size.error().message;
        return false;
    }
    const std::uint64_t size = *measured_size;
    context_.progress.FileStartedAdjustTotal(index, size);
    const auto file_start = std::chrono::steady_clock::now();
    Log("archive start key=" + item.label + " dest=" + PathString(target) +
        " mode=direct size=" + std::to_string(size));

    std::string stream_error;
    std::unique_ptr<ByteStream> stream =
        item.source->OpenStream(&stream_error);
    if (!stream)
    {
        remove_staging();
        error = "direct streaming unavailable: " + stream_error;
        return false;
    }

    ArchiveSink sink(staging, SingleArchiveFileName(item.archive_name),
                     ArchiveQueueBytes(options), context_.progress);
    std::uint64_t consumed = 0;
    const SequentialRead read = [&](std::span<std::byte> out) {
        Result<std::size_t> got = stream->Read(out);
        if (got)
            consumed += *got;
        return got;
    };
    const Result<void> copied = SequentialCopyArchive(
        read, sink, context_.token, options.download.chunk_size);
    if (!copied)
    {
        sink.Cancel();
        (void)sink.Finish();
        remove_staging();
        error = copied.error().message;
        return false;
    }
    if (consumed != size)
    {
        sink.Cancel();
        (void)sink.Finish();
        remove_staging();
        error = "archive short stream: got " + std::to_string(consumed) +
                " of " + std::to_string(size);
        return false;
    }

    const Result<void> finish = sink.Finish();
    if (!finish)
    {
        remove_staging();
        error = finish.error().message;
        return false;
    }
    if (context_.token.IsCancelled())
    {
        sink.Cancel();
        remove_staging();
        error = "cancelled";
        return false;
    }

    if (options.download.verify_sha256 && item.sha256)
    {
        const std::string digest = sink.DigestHex();
        if (digest != *item.sha256)
        {
            remove_staging();
            error = "sha256 mismatch for " + item.label;
            return false;
        }
    }

    if (!FinishArchive(item, index, target, staging, size, sink.Entries(),
                       file_start, staged, error))
    {
        remove_staging();
        return false;
    }
    return true;
}

bool ArchiveDownloader::DownloadArchiveRangeStream(
    const DownloadJob &item, std::uint64_t index,
    const std::filesystem::path &staging, StagedArchive *staged,
    std::string &error)
{
    const SyncOptions &options = context_.options;
    const std::filesystem::path target = item.target;
    if (staging.empty())
    {
        error = "extraction dest has no directory name: " + PathString(target);
        return false;
    }

    std::error_code ec;
    std::filesystem::remove_all(staging, ec);
    std::filesystem::create_directories(target.parent_path(), ec);
    if (ec)
    {
        error = "cannot create staging parent: " + ec.message();
        return false;
    }
    auto remove_staging = [&]() {
        std::error_code ignored;
        std::filesystem::remove_all(staging, ignored);
    };

    const Result<std::uint64_t> measured_size = item.source->Size();
    if (!measured_size)
    {
        error = measured_size.error().message;
        return false;
    }
    const std::uint64_t size = *measured_size;
    context_.progress.FileStartedAdjustTotal(index, size);
    const auto file_start = std::chrono::steady_clock::now();
    Log("archive start key=" + item.label + " dest=" + PathString(target) +
        " mode=stream-ranged size=" + std::to_string(size));

    ArchiveSink sink(staging, SingleArchiveFileName(item.archive_name),
                     ArchiveQueueBytes(options), context_.progress);

    std::uint64_t offset = 0;
    const SequentialRead read = [&](std::span<std::byte> out) -> Result<std::size_t> {
        if (offset >= size)
            return 0;
        const std::uint64_t length =
            std::min<std::uint64_t>(out.size(), size - offset);
        if (!context_.read_range(*item.source, offset, out.first(
                                 static_cast<std::size_t>(length)), error))
            return Fail(error);
        offset += length;
        return static_cast<std::size_t>(length);
    };
    const Result<void> copied = SequentialCopyArchive(
        read, sink, context_.token, options.download.chunk_size);
    if (!copied)
    {
        sink.Cancel();
        (void)sink.Finish();
        remove_staging();
        error = copied.error().message;
        return false;
    }
    if (offset != size)
    {
        sink.Cancel();
        (void)sink.Finish();
        remove_staging();
        error = "archive short stream: got " + std::to_string(offset) +
                " of " + std::to_string(size);
        return false;
    }

    const Result<void> finish = sink.Finish();
    if (!finish)
    {
        remove_staging();
        error = finish.error().message;
        return false;
    }
    if (context_.token.IsCancelled())
    {
        remove_staging();
        error = "cancelled";
        return false;
    }

    if (options.download.verify_sha256 && item.sha256)
    {
        const std::string digest = sink.DigestHex();
        if (digest != *item.sha256)
        {
            remove_staging();
            error = "sha256 mismatch for " + item.label;
            return false;
        }
    }

    if (!FinishArchive(item, index, target, staging, size, sink.Entries(),
                       file_start, staged, error))
    {
        remove_staging();
        return false;
    }
    return true;
}

bool ArchiveDownloader::Run(const DownloadJob &item, std::uint64_t index,
                            std::string &error)
{
    return RunMode(item, index, TargetPolicy::staging_for(item.target), nullptr,
                   error);
}

bool ArchiveDownloader::RunStaged(const DownloadJob &item, std::uint64_t index,
                                  const std::filesystem::path &staging,
                                  StagedArchive &staged, std::string &error)
{
    if (!RunMode(item, index, staging, &staged, error))
        return false;
    staged.target = item.target;
    staged.state_key = item.state_key;
    staged.staging = staging;
    return true;
}

bool ArchiveDownloader::RunMode(const DownloadJob &item, std::uint64_t index,
                                const std::filesystem::path &staging,
                                StagedArchive *staged, std::string &error)
{
    const SyncOptions &options = context_.options;
    if (item.extract == ExtractMode::Stream)
    {
        if (options.download.transport != TransportPolicy::Direct)
            return DownloadArchiveRangeStream(item, index, staging, staged, error);

        // A direct stream has no resume point: a retry restarts from byte 0.
        const unsigned attempts = options.download.retries + 1;
        const auto deadline = std::chrono::steady_clock::now() +
                              std::chrono::seconds(
                                  options.download.retry_budget_seconds);
        for (unsigned attempt = 0;; ++attempt)
        {
            if (DownloadArchiveDirect(item, index, staging, staged, error))
                return true;
            if (context_.token.IsCancelled() ||
                IsUnrecoverableError(error) ||
                error.find("direct streaming unavailable") != std::string::npos)
                return false;
            if (!context_.unlimited_retry)
            {
                if (attempt + 1 >= attempts)
                    return false;
                if (options.download.retry_budget_seconds > 0 &&
                    std::chrono::steady_clock::now() >= deadline)
                    return false;
            }
            const unsigned exponent = std::min<unsigned>(attempt, 20);
            std::uint64_t backoff = std::min<std::uint64_t>(
                options.download.retry_backoff_max_ms,
                static_cast<std::uint64_t>(
                    options.download.retry_backoff_ms) *
                    (std::uint64_t{1} << exponent));
            if (backoff == 0)
                backoff = 1;
            Log("direct stream retry key=" + item.label + " attempt=" +
                std::to_string(attempt + 1) + " ms=" +
                std::to_string(backoff) + " err=" + error);
            SleepUnlessCancelled(context_.token, backoff);
        }
    }
    if (item.extract != ExtractMode::After)
    {
        error = "DownloadArchive reached with non-after extraction mode";
        return false;
    }
    const std::string &key = item.label;
    const std::filesystem::path target = item.target;
    if (staging.empty())
    {
        error = "extraction dest has no directory name: " + PathString(target);
        return false;
    }
    const std::filesystem::path archive_temp =
        std::filesystem::path(staging.string() + ".part");
    const std::filesystem::path archive_meta = ArchiveMetaPath(archive_temp);

    // Stream mode keeps no compressed bytes, so a failure discards everything.
    // After mode keeps the compressed file (and its identity sidecar) so the
    // next run can resume from the last complete byte.
    auto remove_staging = [&]() {
        std::error_code ignored;
        std::filesystem::remove_all(staging, ignored);
    };
    auto remove_archive = [&]() {
        std::error_code ignored;
        std::filesystem::remove(archive_temp, ignored);
        std::filesystem::remove(archive_meta, ignored);
    };

    std::error_code ec;
    std::filesystem::remove_all(staging, ec);
    std::filesystem::create_directories(target.parent_path(), ec);
    if (ec)
    {
        error = "cannot create staging parent: " + ec.message();
        return false;
    }

    const Result<std::uint64_t> measured_size = item.source->Size();
    if (!measured_size)
    {
        error = measured_size.error().message;
        return false;
    }
    const std::uint64_t size = *measured_size;

    context_.progress.FileStartedAdjustTotal(index, size);
    const auto file_start = std::chrono::steady_clock::now();
    Log("archive start key=" + key + " dest=" + PathString(target) +
        " mode=after size=" + std::to_string(size));

    ArchiveExtractor extractor(staging, SingleArchiveFileName(item.archive_name),
                               ArchiveQueueBytes(options));
    const std::uint64_t buffer_size =
        std::max<std::uint64_t>(1, options.download.chunk_size);
    std::vector<std::byte> buffer(static_cast<std::size_t>(buffer_size));

    std::unique_ptr<FileSink> file_sink;
    std::uint64_t offset = 0;
    {
        // Resume only when the sidecar proves the partial belongs to this
        // source identity and total size.
        std::uint64_t resume = 0;
        if (std::filesystem::exists(archive_temp, ec))
        {
            const auto meta = ReadArchiveMeta(archive_temp, item.label);
            const auto existing = std::filesystem::file_size(archive_temp, ec);
            const std::string identity = item.source->Identity();
            const bool can_resume =
                !ec && meta && meta->size == size && !identity.empty() &&
                meta->identity == identity && existing <= size;
            if (can_resume)
                resume = existing;
            else
            {
                remove_archive();
                ec.clear();
            }
        }
        auto opened = FileSink::Open(archive_temp, resume, size, context_.progress,
                                     buffer_size);
        if (!opened)
        {
            extractor.Cancel();
            (void)extractor.Finish();
            remove_staging();
            remove_archive();
            error = opened.error().message;
            return false;
        }
        file_sink = std::move(*opened);
        if (resume > 0)
        {
            offset = resume;
            Log("archive resume key=" + key + " offset=" +
                std::to_string(resume));
        }
        if (resume == 0)
        {
            // A missing sidecar only costs the next resume, not this run.
            if (!WriteArchiveMeta(archive_temp, item.label, size,
                                  item.source->Identity(), item.state_key))
                Log("archive meta write failed: " +
                    PathString(archive_meta));
        }
    }
    const SequentialRead read = [&](std::span<std::byte> out) -> Result<std::size_t> {
        if (offset >= size)
            return 0;
        const std::uint64_t length =
            std::min<std::uint64_t>(out.size(), size - offset);
        if (!context_.read_range(*item.source, offset,
                                out.first(static_cast<std::size_t>(length)),
                                error))
            return Fail(error);
        offset += length;
        return static_cast<std::size_t>(length);
    };
    const Result<void> copied =
        SequentialCopy(read, *file_sink, context_.token, buffer);
    if (!copied)
    {
        // Keep the partial file for the next resume.
        error = copied.error().message;
        return false;
    }
    if (offset != size)
    {
        error = "archive short read: got " + std::to_string(offset) +
                " of " + std::to_string(size);
        return false;
    }
    const Result<void> sink_finish = file_sink->Finish();
    if (!sink_finish)
    {
        error = sink_finish.error().message;
        return false;
    }

    // A cancel arriving after the last range read must still abort before the
    // staging tree is published.
    if (context_.token.IsCancelled())
    {
        extractor.Cancel();
        (void)extractor.Finish();
        remove_staging();
        error = "cancelled";
        return false;
    }

    const bool verify = options.download.verify_sha256 && item.sha256.has_value();
    if (verify)
    {
        const std::string actual = file_sink->DigestHex();
        if (actual != *item.sha256)
        {
            extractor.Cancel();
            (void)extractor.Finish();
            remove_staging();
            remove_archive();
            error = "sha256 mismatch for " + key + " expected=" +
                    *item.sha256 + " actual=" + actual;
            return false;
        }
    }

    {
        std::ifstream archive_in(archive_temp, std::ios::binary);
        if (!archive_in)
        {
            extractor.Cancel();
            (void)extractor.Finish();
            remove_staging();
            remove_archive();
            error = "cannot reopen " + PathString(archive_temp);
            return false;
        }
        while (archive_in)
        {
            archive_in.read(reinterpret_cast<char *>(buffer.data()),
                            static_cast<std::streamsize>(buffer.size()));
            const std::streamsize got = archive_in.gcount();
            if (got <= 0)
                break;
            const std::span<const std::byte> chunk =
                std::span<const std::byte>(buffer).first(
                    static_cast<std::size_t>(got));
            if (!extractor.Feed(chunk))
            {
                const Result<void> finish = extractor.Finish();
                extractor.Cancel();
                remove_staging();
                remove_archive();
                error = finish ? "archive extraction failed"
                               : finish.error().message;
                return false;
            }
        }
        remove_archive();
    }

    const Result<void> finish = extractor.Finish();
    if (!finish)
    {
        remove_staging();
        remove_archive();
        error = finish.error().message;
        return false;
    }

    if (context_.token.IsCancelled())
    {
        remove_staging();
        error = "cancelled";
        return false;
    }

    if (!FinishArchive(item, index, target, staging, size,
                       extractor.Entries(), file_start, staged, error))
    {
        remove_staging();
        return false;
    }
    return true;
}

#endif

} // namespace bucket_sync
