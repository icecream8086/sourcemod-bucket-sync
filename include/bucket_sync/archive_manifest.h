#pragma once

#include "bucket_sync/state_store.h"

#include <filesystem>
#include <string>
#include <utility>
#include <vector>

namespace bucket_sync
{

// Per-target archive ownership manifest. It is written to a temp file before
// the target is published, then committed after publish, independently of the
// idempotency StateStore.
class ArchiveManifestStore
{
public:
    using Entries = StateStore::ArchiveEntries;

    explicit ArchiveManifestStore(std::filesystem::path directory = {})
        : directory_(std::move(directory))
    {
    }

    [[nodiscard]] bool HasPath() const noexcept
    {
        return !directory_.empty();
    }

    // Missing manifest is an empty result, not an error.
    [[nodiscard]] bool Load(const std::filesystem::path &target, Entries &entries,
                            std::string &error) const;

    // Writes a complete manifest to a temp file. The caller must commit it only
    // after the target publish succeeds.
    [[nodiscard]] bool WriteTemp(const std::filesystem::path &target,
                                 const Entries &entries,
                                 std::filesystem::path &temp, std::string &error) const;

    [[nodiscard]] bool Commit(const std::filesystem::path &temp,
                              const std::filesystem::path &target,
                              std::string &error) const;

    [[nodiscard]] bool Remove(const std::filesystem::path &target,
                              const ArchiveKey &key, std::string &error);

    struct Record
    {
        std::filesystem::path target;
        Entries entries;
    };

    [[nodiscard]] bool Scan(std::vector<Record> &records, std::string &error) const;

private:
    [[nodiscard]] std::filesystem::path path_for(
        const std::filesystem::path &target) const;

    std::filesystem::path directory_;
};

// Runtime manifest directory derived from the idempotency state path.
[[nodiscard]] std::filesystem::path
ArchiveManifestDirectory(const std::filesystem::path &state_path);

// Reserved marker published atomically inside the target tree. Manifest
// objects never own this name; prune requires marker == manifest generation.
inline constexpr std::string_view kArchiveGenerationFileName =
    ".bucket-sync.generation";

// Build the ownership record shared by single and group archive producers.
[[nodiscard]] StateStore::ArchiveEntry MakeArchiveManifestEntry(
    std::string key, std::uint64_t size, std::string identity,
    std::map<std::string, StateStore::ArchiveFile> files);

// Compute and bind one generation to every entry of a target manifest.
[[nodiscard]] TargetGeneration
AssignArchiveGeneration(StateStore::ArchiveEntries &entries);

[[nodiscard]] TargetGeneration
ArchiveGenerationFor(const StateStore::ArchiveEntries &entries);

[[nodiscard]] bool
WriteArchiveGenerationMarker(const std::filesystem::path &target,
                             std::string_view generation, std::string &error);

[[nodiscard]] bool
ReadArchiveGenerationMarker(const std::filesystem::path &target,
                            TargetGeneration &generation, std::string &error);

} // namespace bucket_sync
