#pragma once

#include "bucket_sync/result.h"
#include "bucket_sync/strong_keys.h"

#include <cstdint>
#include <filesystem>
#include <map>
#include <string>
#include <utility>

namespace bucket_sync
{

// Idempotency manifest: target path -> last successfully downloaded identity.
// It is only a cache; a missing/corrupt file must never be treated as proof
// that a target is valid (the caller re-hashes the target before skipping).
class StateStore
{
public:
    struct Entry
    {
        std::string key;
        std::uint64_t size = 0;
        std::string sha256;
    };

    // One extracted object, relative to the archive destination directory.
    struct ArchiveFile
    {
        std::uint64_t size = 0;
        std::string sha256;
        bool directory = false;
    };

    // A successfully published archive tree. `identity` is the backend
    // etag/mtime string; an empty identity disables idempotent skipping.
    struct ArchiveEntry
    {
        std::string key; // page URL#part URL or object key
        std::uint64_t size = 0;
        std::string identity;
        // True when `files` came from the archive staging tree, so prune may
        // remove exactly those files from a shared destination. Older records
        // default false and are never treated as ownership proof.
        bool managed_files = false;
        // Published target identity; documented below.
        TargetGeneration target_generation;
        std::map<std::string, ArchiveFile> files;
    };

    // One shared target can contain several archives; ownership is per key.
    using ArchiveEntries = std::map<std::string, ArchiveEntry>;

    explicit StateStore(std::filesystem::path path = {}) : path_(std::move(path)) {}

    void SetPath(std::filesystem::path path) { path_ = std::move(path); }
    [[nodiscard]] bool HasPath() const noexcept { return !path_.empty(); }

    // Missing file is not an error (first run). Malformed JSON is an error and
    // leaves the in-memory store empty; callers then re-download.
    [[nodiscard]] Result<void> Load();
    [[nodiscard]] Result<void> Save() const;

    [[nodiscard]] bool Match(const std::string &dest, const std::string &key,
                             std::uint64_t size, const std::string &sha256) const;
    // Like Match, but allows a one-time identity migration when the target
    // content (size + sha256) is unchanged. Used when old state records used a
    // rotating CDN URL and the new record uses a stable Steam/gamemaps id.
    [[nodiscard]] bool MatchOrMigrate(const std::string &dest,
                                      const std::string &key,
                                      std::uint64_t size,
                                      const std::string &sha256,
                                      bool *migrated = nullptr);
    void Update(const std::string &dest, const std::string &key, std::uint64_t size,
                const std::string &sha256);
    void Erase(const std::string &dest);

    [[nodiscard]] const ArchiveEntry *
    FindArchive(const std::string &dest, const std::string &key) const;
    [[nodiscard]] const ArchiveEntries *
    FindArchives(const std::string &dest) const;
    void UpdateArchive(const std::string &dest, const std::string &key,
                       ArchiveEntry entry);
    void EraseArchive(const std::string &dest, const std::string &key);
    void EraseArchives(const std::string &dest);

    // Read-only manifest view for clean/prune: dest path -> recorded identity.
    [[nodiscard]] const std::map<std::string, Entry> &Entries() const
    {
        return files_;
    }

    [[nodiscard]] const std::map<std::string, ArchiveEntries> &Archives() const
    {
        return archives_;
    }

private:
    std::filesystem::path path_;
    std::map<std::string, Entry> files_;
    std::map<std::string, ArchiveEntries> archives_;
};

} // namespace bucket_sync
