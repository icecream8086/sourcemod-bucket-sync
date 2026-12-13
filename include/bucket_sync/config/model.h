#pragma once

#include "bucket_sync/destination.h"
#include "bucket_sync/source.h"

#include <cstdint>
#include <filesystem>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace bucket_sync
{

struct StorageConfig
{
    std::string type = "s3";
    std::string endpoint;
    std::string region;
    std::string bucket;
    bool path_style = false;
    std::optional<std::string> access_key;
    std::optional<std::string> secret_key;
    std::uint64_t timeout_seconds = 30;    // whole operation
    std::uint64_t io_timeout_seconds = 30; // per IO/request
};

// Steam details source. Legacy lacks file_type/children;
// PublishedFileService can return required items via includechildren.
// SteamWorkshopDownloader is a third-party provider with a compatible field
// schema but a different wire format.
enum class SteamDetailsApi
{
    Legacy,
    PublishedFileService,
    SteamWorkshopDownloader,
};

struct SteamConfig
{
    std::string api_base = "https://api.steampowered.com";
    std::optional<std::string> api_key;
    SteamDetailsApi details_api = SteamDetailsApi::Legacy;
    std::string swd_endpoint =
        "https://steamworkshopdownloader.io/api/details/file";
    bool degraded_swd = false;
    // Resolution-only proxies. The primary is api_base; failover_after
    // consecutive retryable failures switch to the next entry. 0 disables.
    std::vector<std::string> api_fallbacks;
    unsigned failover_after = 0;
    std::optional<std::string> username;
    std::optional<std::string> password;
};

struct GamemapsConfig
{
    std::string base_url = "https://www.gamemaps.com";
    std::optional<std::string> username;
    std::optional<std::string> password;
};

struct RemoteConfig
{
    bool anonymous = true;
    SteamConfig steam;
    GamemapsConfig gamemaps;
    std::string user_agent =
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36 bucket-sync/1.0";
};

// How an archive entry is materialised. `Auto` is only valid as the global
// default; entries store the resolved Stream/After/None.
enum class ExtractMode : std::uint8_t
{
    Auto = 0,
    None,
    Stream,
    After,
};

enum class TransportPolicy : std::uint8_t
{
    // Explicitly choose a transport. Auto may choose direct stream for HTTP
    // archive downloads and ranged for normal files; the choice is logged.
    Auto = 0,
    Direct,
    Ranged,
};

struct DownloadOptions
{
    TransportPolicy transport = TransportPolicy::Ranged;
    unsigned threads = 2;
    std::uint64_t chunk_size = 8u * 1024u * 1024u;
    unsigned buffer_chunks = 8; // total in-flight bytes = chunk_size * buffers
    bool verify_sha256 = true;
    unsigned retries = 6;
    unsigned retry_backoff_ms = 500;
    unsigned retry_backoff_max_ms = 30000;
    unsigned retry_budget_seconds = 180;
    unsigned consecutive_failures = 8;
    unsigned slow_chunk_ms = 30000; // slow object stores: log only, never abort
    unsigned stall_seconds = 120;
};

struct ArchiveOptions
{
    ExtractMode default_mode = ExtractMode::Auto;
    // Publish an extracted archive under dest/<archive-stem>/.
    bool into_subdir = false;
    // Bounded producer/consumer queue between range reads and libarchive.
    std::uint64_t queue_bytes = 4u * 1024u * 1024u;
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
    unsigned idle_seconds = 120;
    DownloadOptions download;
    ArchiveOptions archive;
};

struct SyncEntry
{
    Source source;              // object key or remote page
    Destination destination;    // local file/directory
    std::optional<std::string> sha256;
    bool sync = true;           // false = keep the entry but skip it
    ExtractMode extract = ExtractMode::None;
};

struct SyncConfig
{
    SyncOptions options;
    StorageConfig storage;
    RemoteConfig remote;
    std::vector<SyncEntry> files;
};

} // namespace bucket_sync
