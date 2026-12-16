#include "bucket_sync/archive.h"
#include "bucket_sync/backend.h"
#include "bucket_sync/downloader.h"
#include "maintenance_test_helpers.h"

#include <archive.h>
#include <archive_entry.h>
#include <zlib.h>
#include <zstd.h>

#include <clocale>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <string>
#include <vector>

#ifndef BUCKET_TEST_DATA_DIR
#define BUCKET_TEST_DATA_DIR "tests/data"
#endif

namespace
{

bucket_sync::OwnershipRepository TestOwnership(const bucket_sync::SyncConfig &config)
{
    return bucket_sync::OwnershipRepository(config.options.state_path);
}

class MemoryStream final : public bucket_sync::ByteStream
{
public:
    explicit MemoryStream(std::string data) : data_(std::move(data)) {}

    [[nodiscard]] bucket_sync::Result<std::size_t>
    Read(std::span<std::byte> out) override
    {
        const std::size_t count =
            std::min<std::size_t>(out.size(), data_.size() - offset_);
        const auto source = std::span(data_).subspan(offset_, count);
        std::transform(source.begin(), source.end(), out.begin(),
                       [](char c) {
                           return static_cast<std::byte>(
                               static_cast<unsigned char>(c));
                       });
        offset_ += count;
        return count;
    }

private:
    std::string data_;
    std::size_t offset_ = 0;
};

class MemoryBackend final : public bucket_sync::StorageBackend
{
public:
    std::map<std::string, std::string> objects;
    unsigned range_calls = 0;
    bool stream_enabled = false;
    bool short_stream = false;

    bucket_sync::Result<bucket_sync::ObjectInfo>
    Stat(std::string_view key) override
    {
        const auto it = objects.find(std::string(key));
        if (it == objects.end())
            return bucket_sync::Fail("not found");
        bucket_sync::ObjectInfo info;
        info.size = it->second.size();
        // A stable source identity lets after-mode resume work in tests just
        // like an OpenDAL etag in production.
        info.etag = std::to_string(std::hash<std::string>{}(it->second));
        return info;
    }

    bucket_sync::Result<void> ReadRange(std::string_view key,
                                        std::uint64_t offset,
                                        std::span<std::byte> out) override
    {
        ++range_calls;
        const auto it = objects.find(std::string(key));
        if (it == objects.end() || offset + out.size() > it->second.size())
            return bucket_sync::Fail("range not found");
        const auto source =
            std::span(it->second).subspan(static_cast<std::size_t>(offset),
                                          out.size());
        std::transform(source.begin(), source.end(), out.begin(),
                       [](char c) {
                           return static_cast<std::byte>(
                               static_cast<unsigned char>(c));
                       });
        return {};
    }

    bucket_sync::Result<std::unique_ptr<bucket_sync::ByteStream>>
    OpenReader(std::string_view key,
               const bucket_sync::ReaderTuning &) override
    {
        if (!stream_enabled)
            return bucket_sync::Fail("streaming disabled in test backend");
        const auto it = objects.find(std::string(key));
        if (it == objects.end())
            return bucket_sync::Fail("not found");
        std::unique_ptr<bucket_sync::ByteStream> stream =
            std::make_unique<MemoryStream>(
                short_stream && it->second.size() > 1
                    ? it->second.substr(0, it->second.size() - 1)
                    : it->second);
        return stream;
    }
};

// Fails one ReadRange call (after earlier calls wrote bytes), to emulate a
// dropped connection halfway through an after-mode archive download.
class FlakyBackend final : public bucket_sync::StorageBackend
{
public:
    FlakyBackend(MemoryBackend &inner, unsigned fail_call)
        : inner_(inner), fail_call_(fail_call)
    {
    }

    bucket_sync::Result<bucket_sync::ObjectInfo>
    Stat(std::string_view key) override
    {
        return inner_.Stat(key);
    }

    bucket_sync::Result<void> ReadRange(std::string_view key,
                                        std::uint64_t offset,
                                        std::span<std::byte> out) override
    {
        ++calls_;
        if (calls_ == fail_call_)
            return bucket_sync::Fail("range not found");
        return inner_.ReadRange(key, offset, out);
    }

private:
    MemoryBackend &inner_;
    unsigned fail_call_;
    unsigned calls_ = 0;
};

class RecordingBackend final : public bucket_sync::StorageBackend
{
public:
    explicit RecordingBackend(MemoryBackend &inner) : inner_(inner) {}

    bucket_sync::Result<bucket_sync::ObjectInfo>
    Stat(std::string_view key) override
    {
        return inner_.Stat(key);
    }

    bucket_sync::Result<void> ReadRange(std::string_view key,
                                        std::uint64_t offset,
                                        std::span<std::byte> out) override
    {
        offsets_.push_back(offset);
        return inner_.ReadRange(key, offset, out);
    }

    [[nodiscard]] const std::vector<std::uint64_t> &Offsets() const
    {
        return offsets_;
    }

private:
    MemoryBackend &inner_;
    std::vector<std::uint64_t> offsets_;
};

std::string ArchiveError(struct archive *a)
{
    const char *message = archive_error_string(a);
    return message ? message : "unknown libarchive error";
}

bool WriteArchive(const std::filesystem::path &path, bool zstd,
                  const std::string &entry_name, const std::string &content,
                  bool symlink = false)
{
    struct archive *a = archive_write_new();
    if (a == nullptr)
        return false;

    bool ok = archive_write_set_format_pax_restricted(a) == ARCHIVE_OK;
    if (ok)
    {
        const int filter = zstd ? archive_write_add_filter_zstd(a)
                                : archive_write_add_filter_gzip(a);
        ok = filter == ARCHIVE_OK;
    }
    if (!ok)
    {
        std::cerr << "write setup: " << ArchiveError(a) << '\n';
        archive_write_free(a);
        return false;
    }

    const std::string name = path.string();
    if (archive_write_open_filename(a, name.c_str()) != ARCHIVE_OK)
    {
        std::cerr << "open " << name << ": " << ArchiveError(a) << '\n';
        archive_write_free(a);
        return false;
    }

    struct archive_entry *entry = archive_entry_new();
    archive_entry_set_pathname(entry, entry_name.c_str());
    archive_entry_set_perm(entry, 0644);
    if (symlink)
    {
        archive_entry_set_filetype(entry, AE_IFLNK);
        archive_entry_set_size(entry, 0);
        archive_entry_set_symlink(entry, content.c_str());
    }
    else
    {
        archive_entry_set_filetype(entry, AE_IFREG);
        archive_entry_set_size(entry, static_cast<la_int64_t>(content.size()));
    }

    ok = archive_write_header(a, entry) == ARCHIVE_OK;
    if (ok && !symlink)
    {
        const la_ssize_t written =
            archive_write_data(a, content.data(), content.size());
        ok = written == static_cast<la_ssize_t>(content.size());
    }
    if (!ok)
        std::cerr << "write " << name << ": " << ArchiveError(a) << '\n';

    archive_entry_free(entry);
    archive_write_close(a);
    archive_write_free(a);
    return ok;
}

bool WriteGzip(const std::filesystem::path &path, const std::string &content)
{
    gzFile file = gzopen(path.string().c_str(), "wb");
    if (file == nullptr)
        return false;
    const int written = gzwrite(file, content.data(),
                                static_cast<unsigned>(content.size()));
    const int close_status = gzclose(file);
    return written == static_cast<int>(content.size()) && close_status == Z_OK;
}

bool FeedFile(const std::filesystem::path &path, bucket_sync::ArchiveExtractor &ex,
              std::string &error)
{
    std::ifstream input(path, std::ios::binary);
    if (!input)
    {
        error = "cannot open " + path.string();
        return false;
    }
    char buffer[8192];
    while (input)
    {
        input.read(buffer, sizeof(buffer));
        const std::streamsize got = input.gcount();
        if (got <= 0)
            break;
        if (!ex.Feed(std::as_bytes(std::span(buffer)).first(
                static_cast<std::size_t>(got))))
            break;
    }
    auto result = ex.Finish();
    if (!result)
    {
        error = result.error().message;
        return false;
    }
    return true;
}

bool FeedBytes(std::string_view bytes, bucket_sync::ArchiveExtractor &ex,
               std::string &error)
{
    if (!ex.Feed(std::as_bytes(std::span(bytes))))
    {
        auto result = ex.Finish();
        if (!result)
            error = result.error().message;
        return false;
    }
    auto result = ex.Finish();
    if (!result)
    {
        error = result.error().message;
        return false;
    }
    return true;
}

std::string ReadText(const std::filesystem::path &path)
{
    std::ifstream input(path, std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(input), {});
}

std::string ReadBytes(const std::filesystem::path &path)
{
    std::ifstream input(path, std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(input), {});
}

std::string ZstdCompress(std::string_view text)
{
    std::string out(ZSTD_compressBound(text.size()), '\0');
    const std::size_t size =
        ZSTD_compress(out.data(), out.size(), text.data(), text.size(), 3);
    if (ZSTD_isError(size))
        return {};
    out.resize(size);
    return out;
}

} // namespace

int main()
{
    // Reproduce the srcds environment: libarchive must handle UTF-8 pax names
    // even when the process locale is plain C.
    std::setlocale(LC_ALL, "C");

    const std::string version = bucket_sync::ArchiveStackVersion();
    std::cout << version << '\n';
    if (version.find("libarchive") == std::string::npos ||
        version.find("zstd") == std::string::npos ||
        version.find("zlib") == std::string::npos)
    {
        std::cerr << "archive stack versions missing from: " << version << '\n';
        return 1;
    }

    const std::filesystem::path root =
        std::filesystem::temp_directory_path() /
        ("bucket_archive_test_" + std::to_string(std::rand()));
    std::filesystem::create_directories(root);
    bool ok = true;
    std::string error;
    const std::string content = "hello from tar.zst / tar.gz";

    // tar.zst streamed in 8 KiB chunks.
    if (!WriteArchive(root / "sample.tar.zst", true, "dir/hello.txt", content))
        return 1;
    {
        const auto stage = root / "stage-tarzst";
        bucket_sync::ArchiveExtractor ex(stage);
        ok = FeedFile(root / "sample.tar.zst", ex, error) &&
             ReadText(stage / "dir/hello.txt") == content &&
             ex.Entries() == 1;
        if (!ok)
            std::cerr << "tar.zst extraction failed: " << error << '\n';
    }

    // A pax archive with UTF-8 paths must extract under LC_ALL=C.
    if (ok)
    {
        const std::filesystem::path fixture =
            std::filesystem::path(BUCKET_TEST_DATA_DIR) / "utf8_pax.tar.gz";
        const auto stage = root / "stage-utf8";
        bucket_sync::ArchiveExtractor ex(stage);
        ok = FeedFile(fixture, ex, error) &&
             ReadText(stage / "中文目录/地图.vpk") == "x";
        if (!ok)
            std::cerr << "UTF-8 pax extraction failed: " << error << '\n';
    }

    // tar.gz extraction.
    if (ok)    {
        if (!WriteArchive(root / "sample.tar.gz", false, "hello.txt", content))
            return 1;
        const auto stage = root / "stage-targz";
        bucket_sync::ArchiveExtractor ex(stage);
        ok = FeedFile(root / "sample.tar.gz", ex, error) &&
             ReadText(stage / "hello.txt") == content;
        if (!ok)
            std::cerr << "tar.gz extraction failed: " << error << '\n';
    }

    // Bare .zst is a single stream; the caller names the output.
    if (ok)
    {
        const std::string compressed = ZstdCompress("bare zst payload");
        const auto stage = root / "stage-zst";
        bucket_sync::ArchiveExtractor ex(stage, "bare.txt");
        ok = FeedBytes(compressed, ex, error) &&
             ReadText(stage / "bare.txt") == "bare zst payload";
        if (!ok)
            std::cerr << "bare .zst extraction failed: " << error << '\n';
    }

    // Bare .gz is also one raw stream; the .gz suffix is dropped by the
    // downloader's naming helper.
    if (ok)
    {
        WriteGzip(root / "bare.txt.gz", "bare gzip payload");
        const auto stage = root / "stage-gz";
        bucket_sync::ArchiveExtractor ex(stage, "bare.txt");
        ok = FeedFile(root / "bare.txt.gz", ex, error) &&
             ReadText(stage / "bare.txt") == "bare gzip payload";
        if (!ok)
            std::cerr << "bare .gz extraction failed: " << error << '\n';
    }

    // Path traversal must fail without writing outside the staging root.
    if (ok)
    {
        WriteArchive(root / "escape.tar.zst", true, "../escape.txt", "nope");
        const auto stage = root / "stage-escape";
        bucket_sync::ArchiveExtractor ex(stage);
        const bool accepted = FeedFile(root / "escape.tar.zst", ex, error);
        ok = !accepted && !std::filesystem::exists(root / "escape.txt");
        if (!ok)
            std::cerr << "path traversal was not rejected: " << error << '\n';
    }

    // Absolute entry names are rejected too.
    if (ok)
    {
        WriteArchive(root / "absolute.tar.zst", true, "/abs.txt", "nope");
        const auto stage = root / "stage-absolute";
        bucket_sync::ArchiveExtractor ex(stage);
        const bool accepted = FeedFile(root / "absolute.tar.zst", ex, error);
        ok = !accepted && !std::filesystem::exists("/abs.txt") &&
             !std::filesystem::exists(stage / "abs.txt");
        if (!ok)
            std::cerr << "absolute path was not rejected: " << error << '\n';
    }

    // Symlink entries are rejected.
    if (ok)
    {
        WriteArchive(root / "link.tar.zst", true, "link", "hello.txt", true);
        const auto stage = root / "stage-link";
        bucket_sync::ArchiveExtractor ex(stage);
        const bool accepted = FeedFile(root / "link.tar.zst", ex, error);
        ok = !accepted && !std::filesystem::exists(stage / "link");
        if (!ok)
            std::cerr << "symlink was not rejected: " << error << '\n';
    }

    // The downloader wires the extractor for stream and after modes.
    if (ok)
    {
        MemoryBackend backend;
        backend.objects["packs/stream.tar.zst"] =
            ReadBytes(root / "sample.tar.zst");
        backend.objects["packs/after.tar.gz"] =
            ReadBytes(root / "sample.tar.gz");

        bucket_sync::SyncConfig config;
        config.options.root = root / "downloader";
        config.options.download.chunk_size = 8;
        config.options.download.threads = 1;
        config.options.download.buffer_chunks = 1;
        config.options.download.verify_sha256 = false;
        config.options.state_path = config.options.root / "state.json";

        bucket_sync::SyncEntry stream_entry;
        stream_entry.source = bucket_sync::ObjectKey{"packs/stream.tar.zst"};
        stream_entry.destination.path = "addons/streamed";
        stream_entry.destination.kind = bucket_sync::DestinationKind::Directory;
        stream_entry.extract = bucket_sync::ExtractMode::Stream;
        config.files = {stream_entry};

        bucket_sync::ProgressTracker stream_progress;
        bucket_sync::CancellationToken stream_token;
        bucket_sync::ChunkedDownloader stream_downloader(
            backend, config, stream_progress, stream_token, {}, false, nullptr,
            TestOwnership(config));
        const auto stream_result = stream_downloader.Run();
        ok = static_cast<bool>(stream_result) &&
             ReadText(config.options.root / "addons/streamed/dir/hello.txt") ==
                 content;
        if (!ok)
            std::cerr << "stream download failed: "
                      << (stream_result ? "content mismatch"
                                        : stream_result.error().Format())
                      << '\n';

        if (ok)
        {
            // OpenDAL reader path: one stream, no range requests.
            backend.stream_enabled = true;
            backend.range_calls = 0;
            bucket_sync::SyncEntry direct_entry;
            direct_entry.source =
                bucket_sync::ObjectKey{"packs/stream.tar.zst"};
            direct_entry.destination.path = "addons/direct";
            direct_entry.destination.kind =
                bucket_sync::DestinationKind::Directory;
            direct_entry.extract = bucket_sync::ExtractMode::Stream;
            config.files = {direct_entry};
            config.options.download.transport =
                bucket_sync::TransportPolicy::Direct;
            bucket_sync::ProgressTracker direct_progress;
            bucket_sync::CancellationToken direct_token;
            bucket_sync::ChunkedDownloader direct_downloader(
                backend, config, direct_progress, direct_token, {}, false,
                nullptr, TestOwnership(config));
            const auto direct_result = direct_downloader.Run();
            ok = static_cast<bool>(direct_result) &&
                 backend.range_calls == 0 &&
                 ReadText(config.options.root /
                          "addons/direct/dir/hello.txt") == content;
            config.options.download.transport =
                bucket_sync::TransportPolicy::Ranged;
            backend.stream_enabled = false;
            if (!ok)
                std::cerr << "OpenDAL direct stream failed: "
                          << (direct_result ? "range/content mismatch"
                                            : direct_result.error().Format())
                          << '\n';
        }

        if (ok)
        {
            // A short direct stream must never publish a partial tree.
            backend.stream_enabled = true;
            backend.short_stream = true;
            backend.range_calls = 0;
            bucket_sync::SyncEntry short_entry;
            short_entry.source =
                bucket_sync::ObjectKey{"packs/stream.tar.zst"};
            short_entry.destination.path = "addons/shortdirect";
            short_entry.destination.kind =
                bucket_sync::DestinationKind::Directory;
            short_entry.extract = bucket_sync::ExtractMode::Stream;
            config.files = {short_entry};
            config.options.download.transport =
                bucket_sync::TransportPolicy::Direct;
            config.options.download.retries = 0;
            bucket_sync::ProgressTracker short_progress;
            bucket_sync::CancellationToken short_token;
            bucket_sync::ChunkedDownloader short_downloader(
                backend, config, short_progress, short_token, {}, false, nullptr,
                TestOwnership(config));
            const auto short_result = short_downloader.Run();
            ok = !short_result && backend.range_calls == 0 &&
                 !std::filesystem::exists(config.options.root /
                                          "addons/shortdirect");
            config.options.download.retries = 6;
            config.options.download.transport =
                bucket_sync::TransportPolicy::Ranged;
            backend.short_stream = false;
            backend.stream_enabled = false;
            if (!ok)
                std::cerr << "short direct stream was published: "
                          << (short_result ? "unexpected success"
                                           : short_result.error().Format())
                          << '\n';
        }

        if (ok)
        {
            // Opt-in layout: archive publishes under dest/<archive-stem>/.
            WriteArchive(root / "nested.tar.zst", true, "hello.txt",
                         "nested payload");
            backend.objects["packs/nested.tar.zst"] =
                ReadBytes(root / "nested.tar.zst");
            bucket_sync::SyncEntry nested_entry;
            nested_entry.source =
                bucket_sync::ObjectKey{"packs/nested.tar.zst"};
            nested_entry.destination.path = "addons/nest";
            nested_entry.destination.kind =
                bucket_sync::DestinationKind::Directory;
            nested_entry.extract = bucket_sync::ExtractMode::Stream;
            config.files = {nested_entry};
            config.options.archive.into_subdir = true;
            bucket_sync::ProgressTracker nested_progress;
            bucket_sync::CancellationToken nested_token;
            bucket_sync::ChunkedDownloader nested_downloader(
                backend, config, nested_progress, nested_token, {}, false,
                nullptr, TestOwnership(config));
            const auto nested_result = nested_downloader.Run();
            ok = static_cast<bool>(nested_result) &&
                 ReadText(config.options.root /
                          "addons/nest/nested/hello.txt") == "nested payload";
            config.options.archive.into_subdir = false;
            if (!ok)
                std::cerr << "archive subdir extraction failed: "
                          << (nested_result ? "content mismatch"
                                            : nested_result.error().Format())
                          << '\n';
        }

        if (ok)
        {
            // Prune must remove only files that came from the archive, even
            // when the archive was published into a shared destination.
            WriteArchive(root / "shared.tar.zst", true, "victim.txt",
                         "victim");
            backend.objects["packs/shared.tar.zst"] =
                ReadBytes(root / "shared.tar.zst");
            std::filesystem::create_directories(config.options.root /
                                                "addons/shared");
            std::ofstream(config.options.root / "addons/shared/keep.txt")
                << "keep";
            bucket_sync::SyncEntry shared_entry;
            shared_entry.source =
                bucket_sync::ObjectKey{"packs/shared.tar.zst"};
            shared_entry.destination.path = "addons/shared";
            shared_entry.destination.kind =
                bucket_sync::DestinationKind::Directory;
            shared_entry.extract = bucket_sync::ExtractMode::Stream;
            config.files = {shared_entry};
            bucket_sync::ProgressTracker shared_progress;
            bucket_sync::CancellationToken shared_token;
            bucket_sync::ChunkedDownloader shared_downloader(
                backend, config, shared_progress, shared_token, {}, false,
                nullptr, TestOwnership(config));
            const auto shared_result = shared_downloader.Run();
            const auto shared_prune_report =
                bucket_sync::PruneDownloadedFilesReport(config);
            ok = static_cast<bool>(shared_result) &&
                 !std::filesystem::exists(config.options.root /
                                          "addons/shared/victim.txt") &&
                 ReadText(config.options.root / "addons/shared/keep.txt") ==
                     "keep";
            if (!ok)
                std::cerr << "archive prune removed unrelated shared files: "
                          << shared_prune_report.Summary() << '\n';
        }

        if (ok)
        {
            // Two archives may share one destination; the group is published
            // once and state keeps ownership per key.
            WriteArchive(root / "group-a.tar.zst", true, "a.txt", "A");
            WriteArchive(root / "group-b.tar.zst", true, "b.txt", "B");
            backend.objects["packs/group-a.tar.zst"] =
                ReadBytes(root / "group-a.tar.zst");
            backend.objects["packs/group-b.tar.zst"] =
                ReadBytes(root / "group-b.tar.zst");
            bucket_sync::SyncEntry group_a;
            group_a.source = bucket_sync::ObjectKey{"packs/group-a.tar.zst"};
            group_a.destination.path = "addons/shared";
            group_a.destination.kind = bucket_sync::DestinationKind::Directory;
            group_a.extract = bucket_sync::ExtractMode::Stream;
            bucket_sync::SyncEntry group_b = group_a;
            group_b.source = bucket_sync::ObjectKey{"packs/group-b.tar.zst"};
            config.files = {group_a, group_b};
            config.options.download.transport =
                bucket_sync::TransportPolicy::Ranged;
            bucket_sync::ProgressTracker group_progress;
            bucket_sync::CancellationToken group_token;
            bucket_sync::ChunkedDownloader group_downloader(
                backend, config, group_progress, group_token, {}, false, nullptr,
                TestOwnership(config));
            const auto group_result = group_downloader.Run();
            bucket_sync::StateStore state(config.options.state_path);
            std::string state_error;
            const auto *records =
                state.Load(state_error)
                    ? state.FindArchives("addons/shared")
                    : nullptr;
            const bool both = records != nullptr && records->size() == 2 &&
                              state.FindArchive("addons/shared",
                                                "packs/group-a.tar.zst") &&
                              state.FindArchive("addons/shared",
                                                "packs/group-b.tar.zst");
            const auto group_snapshot = group_progress.Snapshot();
            ok = static_cast<bool>(group_result) && both &&
                 group_snapshot.files_done == 2 &&
                 group_snapshot.Percent() == 100.0 &&
                 ReadText(config.options.root / "addons/shared/a.txt") == "A" &&
                 ReadText(config.options.root / "addons/shared/b.txt") == "B" &&
                 ReadText(config.options.root / "addons/shared/keep.txt") ==
                     "keep";
            if (!ok)
                std::cerr << "group shared target failed: "
                          << (group_result ? state_error
                                           : group_result.error().Format())
                          << '\n';
        }

        if (ok)
        {
            // Re-running the same group is a no-op: both keys are current.
            backend.range_calls = 0;
            bucket_sync::ProgressTracker idem_progress;
            bucket_sync::CancellationToken idem_token;
            bucket_sync::ChunkedDownloader idem_downloader(
                backend, config, idem_progress, idem_token, {}, false, nullptr,
                TestOwnership(config));
            const auto idem_result = idem_downloader.Run();
            ok = static_cast<bool>(idem_result) && backend.range_calls == 0;
            if (!ok)
                std::cerr << "group idempotent rerun failed: "
                          << (idem_result ? "downloaded again"
                                          : idem_result.error().Format())
                          << '\n';
        }

        if (ok)
        {
            const auto prune_report =
                bucket_sync::PruneDownloadedFilesReport(config);
            ok = !std::filesystem::exists(config.options.root /
                                          "addons/shared/a.txt") &&
                 !std::filesystem::exists(config.options.root /
                                          "addons/shared/b.txt") &&
                 ReadText(config.options.root / "addons/shared/keep.txt") ==
                     "keep";
            if (!ok)
                std::cerr << "group prune failed: " << prune_report.Summary()
                          << '\n';
        }

        if (ok)
        {
            // Two archives owning the same relative file are rejected before
            // the group becomes visible.
            WriteArchive(root / "conf-a.tar.zst", true, "same.txt", "A");
            WriteArchive(root / "conf-b.tar.zst", true, "same.txt", "B");
            backend.objects["packs/conf-a.tar.zst"] =
                ReadBytes(root / "conf-a.tar.zst");
            backend.objects["packs/conf-b.tar.zst"] =
                ReadBytes(root / "conf-b.tar.zst");
            bucket_sync::SyncEntry conf_a;
            conf_a.source = bucket_sync::ObjectKey{"packs/conf-a.tar.zst"};
            conf_a.destination.path = "addons/conflict";
            conf_a.destination.kind = bucket_sync::DestinationKind::Directory;
            conf_a.extract = bucket_sync::ExtractMode::Stream;
            bucket_sync::SyncEntry conf_b = conf_a;
            conf_b.source = bucket_sync::ObjectKey{"packs/conf-b.tar.zst"};
            config.files = {conf_a, conf_b};
            std::filesystem::create_directories(config.options.root /
                                                "addons/conflict");
            std::ofstream(config.options.root / "addons/conflict/keep.txt")
                << "keep";
            bucket_sync::ProgressTracker conf_progress;
            bucket_sync::CancellationToken conf_token;
            bucket_sync::ChunkedDownloader conf_downloader(
                backend, config, conf_progress, conf_token, {}, false, nullptr,
                TestOwnership(config));
            const auto conf_result = conf_downloader.Run();
            ok = !conf_result &&
                 conf_result.error().message.find(
                     "overlapping archive file ownership") !=
                     std::string::npos &&
                 ReadText(config.options.root /
                          "addons/conflict/keep.txt") == "keep" &&
                 !std::filesystem::exists(config.options.root /
                                          "addons/conflict/same.txt");
            if (!ok)
                std::cerr << "group ownership conflict not rejected: "
                          << (conf_result ? "unexpected success"
                                          : conf_result.error().Format())
                          << '\n';
        }

        if (ok)
        {
            // A .vpk inside the archive must pass the same structural check as
            // a direct VPK download before the tree is published.
            WriteArchive(root / "bad-vpk.tar.zst", true, "bad.vpk",
                         "this is not a VPK");
            backend.objects["packs/bad-vpk.tar.zst"] =
                ReadBytes(root / "bad-vpk.tar.zst");
            bucket_sync::SyncEntry bad_entry;
            bad_entry.source = bucket_sync::ObjectKey{"packs/bad-vpk.tar.zst"};
            bad_entry.destination.path = "addons/badvpk";
            bad_entry.destination.kind =
                bucket_sync::DestinationKind::Directory;
            bad_entry.extract = bucket_sync::ExtractMode::Stream;
            config.files = {bad_entry};
            bucket_sync::ProgressTracker bad_progress;
            bucket_sync::CancellationToken bad_token;
            bucket_sync::ChunkedDownloader bad_downloader(
                backend, config, bad_progress, bad_token, {}, false, nullptr,
                TestOwnership(config));
            const auto bad_result = bad_downloader.Run();
            ok = !bad_result &&
                 !std::filesystem::exists(config.options.root /
                                          "addons/badvpk");
            if (!ok)
                std::cerr << "invalid archived VPK was published\n";
        }

        if (ok)
        {
            bucket_sync::SyncEntry after_entry;
            after_entry.source = bucket_sync::ObjectKey{"packs/after.tar.gz"};
            after_entry.destination.path = "addons/aftered";
            after_entry.destination.kind =
                bucket_sync::DestinationKind::Directory;
            after_entry.extract = bucket_sync::ExtractMode::After;
            config.files = {after_entry};

            bucket_sync::ProgressTracker after_progress;
            bucket_sync::CancellationToken after_token;
            bucket_sync::ChunkedDownloader after_downloader(
                backend, config, after_progress, after_token, {}, false, nullptr,
                TestOwnership(config));
            const auto after_result = after_downloader.Run();
            ok = static_cast<bool>(after_result) &&
                 ReadText(config.options.root / "addons/aftered/hello.txt") ==
                     content;
            if (!ok)
                std::cerr << "after download failed: "
                          << (after_result ? "content mismatch"
                                           : after_result.error().Format())
                          << '\n';
        }

        // A verified archive directory is idempotent: source identity and the
        // recorded file hashes must match, otherwise it is re-extracted.
        if (ok)
        {
            backend.range_calls = 0;
            bucket_sync::ProgressTracker skip_progress;
            bucket_sync::CancellationToken skip_token;
            bucket_sync::ChunkedDownloader skip_downloader(
                backend, config, skip_progress, skip_token, {}, false, nullptr,
                TestOwnership(config));
            const auto skip_result = skip_downloader.Run();
            ok = static_cast<bool>(skip_result) && backend.range_calls == 0 &&
                 ReadText(config.options.root /
                          "addons/aftered/hello.txt") == content;
            if (!ok)
                std::cerr << "archive idempotent skip failed: "
                          << (skip_result ? "content/range mismatch"
                                          : skip_result.error().Format())
                          << '\n';
        }

        if (ok)
        {
            std::ofstream tampered(config.options.root /
                                   "addons/aftered/hello.txt");
            tampered << "tampered";
            tampered.close();
            backend.range_calls = 0;
            bucket_sync::ProgressTracker repair_progress;
            bucket_sync::CancellationToken repair_token;
            bucket_sync::ChunkedDownloader repair_downloader(
                backend, config, repair_progress, repair_token, {}, false,
                nullptr, TestOwnership(config));
            const auto repair_result = repair_downloader.Run();
            ok = static_cast<bool>(repair_result) &&
                 backend.range_calls > 0 &&
                 ReadText(config.options.root /
                          "addons/aftered/hello.txt") == content;
            if (!ok)
                std::cerr << "archive hash repair failed: "
                          << (repair_result ? "content/range mismatch"
                                            : repair_result.error().Format())
                          << '\n';
        }

        // Bare .zst, bare .gz and explicit-stream .tar.gz through the real
        // downloader (the extractor-only cases above use the same API).
        if (ok)
        {
            backend.objects["packs/payload.zst"] =
                ZstdCompress("bare zst payload");
            backend.objects["packs/bare.txt.gz"] =
                ReadBytes(root / "bare.txt.gz");
            backend.objects["packs/stream.tar.gz"] =
                ReadBytes(root / "sample.tar.gz");

            bucket_sync::SyncConfig formats;
            formats.options.root = root / "formats";
            formats.options.download.chunk_size = 8;
            formats.options.download.threads = 1;
            formats.options.download.buffer_chunks = 1;
            formats.options.download.verify_sha256 = false;

            auto run_one = [&](bucket_sync::SyncEntry entry) {
                formats.files = {std::move(entry)};
                bucket_sync::ProgressTracker progress;
                bucket_sync::CancellationToken token;
                bucket_sync::ChunkedDownloader downloader(
                    backend, formats, progress, token, {}, false, nullptr,
                    TestOwnership(formats));
                return downloader.Run();
            };

            bucket_sync::SyncEntry zst_entry;
            zst_entry.source = bucket_sync::ObjectKey{"packs/payload.zst"};
            zst_entry.destination.path = "addons/bare";
            zst_entry.destination.kind =
                bucket_sync::DestinationKind::Directory;
            zst_entry.extract = bucket_sync::ExtractMode::Stream;
            const auto zst_result = run_one(zst_entry);
            ok = static_cast<bool>(zst_result) &&
                 ReadText(formats.options.root / "addons/bare/payload") ==
                     "bare zst payload";
            if (!ok)
                std::cerr << "bare .zst download failed: "
                          << (zst_result ? "content mismatch"
                                         : zst_result.error().Format())
                          << '\n';

            if (ok)
            {
                bucket_sync::SyncEntry gz_entry;
                gz_entry.source =
                    bucket_sync::ObjectKey{"packs/bare.txt.gz"};
                gz_entry.destination.path = "addons/baregz";
                gz_entry.destination.kind =
                    bucket_sync::DestinationKind::Directory;
                gz_entry.extract = bucket_sync::ExtractMode::After;
                const auto gz_result = run_one(gz_entry);
                ok = static_cast<bool>(gz_result) &&
                     ReadText(formats.options.root / "addons/baregz/bare.txt") ==
                         "bare gzip payload";
                if (!ok)
                    std::cerr << "bare .gz download failed: "
                              << (gz_result ? "content mismatch"
                                            : gz_result.error().Format())
                              << '\n';
            }

            if (ok)
            {
                bucket_sync::SyncEntry gz_stream_entry;
                gz_stream_entry.source =
                    bucket_sync::ObjectKey{"packs/stream.tar.gz"};
                gz_stream_entry.destination.path = "addons/streamgz";
                gz_stream_entry.destination.kind =
                    bucket_sync::DestinationKind::Directory;
                gz_stream_entry.extract = bucket_sync::ExtractMode::Stream;
                const auto gz_stream_result = run_one(gz_stream_entry);
                ok = static_cast<bool>(gz_stream_result) &&
                     ReadText(formats.options.root /
                              "addons/streamgz/hello.txt") == content;
                if (!ok)
                    std::cerr << "streaming .tar.gz download failed: "
                              << (gz_stream_result
                                      ? "content mismatch"
                                      : gz_stream_result.error().Format())
                              << '\n';
            }
        }

        // After mode keeps a verified partial archive and resumes from the
        // last complete byte instead of restarting at zero.
        if (ok)
        {
            std::string payload(256 * 1024, '\0');
            std::uint32_t state = 2463534242u;
            for (char &byte : payload)
            {
                state ^= state << 13;
                state ^= state >> 17;
                state ^= state << 5;
                byte = static_cast<char>(state >> 24);
            }
            WriteArchive(root / "resume.tar.gz", false, "resume.txt", payload);
            const std::string archive_bytes = ReadBytes(root / "resume.tar.gz");
            backend.objects["packs/resume.tar.gz"] = archive_bytes;

            bucket_sync::SyncConfig resume_config;
            resume_config.options.root = root / "resume";
            resume_config.options.download.chunk_size = 1024;
            resume_config.options.download.threads = 1;
            resume_config.options.download.buffer_chunks = 1;
            resume_config.options.download.verify_sha256 = false;

            bucket_sync::SyncEntry resume_entry;
            resume_entry.source =
                bucket_sync::ObjectKey{"packs/resume.tar.gz"};
            resume_entry.destination.path = "addons/resumed";
            resume_entry.destination.kind =
                bucket_sync::DestinationKind::Directory;
            resume_entry.extract = bucket_sync::ExtractMode::After;
            resume_config.files = {resume_entry};

            const std::filesystem::path staging =
                resume_config.options.root / "addons/resumed.extract.tmp";
            const std::filesystem::path archive_temp =
                std::filesystem::path(staging.string() + ".part");
            const std::filesystem::path archive_meta =
                std::filesystem::path(archive_temp.string() + ".meta");

            FlakyBackend flaky(backend, 2);
            bucket_sync::ProgressTracker first_progress;
            bucket_sync::CancellationToken first_token;
            bucket_sync::ChunkedDownloader first_downloader(
                flaky, resume_config, first_progress, first_token, {}, false,
                nullptr, TestOwnership(resume_config));
            const auto first_result = first_downloader.Run();

            std::error_code size_ec;
            const std::uint64_t partial =
                std::filesystem::exists(archive_temp, size_ec)
                    ? static_cast<std::uint64_t>(
                          std::filesystem::file_size(archive_temp, size_ec))
                    : 0;
            ok = !first_result && partial > 0 &&
                 partial < archive_bytes.size() &&
                 std::filesystem::exists(archive_meta, size_ec);
            if (!ok)
            {
                std::cerr << "after-mode partial was not kept: "
                          << (first_result ? "unexpected success"
                                           : first_result.error().Format())
                          << " partial=" << partial << '\n';
            }

            if (ok)
            {
                RecordingBackend recorder(backend);
                bucket_sync::ProgressTracker second_progress;
                bucket_sync::CancellationToken second_token;
                bucket_sync::ChunkedDownloader second_downloader(
                    recorder, resume_config, second_progress, second_token, {},
                    false, nullptr, TestOwnership(resume_config));
                const auto second_result = second_downloader.Run();
                ok = static_cast<bool>(second_result) &&
                     !recorder.Offsets().empty() &&
                     recorder.Offsets().front() == partial &&
                     ReadText(resume_config.options.root /
                              "addons/resumed/resume.txt") == payload &&
                     !std::filesystem::exists(archive_temp, size_ec) &&
                     !std::filesystem::exists(archive_meta, size_ec);
                if (!ok)
                {
                    std::cerr << "after-mode resume failed: "
                              << (second_result
                                      ? "content/offset mismatch"
                                      : second_result.error().Format())
                              << " first_offset="
                              << (recorder.Offsets().empty()
                                      ? 0ull
                                      : recorder.Offsets().front())
                              << " partial=" << partial << '\n';
                }
            }
        }

        if (ok)
        {
            config.files = {stream_entry};
            const auto staging =
                config.options.root / "addons/streamed.extract.tmp";
            std::filesystem::create_directories(staging / "leftover");
            std::ofstream(staging / "leftover" / "junk.txt") << "junk";
            const auto clean_report =
                bucket_sync::CleanupPartialFilesReport(config);
            ok = !std::filesystem::exists(staging);
            if (!ok)
                std::cerr << "clean did not remove extraction staging: "
                          << clean_report.Summary() << '\n';

            const auto prune_report =
                bucket_sync::PruneDownloadedFilesReport(config);
            ok = ok && !std::filesystem::exists(
                           config.options.root / "addons/streamed/dir") &&
                 std::filesystem::exists(config.options.root / "addons/streamed");
            if (!ok)
                std::cerr << "prune did not clean extracted contents while "
                             "preserving the shared root: "
                          << prune_report.Summary() << '\n';
        }
    }

    std::error_code ec;
    std::filesystem::remove_all(root, ec);
    if (!ok)
    {
        std::cerr << "archive extractor tests failed\n";
        return 1;
    }
    std::cout << "tar.zst / tar.gz / bare .zst+.gz / after-resume ok; "
                 "escapes rejected\n";
    return 0;
}
