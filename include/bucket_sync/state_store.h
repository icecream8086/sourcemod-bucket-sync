#pragma once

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

    explicit StateStore(std::filesystem::path path = {}) : path_(std::move(path)) {}

    void SetPath(std::filesystem::path path) { path_ = std::move(path); }
    [[nodiscard]] bool HasPath() const noexcept { return !path_.empty(); }

    // Missing file is not an error (first run). Malformed JSON is an error and
    // leaves the in-memory store empty; callers then re-download.
    [[nodiscard]] bool Load(std::string &error);
    [[nodiscard]] bool Save(std::string &error) const;

    [[nodiscard]] bool Match(const std::string &dest, const std::string &key,
                             std::uint64_t size, const std::string &sha256) const;
    void Update(const std::string &dest, const std::string &key, std::uint64_t size,
                const std::string &sha256);
    void Erase(const std::string &dest);

private:
    std::filesystem::path path_;
    std::map<std::string, Entry> files_;
};

} // namespace bucket_sync
