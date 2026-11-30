#pragma once

#include <cstdint>
#include <filesystem>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace bucket_sync
{

struct ConfigError
{
    std::string message;
    int line = 0;
    int column = 0;

    [[nodiscard]] std::string Format() const;
};

struct StorageConfig
{
    std::string type = "s3";
    std::string endpoint;
    std::string region;
    std::string bucket;
    bool path_style = false;
    std::optional<std::string> access_key;
    std::optional<std::string> secret_key;
    std::uint64_t timeout_seconds = 120;    // whole operation
    std::uint64_t io_timeout_seconds = 60;  // per IO/request
};

struct SyncOptions
{
    // Filled by the SourceMod host from Path_Game's parent (srcds directory).
    // Never read from the TOML config.
    std::filesystem::path root;
    std::filesystem::path state_path; // runtime-only idempotency manifest
    std::filesystem::path map = "sync_map.toml";
    std::string key_encoding = "raw";     // OpenDAL handles object-key escaping
    std::string filename_encoding = "url"; // decode %XX in dest filenames
    unsigned threads = 2;
    std::uint64_t chunk_size = 8u * 1024u * 1024u;
    unsigned buffer_chunks = 8; // fixed pool; total = chunk_size * buffer_chunks
    unsigned idle_seconds = 120;
    bool verify_sha256 = true;
    unsigned retries = 3;
    unsigned retry_backoff_ms = 1000;
    unsigned slow_chunk_ms = 30000;  // slow object stores: log only, never abort
    unsigned stall_seconds = 120;
};

struct SyncEntry
{
    std::string key;            // object key in the configured bucket
    std::filesystem::path dest; // relative to SyncOptions::root
    std::optional<std::string> sha256;
    bool sync = true;           // false = keep the entry but skip it

    // Optional per-map overrides for the global [sync] settings.
    std::optional<std::uint64_t> chunk_size;
    std::optional<unsigned> threads;
    std::optional<unsigned> buffer_chunks;
    std::optional<unsigned> retries;
};

struct SyncConfig
{
    SyncOptions options;
    StorageConfig storage;
    std::vector<SyncEntry> files;
};

// Loads the main config (TOML) and the sync map it points at. Environment
// variables are consulted only when the TOML value is absent; an explicit
// TOML value wins. "${VAR}" inside values is expanded.
// game_root is the fixed V社 game root (srcds directory). The sync map path is
// resolved relative to it, so the default "left4dead2/addons/sync_map.toml"
// lives under addons.
[[nodiscard]] std::optional<SyncConfig> LoadConfig(const std::filesystem::path &path,
                                                   const std::filesystem::path &game_root,
                                                   ConfigError &error);

// Reads the sync map (TOML with [[files]] entries) and validates destinations
// against root (relative, no '..' escape).
[[nodiscard]] std::optional<std::vector<SyncEntry>> LoadSyncMap(
    const std::filesystem::path &path, ConfigError &error,
    std::string_view key_encoding = "raw",
    std::string_view filename_encoding = "url");

// Single-pass ${VAR} expansion. Missing variables are an error.
[[nodiscard]] std::optional<std::string> ExpandEnvironment(std::string_view input,
                                                           ConfigError &error);

// Writes self-documenting templates; never overwrites an existing file.
[[nodiscard]] bool WriteDefaultConfig(const std::filesystem::path &path, ConfigError &error);
[[nodiscard]] bool WriteDefaultSyncMap(const std::filesystem::path &path, ConfigError &error);

// Config path from BUCKET_SYNC_CONFIG, else the given fallback.
[[nodiscard]] std::filesystem::path DefaultConfigPath(std::string_view fallback);

} // namespace bucket_sync
