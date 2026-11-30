#include "bucket_sync/downloader.h"
#include "bucket_sync/sha256.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <string>
#include <thread>

namespace
{

class FakeBackend final : public bucket_sync::StorageBackend
{
public:
    std::map<std::string, std::string> objects;

    bool Stat(std::string_view key, bucket_sync::ObjectInfo &info,
              std::string &error) override
    {
        auto it = objects.find(std::string(key));
        if (it == objects.end())
        {
            error = "not found";
            return false;
        }
        info.size = it->second.size();
        return true;
    }

    bool ReadRange(std::string_view key, std::uint64_t offset,
                   std::span<std::byte> out, std::string &error) override
    {
        auto it = objects.find(std::string(key));
        if (it == objects.end() || offset + out.size() > it->second.size())
        {
            error = "range not found";
            return false;
        }
        std::memcpy(out.data(), it->second.data() + offset, out.size());
        return true;
    }
};

std::string ReadAll(const std::filesystem::path &path)
{
    std::ifstream in(path, std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(in), {});
}

int Fail(const char *what)
{
    std::cerr << "FAIL: " << what << '\n';
    return 1;
}

} // namespace

int main()
{
    bucket_sync::Sha256::ForceScalar(true);
    if (bucket_sync::Sha256::Hex(bucket_sync::Sha256::Hash(
            std::span<const std::byte>(
                reinterpret_cast<const std::byte *>("abc"), 3))) !=
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
        return Fail("sha256 abc vector");

    if (bucket_sync::Sha256::ShaNiSupported())
    {
        std::array<std::byte, 1000> data{};
        for (std::size_t i = 0; i < data.size(); ++i)
            data[i] = static_cast<std::byte>(i * 7 + 3);
        const auto scalar = bucket_sync::Sha256::Hash(data);
        bucket_sync::Sha256::ForceScalar(false);
        const auto ni = bucket_sync::Sha256::Hash(data);
        if (scalar != ni)
            return Fail("sha256 scalar/NI mismatch");
        bucket_sync::Sha256::ForceScalar(true);
    }

    const auto root = std::filesystem::temp_directory_path() /
                      ("bucket_sync_dl_" + std::to_string(std::rand()));
    std::filesystem::create_directories(root);
    const std::string content = "0123456789abcdefghij"; // 20 bytes, 5 chunks of 4

    bucket_sync::SyncConfig config;
    config.storage.bucket = "b";
    config.options.root = root;
    config.options.chunk_size = 4;
    config.options.threads = 2;
    config.options.buffer_chunks = 4;
    config.options.verify_sha256 = true;

    bucket_sync::SyncEntry entry;
    entry.key = "a.bin";
    entry.dest = "addons/a.bin";
    entry.sha256 = bucket_sync::Sha256::Hex(bucket_sync::Sha256::Hash(
        std::span<const std::byte>(
            reinterpret_cast<const std::byte *>(content.data()), content.size())));
    bucket_sync::SyncEntry disabled;
    disabled.key = "missing.bin";
    disabled.dest = "addons/disabled.bin";
    disabled.sync = false;
    config.files = {entry, disabled};

    FakeBackend backend;
    backend.objects["a.bin"] = content;

    bucket_sync::ProgressTracker progress;
    bucket_sync::CancellationToken token;
    bucket_sync::ChunkedDownloader downloader(backend, config, progress, token);

    std::string error;
    if (!downloader.Run(error))
        return Fail(("download: " + error).c_str());
    if (ReadAll(root / "addons/a.bin") != content)
        return Fail("downloaded content");
    if (std::filesystem::exists(root / "addons/a.bin.part"))
        return Fail("part file left");
    if (progress.Snapshot().state != bucket_sync::SyncState::Completed)
        return Fail("completed state");

    {
        std::ofstream part(root / "addons/a.bin.part", std::ios::binary);
        part << "partial";
        std::ofstream bitmap(root / "addons/a.bin.part.bitmap", std::ios::binary);
        bitmap << "\1";
        std::string cleanup_error;
        const std::size_t removed =
            bucket_sync::CleanupPartialFiles(config, cleanup_error);
        if (removed != 2)
            return Fail("cleanup removed count");
        if (std::filesystem::exists(root / "addons/a.bin.part"))
            return Fail("cleanup left part");
        if (ReadAll(root / "addons/a.bin") != content)
            return Fail("cleanup touched target");
    }

    // Same-name update semantics: new remote content replaces the old file.
    const std::string updated = "ABCDEFGHIJ";
    backend.objects["a.bin"] = updated;
    config.files[0].sha256 = bucket_sync::Sha256::Hex(bucket_sync::Sha256::Hash(
        std::span<const std::byte>(
            reinterpret_cast<const std::byte *>(updated.data()), updated.size())));
    if (!downloader.Run(error))
        return Fail(("update: " + error).c_str());
    if (ReadAll(root / "addons/a.bin") != updated)
        return Fail("updated content");

    // Hash mismatch keeps the old target and leaves the part for diagnosis.
    backend.objects["a.bin"] = "mismatch";
    config.files[0].sha256 = std::string(64, '0');
    if (downloader.Run(error))
        return Fail("hash mismatch accepted");
    if (ReadAll(root / "addons/a.bin") != updated)
        return Fail("old file not preserved");

    // Cancellation: target must remain untouched.
    backend.objects["a.bin"] = content;
    bucket_sync::CancellationToken cancel_token;
    cancel_token.RequestCancel();
    bucket_sync::ChunkedDownloader cancelled(backend, config, progress, cancel_token);
    if (cancelled.Run(error))
        return Fail("cancel accepted");

    {
        // Crash-consistency resume: bitmap + chunk digests must be trusted
        // only after the chunk bytes are re-hashed.
        const auto resume_root = std::filesystem::temp_directory_path() /
                                 ("bucket_sync_resume_" + std::to_string(std::rand()));
        std::filesystem::create_directories(resume_root / "addons");
        const auto part = resume_root / "addons/a.bin.part";
        {
            std::ofstream out(part, std::ios::binary | std::ios::trunc);
            out.write(content.data(), 8);
        }
        {
            std::ofstream out(resume_root / "addons/a.bin.part.bitmap",
                              std::ios::binary | std::ios::trunc);
            // Deliberately lose the second bitmap bit: the digest for chunk 1
            // survived, so recovery must rebuild it instead of re-downloading.
            const std::array<unsigned char, 5> bits{1, 0, 0, 0, 0};
            out.write(reinterpret_cast<const char *>(bits.data()), bits.size());
        }
        {
            std::ofstream out(resume_root / "addons/a.bin.part.sha256",
                              std::ios::binary | std::ios::trunc);
            out.write("BSH1", 4);
            const auto write64 = [&out](std::uint64_t v) {
                for (int i = 0; i < 8; ++i)
                {
                    const auto b = static_cast<unsigned char>(v & 0xff);
                    out.write(reinterpret_cast<const char *>(&b), 1);
                    v >>= 8;
                }
            };
            write64(4);
            write64(5);
            for (int chunk = 0; chunk < 5; ++chunk)
            {
                std::array<std::byte, 32> digest{};
                if (chunk < 2)
                {
                    digest = bucket_sync::Sha256::Hash(std::span<const std::byte>(
                        reinterpret_cast<const std::byte *>(content.data() + chunk * 4),
                        4));
                }
                out.write(reinterpret_cast<const char *>(digest.data()), digest.size());
            }
        }

        bucket_sync::SyncConfig resume_config = config;
        resume_config.options.root = resume_root;
        resume_config.files[0].sha256 = entry.sha256;
        bucket_sync::ProgressTracker resume_progress;
        bucket_sync::CancellationToken resume_token;
        bucket_sync::ChunkedDownloader resume_downloader(
            backend, resume_config, resume_progress, resume_token);
        std::string resume_error;
        if (!resume_downloader.Run(resume_error))
        {
            std::cerr << "resume error: " << resume_error << "\n";
            return Fail("resume download failed");
        }
        if (ReadAll(resume_root / "addons/a.bin") != content)
            return Fail("resume content mismatch");
        if (std::filesystem::exists(part) ||
            std::filesystem::exists(resume_root / "addons/a.bin.part.bitmap") ||
            std::filesystem::exists(resume_root / "addons/a.bin.part.sha256"))
            return Fail("resume sidecars left behind");
        std::error_code remove_ec;
        std::filesystem::remove_all(resume_root, remove_ec);
    }

    {
        std::string prune_error;
        const std::size_t removed =
            bucket_sync::PruneDownloadedFiles(config, prune_error);
        if (removed != 1)
            return Fail("prune removed count");
        if (std::filesystem::exists(root / "addons/a.bin"))
            return Fail("prune left target");
    }

    std::error_code ec;
    std::filesystem::remove_all(root, ec);
    std::cout << "downloader tests passed\n";
    return 0;
}
