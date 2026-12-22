#include "bucket_sync/config.h"
#include "url_codec.h"

#include <toml.hpp>

#include <algorithm>
#include <limits>
#include <set>
#include <cctype>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <system_error>

namespace bucket_sync
{
namespace
{

[[nodiscard]] bool IsHexSha256(std::string_view text)
{
    if (text.size() != 64)
        return false;
    return std::all_of(text.begin(), text.end(), [](unsigned char c) {
        return std::isxdigit(c) != 0;
    });
}

[[nodiscard]] bool HasParentEscape(const std::filesystem::path &relative)
{
    for (const auto &part : relative)
    {
        if (part == "..")
            return true;
    }
    return false;
}

enum class ArchiveKind
{
    None,
    TarZstd,
    Zstd,
    TarGzip,
    Gzip,
    Zip,
};

[[nodiscard]] std::string LowerAscii(std::string_view text)
{
    std::string out(text);
    std::transform(out.begin(), out.end(), out.begin(),
                   [](unsigned char c) {
                       return static_cast<char>(std::tolower(c));
                   });
    return out;
}

[[nodiscard]] bool EndsWith(std::string_view text, std::string_view suffix)
{
    return text.size() >= suffix.size() &&
           text.substr(text.size() - suffix.size()) == suffix;
}

[[nodiscard]] ArchiveKind DetectArchive(std::string_view key)
{
    const std::string lower = LowerAscii(key);
    if (EndsWith(lower, ".tar.zst"))
        return ArchiveKind::TarZstd;
    if (EndsWith(lower, ".zst"))
        return ArchiveKind::Zstd;
    if (EndsWith(lower, ".tar.gz"))
        return ArchiveKind::TarGzip;
    if (EndsWith(lower, ".gz"))
        return ArchiveKind::Gzip;
    if (EndsWith(lower, ".zip"))
        return ArchiveKind::Zip;
    return ArchiveKind::None;
}

[[nodiscard]] std::optional<ExtractMode> ParseExtractMode(std::string_view text)
{
    if (text == "auto")
        return ExtractMode::Auto;
    if (text == "none")
        return ExtractMode::None;
    if (text == "stream")
        return ExtractMode::Stream;
    if (text == "after")
        return ExtractMode::After;
    return std::nullopt;
}

[[nodiscard]] std::optional<RemoteKind> DetectRemoteKind(std::string_view url,
                                                         ConfigError &error)
{
    const std::string lower = LowerAscii(url);
    if (lower.rfind("https://www.gamemaps.com/details/", 0) == 0 ||
        lower.rfind("https://gamemaps.com/details/", 0) == 0)
        return RemoteKind::Gamemaps;
    if (lower.rfind("https://steamcommunity.com/sharedfiles/filedetails/", 0) ==
            0 ||
        lower.rfind("http://steamcommunity.com/sharedfiles/filedetails/", 0) ==
            0)
        return RemoteKind::SteamWorkshop;

    error.message = "[[files]].url must be a gamemaps details or Steam Workshop "
                    "URL (got " +
                    std::string(url) + ")";
    return std::nullopt;
}

[[nodiscard]] std::optional<ExtractMode> ResolveExtractMode(
    ExtractMode requested, ArchiveKind kind, std::string_view key,
    ConfigError &error)
{
    const bool zstd = kind == ArchiveKind::TarZstd || kind == ArchiveKind::Zstd;
    const bool gzip = kind == ArchiveKind::TarGzip || kind == ArchiveKind::Gzip;

    if (requested == ExtractMode::Auto)
    {
        if (zstd)
            return ExtractMode::Stream;
        if (gzip)
            return ExtractMode::After;
        return ExtractMode::None;
    }
    if (requested == ExtractMode::None)
        return ExtractMode::None;

    // stream/after are only defined for the sequential zstd/gzip formats;
    // zip and ordinary object keys are not extraction targets.
    if (!zstd && !gzip)
    {
        error.message = "[[files]].extract=" +
                        std::string(requested == ExtractMode::Stream ? "stream"
                                                                     : "after") +
                        " is not supported for " + std::string(key) +
                        " (only .tar.zst/.zst/.tar.gz/.gz)";
        return std::nullopt;
    }
    return requested;
}

[[nodiscard]] std::optional<toml::table> ParseFile(const std::filesystem::path &path,
                                                   ConfigError &error)
{
    toml::parse_result result = toml::parse_file(path.string());
    if (!result)
    {
        const toml::parse_error &parse_error = result.error();
        error.message = "file '" + path.string() + "': " +
                        std::string(parse_error.description());
        error.line = static_cast<int>(parse_error.source().begin.line);
        error.column = static_cast<int>(parse_error.source().begin.column);
        return std::nullopt;
    }
    return std::move(result).table();
}

[[nodiscard]] std::optional<std::string> ResolveString(const toml::table &table,
                                                       std::string_view key,
                                                       std::string_view env_name,
                                                       bool required,
                                                       std::string_view fallback,
                                                       ConfigError &error)
{
    if (auto value = table[std::string(key)].value<std::string>())
    {
        auto expanded = ExpandEnvironment(*value, error);
        if (!expanded)
            return std::nullopt;
        return expanded;
    }

    if (!env_name.empty())
    {
        if (const char *env_value = std::getenv(std::string(env_name).c_str()))
            return std::string(env_value);
    }

    if (!fallback.empty())
        return std::string(fallback);

    if (required)
    {
        error.message = "missing required key '" + std::string(key) + "'";
        error.line = 0;
        error.column = 0;
        return std::nullopt;
    }
    return std::string{};
}

[[nodiscard]] std::optional<std::uint64_t> ResolveUint(const toml::table &table,
                                                       std::string_view key,
                                                       std::string_view env_name,
                                                       std::uint64_t fallback,
                                                       ConfigError &error)
{
    if (auto value = table[std::string(key)].value<std::int64_t>())
    {
        if (*value < 0)
        {
            error.message = "key '" + std::string(key) + "' must be non-negative";
            return std::nullopt;
        }
        return static_cast<std::uint64_t>(*value);
    }

    if (!env_name.empty())
    {
        if (const char *env_value = std::getenv(std::string(env_name).c_str()))
        {
            std::istringstream stream(env_value);
            std::uint64_t parsed = 0;
            stream >> parsed;
            if (!stream.fail() && stream.eof())
                return parsed;
            error.message = "environment variable " + std::string(env_name) +
                            " is not a non-negative integer";
            return std::nullopt;
        }
    }

    return fallback;
}

[[nodiscard]] std::optional<bool> ResolveBool(const toml::table &table, std::string_view key,
                                              std::string_view env_name, bool fallback,
                                              ConfigError &error)
{
    if (auto value = table[std::string(key)].value<bool>())
        return *value;

    if (!env_name.empty())
    {
        if (const char *env_value = std::getenv(std::string(env_name).c_str()))
        {
            std::string lowered(env_value);
            std::transform(lowered.begin(), lowered.end(), lowered.begin(),
                           [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
            if (lowered == "1" || lowered == "true" || lowered == "yes" || lowered == "on")
                return true;
            if (lowered == "0" || lowered == "false" || lowered == "no" || lowered == "off")
                return false;
            error.message = "environment variable " + std::string(env_name) +
                            " is not a boolean (1/0/true/false)";
            return std::nullopt;
        }
    }

    return fallback;
}

} // namespace

std::string ConfigError::Format() const
{
    if (line > 0)
        return message + " (line " + std::to_string(line) + ", column " +
               std::to_string(column) + ")";
    return message;
}

std::optional<std::string> ExpandEnvironment(std::string_view input, ConfigError &error)
{
    std::string output;
    output.reserve(input.size());

    for (std::size_t i = 0; i < input.size();)
    {
        if (input[i] == '$' && i + 1 < input.size() && input[i + 1] == '{')
        {
            const std::size_t end = input.find('}', i + 2);
            if (end == std::string_view::npos)
            {
                error.message = "unterminated ${...} in value";
                return std::nullopt;
            }

            const std::string name(input.substr(i + 2, end - i - 2));
            if (name.empty())
            {
                error.message = "empty ${} in value";
                return std::nullopt;
            }

            const char *value = std::getenv(name.c_str());
            if (value == nullptr)
            {
                error.message = "environment variable " + name + " is not set";
                return std::nullopt;
            }

            output.append(value);
            i = end + 1;
            continue;
        }

        output.push_back(input[i]);
        ++i;
    }

    return output;
}

std::optional<SyncConfig> LoadConfig(const std::filesystem::path &path,
                                     const std::filesystem::path &game_root,
                                     ConfigError &error)
{
    if (game_root.is_relative())
    {
        error.message = "game root must be absolute";
        return std::nullopt;
    }

    auto table = ParseFile(path, error);
    if (!table)
        return std::nullopt;

    SyncConfig config;
    config.options.root = game_root;

    const toml::table *sync = (*table)["sync"].as_table();
    if (sync == nullptr)
    {
        error.message = "missing [sync] table";
        return std::nullopt;
    }

    auto map = ResolveString(*sync, "map", "BUCKET_SYNC_MAP", false,
                             "left4dead2/addons/sync_map.toml", error);
    if (!map)
        return std::nullopt;
    config.options.map = *map;

    auto key_encoding = ResolveString(*sync, "key_encoding", "BUCKET_SYNC_KEY_ENCODING",
                                      false, "raw", error);
    if (!key_encoding)
        return std::nullopt;
    if (*key_encoding != "url" && *key_encoding != "raw")
    {
        error.message = "[sync].key_encoding must be 'url' or 'raw'";
        return std::nullopt;
    }
    config.options.key_encoding = *key_encoding;

    auto filename_encoding = ResolveString(
        *sync, "filename_encoding", "BUCKET_SYNC_FILENAME_ENCODING", false, "url", error);
    if (!filename_encoding)
        return std::nullopt;
    if (*filename_encoding != "url" && *filename_encoding != "raw")
    {
        error.message = "[sync].filename_encoding must be 'url' or 'raw'";
        return std::nullopt;
    }
    config.options.filename_encoding = *filename_encoding;

    auto threads = ResolveUint(*sync, "threads", "BUCKET_SYNC_THREADS", 2, error);
    if (!threads)
        return std::nullopt;
    if (*threads == 0 || *threads > 64)
    {
        error.message = "[sync].threads must be between 1 and 64";
        return std::nullopt;
    }
    config.options.download.threads = static_cast<unsigned>(*threads);

    auto chunk = ResolveUint(*sync, "chunk_size", "BUCKET_SYNC_CHUNK_SIZE",
                             std::uint64_t{8} * 1024u * 1024u, error);
    if (!chunk || *chunk == 0)
    {
        if (!chunk)
            return std::nullopt;
        error.message = "[sync].chunk_size must be positive";
        return std::nullopt;
    }
    config.options.download.chunk_size = *chunk;

    auto buffer_chunks = ResolveUint(*sync, "buffer_chunks", "BUCKET_SYNC_BUFFER_CHUNKS", 8, error);
    if (!buffer_chunks || *buffer_chunks == 0 || *buffer_chunks > 64)
    {
        if (!buffer_chunks)
            return std::nullopt;
        error.message = "[sync].buffer_chunks must be between 1 and 64";
        return std::nullopt;
    }
    config.options.download.buffer_chunks = static_cast<unsigned>(*buffer_chunks);

    // 32-bit process: bound the fixed buffer pool explicitly. The downloader
    // allocates chunk_size * buffer_chunks up front and never grows it.
    constexpr std::uint64_t kMaxBufferBytes = 512ull * 1024ull * 1024ull;
    if (config.options.download.chunk_size > kMaxBufferBytes ||
        config.options.download.chunk_size >
            std::numeric_limits<std::size_t>::max() /
                config.options.download.buffer_chunks ||
        config.options.download.chunk_size * config.options.download.buffer_chunks >
            kMaxBufferBytes)
    {
        error.message =
            "[sync] chunk_size * buffer_chunks exceeds the 512 MiB 32-bit budget";
        return std::nullopt;
    }

    auto idle = ResolveUint(*sync, "idle_seconds", "BUCKET_SYNC_IDLE_SECONDS", 120, error);
    if (!idle)
        return std::nullopt;
    config.options.idle_seconds = static_cast<unsigned>(*idle);

    auto extract = ResolveString(*sync, "extract", "BUCKET_SYNC_EXTRACT", false,
                                 "auto", error);
    if (!extract)
        return std::nullopt;
    const auto parsed_extract = ParseExtractMode(*extract);
    if (!parsed_extract)
    {
        error.message = "[sync].extract must be auto, none, stream or after";
        return std::nullopt;
    }
    config.options.archive.default_mode = *parsed_extract;

    auto into_subdir = ResolveBool(
        *sync, "extract_into_subdir", "BUCKET_SYNC_EXTRACT_INTO_SUBDIR",
        false, error);
    if (!into_subdir)
        return std::nullopt;
    config.options.archive.into_subdir = *into_subdir;

    auto archive_queue = ResolveUint(
        *sync, "archive_queue_bytes", "BUCKET_SYNC_ARCHIVE_QUEUE_BYTES",
        std::uint64_t{4} * 1024u * 1024u, error);
    if (!archive_queue || *archive_queue < std::uint64_t{64} * 1024u ||
        *archive_queue > std::uint64_t{256} * 1024u * 1024u)
    {
        if (!archive_queue)
            return std::nullopt;
        error.message =
            "[sync].archive_queue_bytes must be between 65536 and 268435456";
        return std::nullopt;
    }
    config.options.archive.queue_bytes = *archive_queue;

    auto transport = ResolveString(
        *sync, "transport", "BUCKET_SYNC_TRANSPORT", false, "ranged", error);
    if (!transport)
        return std::nullopt;
    const std::string transport_lower = LowerAscii(*transport);
    if (transport_lower == "direct")
        config.options.download.transport = TransportPolicy::Direct;
    else if (transport_lower == "ranged")
        config.options.download.transport = TransportPolicy::Ranged;
    else if (transport_lower == "auto")
        config.options.download.transport = TransportPolicy::Auto;
    else
    {
        error.message = "[sync].transport must be auto, direct or ranged";
        return std::nullopt;
    }

    auto verify = ResolveBool(*sync, "verify_sha256", "BUCKET_SYNC_VERIFY_SHA256", true, error);
    if (!verify)
        return std::nullopt;
    config.options.download.verify_sha256 = *verify;

    auto retries = ResolveUint(*sync, "retries", "BUCKET_SYNC_RETRIES", 6, error);
    if (!retries || *retries > 10)
    {
        if (!retries)
            return std::nullopt;
        error.message = "[sync].retries must be between 0 and 10";
        return std::nullopt;
    }
    config.options.download.retries = static_cast<unsigned>(*retries);

    auto backoff = ResolveUint(*sync, "retry_backoff_ms", "BUCKET_SYNC_RETRY_BACKOFF_MS",
                               500, error);
    if (!backoff)
        return std::nullopt;
    config.options.download.retry_backoff_ms = static_cast<unsigned>(*backoff);

    auto max_backoff = ResolveUint(*sync, "retry_backoff_max_ms",
                                   "BUCKET_SYNC_RETRY_BACKOFF_MAX_MS", 30000, error);
    if (!max_backoff || *max_backoff == 0)
    {
        if (!max_backoff)
            return std::nullopt;
        error.message = "[sync].retry_backoff_max_ms must be greater than 0";
        return std::nullopt;
    }
    config.options.download.retry_backoff_max_ms = static_cast<unsigned>(*max_backoff);

    auto budget = ResolveUint(*sync, "retry_budget_seconds",
                              "BUCKET_SYNC_RETRY_BUDGET_SECONDS", 180, error);
    if (!budget)
        return std::nullopt;
    config.options.download.retry_budget_seconds = static_cast<unsigned>(*budget);

    auto consecutive = ResolveUint(*sync, "consecutive_failures",
                                   "BUCKET_SYNC_CONSECUTIVE_FAILURES", 8, error);
    if (!consecutive || *consecutive == 0 || *consecutive > 64)
    {
        if (!consecutive)
            return std::nullopt;
        error.message = "[sync].consecutive_failures must be between 1 and 64";
        return std::nullopt;
    }
    config.options.download.consecutive_failures = static_cast<unsigned>(*consecutive);

    auto slow = ResolveUint(*sync, "slow_chunk_ms", "BUCKET_SYNC_SLOW_CHUNK_MS",
                            30000, error);
    if (!slow)
        return std::nullopt;
    config.options.download.slow_chunk_ms = static_cast<unsigned>(*slow);

    auto stall = ResolveUint(*sync, "stall_seconds", "BUCKET_SYNC_STALL_SECONDS", 120, error);
    if (!stall)
        return std::nullopt;
    config.options.download.stall_seconds = static_cast<unsigned>(*stall);

    auto remote_anonymous = ResolveBool(*sync, "remote_anonymous",
                                        "BUCKET_REMOTE_ANONYMOUS", true, error);
    if (!remote_anonymous)
        return std::nullopt;
    config.remote.anonymous = *remote_anonymous;

    if (const toml::table *remote = (*table)["remote"].as_table())
    {
        auto user_agent = ResolveString(*remote, "user_agent",
                                        "BUCKET_REMOTE_USER_AGENT", false, {}, error);
        if (!user_agent)
            return std::nullopt;
        config.remote.user_agent = *user_agent;

        auto trim_base = [&error](std::string value,
                                  std::string_view label) -> std::optional<std::string> {
            while (!value.empty() && value.back() == '/')
                value.pop_back();
            if (value.rfind("https://", 0) != 0)
            {
                error.message = std::string(label) +
                                " must be an https:// base URL";
                return std::nullopt;
            }
            return value;
        };

        if (const toml::table *steam = (*remote)["steam"].as_table())
        {
            auto base = ResolveString(*steam, "api_base",
                                      "BUCKET_STEAM_API_BASE", false,
                                      "https://api.steampowered.com", error);
            if (!base)
                return std::nullopt;
            auto normalized = trim_base(*base, "[remote.steam].api_base");
            if (!normalized)
                return std::nullopt;
            config.remote.steam.api_base = *normalized;

            auto add_fallback = [&](std::string_view text) -> bool {
                std::string trimmed(text);
                while (!trimmed.empty() &&
                       (trimmed.front() == ' ' || trimmed.front() == '\t'))
                    trimmed.erase(trimmed.begin());
                while (!trimmed.empty() &&
                       (trimmed.back() == ' ' || trimmed.back() == '\t'))
                    trimmed.pop_back();
                if (trimmed.empty())
                    return true;
                auto expanded = ExpandEnvironment(trimmed, error);
                if (!expanded)
                    return false;
                auto fallback = trim_base(std::move(*expanded),
                                          "[remote.steam].api_fallbacks[]");
                if (!fallback)
                    return false;
                const auto &bases = config.remote.steam.api_fallbacks;
                if (*fallback != config.remote.steam.api_base &&
                    std::find(bases.begin(), bases.end(), *fallback) ==
                        bases.end())
                    config.remote.steam.api_fallbacks.push_back(
                        std::move(*fallback));
                return true;
            };

            if (const toml::array *fallbacks =
                    (*steam)["api_fallbacks"].as_array())
            {
                for (const auto &node : *fallbacks)
                {
                    const auto value = node.value<std::string>();
                    if (!value)
                    {
                        error.message =
                            "[remote.steam].api_fallbacks must be strings";
                        return std::nullopt;
                    }
                    if (!add_fallback(*value))
                        return std::nullopt;
                }
            }
            else if (const char *env_fallbacks =
                         std::getenv("BUCKET_STEAM_API_FALLBACKS"))
            {
                std::string_view remaining(env_fallbacks);
                while (!remaining.empty())
                {
                    const std::size_t comma = remaining.find(',');
                    const std::string_view part = remaining.substr(0, comma);
                    if (!add_fallback(part))
                        return std::nullopt;
                    if (comma == std::string_view::npos)
                        break;
                    remaining.remove_prefix(comma + 1);
                }
            }

            auto failover = ResolveUint(*steam, "failover_after",
                                        "BUCKET_STEAM_FAILOVER_AFTER", 0, error);
            if (!failover || *failover > 20)
            {
                if (!failover)
                    return std::nullopt;
                error.message =
                    "[remote.steam].failover_after must be between 0 and 20";
                return std::nullopt;
            }
            config.remote.steam.failover_after =
                static_cast<unsigned>(*failover);

            auto details_api = ResolveString(
                *steam, "details_api", "BUCKET_STEAM_DETAILS_API", false,
                "legacy", error);
            if (!details_api)
                return std::nullopt;
            const std::string details_lower = LowerAscii(*details_api);
            if (details_lower == "publishedfileservice")
                config.remote.steam.details_api =
                    SteamDetailsApi::PublishedFileService;
            else if (details_lower == "steamworkshopdownloader")
                config.remote.steam.details_api =
                    SteamDetailsApi::SteamWorkshopDownloader;
            else if (details_lower != "legacy")
            {
                error.message =
                    "[remote.steam].details_api must be legacy, "
                    "publishedfileservice or steamworkshopdownloader";
                return std::nullopt;
            }

            auto swd_endpoint = ResolveString(
                *steam, "swd_endpoint", "BUCKET_STEAM_SWD_ENDPOINT", false,
                "https://steamworkshopdownloader.io/api/details/file", error);
            if (!swd_endpoint)
                return std::nullopt;
            auto normalized_swd = trim_base(
                std::move(*swd_endpoint), "[remote.steam].swd_endpoint");
            if (!normalized_swd)
                return std::nullopt;
            config.remote.steam.swd_endpoint = *normalized_swd;

            auto degraded = ResolveString(
                *steam, "degraded_fallback", "BUCKET_STEAM_DEGRADED_FALLBACK",
                false, "none", error);
            if (!degraded)
                return std::nullopt;
            const std::string degraded_lower = LowerAscii(*degraded);
            if (degraded_lower == "steamworkshopdownloader")
                config.remote.steam.degraded_swd = true;
            else if (degraded_lower != "none")
            {
                error.message =
                    "[remote.steam].degraded_fallback must be none or "
                    "steamworkshopdownloader";
                return std::nullopt;
            }
            if (config.remote.steam.degraded_swd &&
                config.remote.steam.details_api !=
                    SteamDetailsApi::PublishedFileService)
            {
                error.message =
                    "[remote.steam].degraded_fallback requires "
                    "details_api=publishedfileservice";
                return std::nullopt;
            }

            auto api_key = ResolveString(*steam, "api_key",
                                         "BUCKET_STEAM_API_KEY", false, {}, error);
            if (!api_key)
                return std::nullopt;
            if (!api_key->empty())
                config.remote.steam.api_key = *api_key;

            auto username = ResolveString(*steam, "username",
                                          "BUCKET_STEAM_USER", false, {}, error);
            if (!username)
                return std::nullopt;
            if (!username->empty())
                config.remote.steam.username = *username;

            auto password = ResolveString(*steam, "password",
                                          "BUCKET_STEAM_PASS", false, {}, error);
            if (!password)
                return std::nullopt;
            if (!password->empty())
                config.remote.steam.password = *password;
        }

        if (const toml::table *gamemaps = (*remote)["gamemaps"].as_table())
        {
            auto base = ResolveString(*gamemaps, "base_url",
                                      "BUCKET_GAMEMAPS_BASE", false,
                                      "https://www.gamemaps.com", error);
            if (!base)
                return std::nullopt;
            auto normalized = trim_base(*base, "[remote.gamemaps].base_url");
            if (!normalized)
                return std::nullopt;
            config.remote.gamemaps.base_url = *normalized;

            auto username = ResolveString(*gamemaps, "username",
                                          "BUCKET_GAMEMAPS_USER", false, {}, error);
            if (!username)
                return std::nullopt;
            if (!username->empty())
                config.remote.gamemaps.username = *username;

            auto password = ResolveString(*gamemaps, "password",
                                          "BUCKET_GAMEMAPS_PASS", false, {}, error);
            if (!password)
                return std::nullopt;
            if (!password->empty())
                config.remote.gamemaps.password = *password;
        }
    }

    if (const toml::table *storage = (*table)["storage"].as_table())
    {
        auto type = ResolveString(*storage, "type", "BUCKET_TYPE", false, "s3", error);
        if (!type)
            return std::nullopt;
        config.storage.type = *type;

        auto endpoint = ResolveString(*storage, "endpoint", "BUCKET_ENDPOINT", false, {}, error);
        if (!endpoint)
            return std::nullopt;
        config.storage.endpoint = *endpoint;

        auto region = ResolveString(*storage, "region", "BUCKET_REGION", false, {}, error);
        if (!region)
            return std::nullopt;
        config.storage.region = *region;

        auto bucket = ResolveString(*storage, "bucket", "BUCKET_NAME", false, {}, error);
        if (!bucket)
            return std::nullopt;
        config.storage.bucket = *bucket;

        auto access = ResolveString(*storage, "access_key", "BUCKET_ACCESS_KEY", false, {}, error);
        if (!access)
            return std::nullopt;
        if (!access->empty())
            config.storage.access_key = *access;

        auto secret = ResolveString(*storage, "secret_key", "BUCKET_SECRET_KEY", false, {}, error);
        if (!secret)
            return std::nullopt;
        if (!secret->empty())
            config.storage.secret_key = *secret;

        auto path_style = ResolveBool(*storage, "path_style", "BUCKET_PATH_STYLE", false, error);
        if (!path_style)
            return std::nullopt;
        config.storage.path_style = *path_style;

        auto timeout = ResolveUint(*storage, "timeout_seconds",
                                   "BUCKET_TIMEOUT_SECONDS", 120, error);
        if (!timeout)
            return std::nullopt;
        config.storage.timeout_seconds = *timeout;

        auto io_timeout = ResolveUint(*storage, "io_timeout_seconds",
                                      "BUCKET_IO_TIMEOUT_SECONDS", 60, error);
        if (!io_timeout)
            return std::nullopt;
        config.storage.io_timeout_seconds = *io_timeout;
    }

    const std::filesystem::path map_path = config.options.map.is_absolute()
                                               ? config.options.map
                                               : game_root / config.options.map;
    auto files = LoadSyncMap(map_path, error, config.options.key_encoding,
                             config.options.filename_encoding,
                             config.options.archive.default_mode);
    if (!files)
        return std::nullopt;
    config.files = std::move(*files);
    return config;
}

std::optional<std::vector<SyncEntry>> LoadSyncMap(const std::filesystem::path &path,
                                                  ConfigError &error,
                                                  std::string_view key_encoding,
                                                  std::string_view filename_encoding,
                                                  ExtractMode default_extract)
{
    auto table = ParseFile(path, error);
    if (!table)
        return std::nullopt;

    const toml::array *files = (*table)["files"].as_array();
    if (files == nullptr)
    {
        error.message = "missing [[files]] array";
        return std::nullopt;
    }

    std::vector<SyncEntry> entries;
    entries.reserve(files->size());
    std::set<std::string> seen_keys;
    // A dest may be shared only when every user names a directory. The actual
    // per-file targets are resolved later (URL parts) or published as one
    // archive tree; two concrete file targets must stay unique.
    struct SeenDest
    {
        bool directory = false;
    };
    std::map<std::string, SeenDest> seen_dests;

    for (const auto &node : *files)
    {
        const toml::table *entry = node.as_table();
        if (entry == nullptr)
        {
            error.message = "each [[files]] entry must be a table";
            return std::nullopt;
        }

        auto key = (*entry)["key"].value<std::string>();
        auto url = (*entry)["url"].value<std::string>();
        if (key && url)
        {
            error.message = "[[files]] must use either key or url, not both";
            return std::nullopt;
        }
        if ((!key || key->empty()) && (!url || url->empty()))
        {
            error.message = "[[files]].key or [[files]].url is required";
            return std::nullopt;
        }

        Source source;
        std::string source_name;
        const bool is_url = url && !url->empty();
        if (!is_url)
        {
            if (key->find("://") != std::string::npos)
            {
                error.message = "[[files]].key must be an object key, not a URL";
                return std::nullopt;
            }
            if (key_encoding == "url")
            {
                Result<std::string> decoded = DecodeUrlKey(*key);
                if (!decoded)
                {
                    error.message = "[[files]].key URL decode failed: " +
                                    decoded.error().message;
                    return std::nullopt;
                }
                *key = std::move(*decoded);
            }
            source_name = *key;
            source = ObjectKey{*key};
        }
        else
        {
            const auto kind = DetectRemoteKind(*url, error);
            if (!kind)
                return std::nullopt;
            source_name = *url;
            source = RemoteUrl{*url, *kind};
        }

        auto extract_value = (*entry)["extract"].value<std::string>();
        ExtractMode requested_extract = default_extract;
        if (extract_value)
        {
            const auto parsed = ParseExtractMode(*extract_value);
            if (!parsed)
            {
                error.message = "[[files]].extract must be auto, none, stream or after";
                return std::nullopt;
            }
            requested_extract = *parsed;
        }

        ExtractMode extract_mode = ExtractMode::None;
        if (!is_url)
        {
            const auto resolved_extract =
                ResolveExtractMode(requested_extract, DetectArchive(*key), *key,
                                   error);
            if (!resolved_extract)
                return std::nullopt;
            extract_mode = *resolved_extract;
        }
        else if (requested_extract != ExtractMode::Auto &&
                 requested_extract != ExtractMode::None)
        {
            error.message =
                "[[files]].extract is not supported for a remote url entry";
            return std::nullopt;
        }

        auto dest = (*entry)["dest"].value<std::string>();
        bool dest_is_directory = false;
        if (!dest || dest->empty())
        {
            if (is_url || extract_mode != ExtractMode::None)
            {
                error.message = "[[files]].dest is required for this entry";
                return std::nullopt;
            }
            // The default is the addons directory; the object basename is the
            // local filename. No repeated "....vpk" in every entry.
            dest = "left4dead2/addons/";
            dest_is_directory = true;
        }
        else if (filename_encoding == "url")
        {
            Result<std::string> decoded = DecodeUrlKey(*dest);
            if (!decoded)
            {
                error.message = "[[files]].dest URL decode failed: " +
                                decoded.error().message;
                return std::nullopt;
            }
            *dest = std::move(*decoded);
        }
        if (!dest_is_directory)
        {
            const std::string &value = *dest;
            dest_is_directory = !value.empty() &&
                                (value.back() == '/' || value.back() == '\\');
        }
        if (extract_mode != ExtractMode::None && !dest_is_directory)
        {
            error.message =
                "[[files]].dest must end with '/' for an extraction entry";
            return std::nullopt;
        }

        std::filesystem::path relative(*dest);
        if (!is_url && extract_mode == ExtractMode::None && dest_is_directory)
        {
            const std::filesystem::path filename =
                std::filesystem::path(*key).filename();
            if (filename.empty())
            {
                error.message = "[[files]].key has no filename for dest directory";
                return std::nullopt;
            }
            relative /= filename;
        }
        if (relative.empty() || relative == "." || !relative.is_relative() ||
            HasParentEscape(relative))
        {
            error.message = "[[files]].dest must be a relative path inside root";
            return std::nullopt;
        }
        // Store directory destinations without a trailing separator; the
        // filesystem APIs otherwise see an empty filename and archive staging
        // cannot derive `<name>.extract.tmp`.
        relative = relative.lexically_normal();
        while (!relative.empty() && relative.filename().empty() &&
               relative != relative.root_path())
            relative = relative.parent_path();

        SyncEntry item;
        item.source = std::move(source);
        item.destination.path = relative;
        const bool destination_is_directory =
            extract_mode != ExtractMode::None ||
            (is_url && dest_is_directory);
        item.destination.kind = destination_is_directory
                                   ? DestinationKind::Directory
                                   : DestinationKind::File;
        item.extract = extract_mode;
        const bool target_is_directory = destination_is_directory;
        if (!is_url && extract_mode == ExtractMode::None && !dest_is_directory)
        {
            item.destination.renamed =
                relative.filename() != std::filesystem::path(*key).filename();
        }

        if (auto sync = (*entry)["sync"].value<bool>())
            item.sync = *sync;

        // Only enabled entries race for a target. A disabled historical entry
        // sharing the same dest must not block the whole map.
        if (item.sync)
        {
            if (!seen_keys.insert(source_name).second)
            {
                error.message = "duplicate enabled source in sync map: " +
                                source_name;
                return std::nullopt;
            }
            const std::string normalized_dest =
                relative.lexically_normal().string();
            const auto existing = seen_dests.find(normalized_dest);
            if (existing != seen_dests.end())
            {
                // Sharing is only safe between directory targets: archive
                // trees and unresolved URL parts resolve to distinct files
                // later, where JobBuilder performs the concrete target check.
                if (!existing->second.directory || !target_is_directory)
                {
                    error.message = "duplicate enabled dest in sync map: " +
                                    *dest;
                    return std::nullopt;
                }
            }
            else
            {
                seen_dests.emplace(normalized_dest,
                                   SeenDest{target_is_directory});
            }
        }

        if (auto sha = (*entry)["sha256"].value<std::string>())
        {
            if (!IsHexSha256(*sha))
            {
                error.message = "[[files]].sha256 must be 64 hex characters";
                return std::nullopt;
            }
            item.sha256 = *sha;
        }

        // Single control source: global [sync] in bucket_sync.toml. Reject
        // per-entry tuning instead of silently ignoring it.
        for (const char *name : {"chunk_size", "threads", "buffer_chunks", "retries"})
        {
            if ((*entry)[name])
            {
                error.message = std::string("[[files]].") + name +
                                " is not supported; tune [sync] in bucket_sync.toml";
                return std::nullopt;
            }
        }

        entries.push_back(std::move(item));
    }

    if (entries.empty())
    {
        error.message = "sync map contains no files";
        return std::nullopt;
    }

    return entries;
}

bool WriteDefaultConfig(const std::filesystem::path &path, ConfigError &error,
                        bool overwrite)
{
    std::error_code ec;
    if (!overwrite && std::filesystem::exists(path, ec))
    {
        error.message = "config already exists: " + path.string();
        return false;
    }

    std::ofstream out(path);
    if (!out)
    {
        error.message = "cannot write config: " + path.string();
        return false;
    }

    out << R"(# bucket_sync.toml —— 首次运行自动生成；显式值 > 环境变量 > 默认值
# 任意密钥都可以写成 "${ENV_NAME}"，由环境变量注入。

[sync]
# 根目录固定为 srcds 运行根目录（srcds_linux 所在目录，即 V社游戏根目录，
# 例如 /home/container；不是 left4dead2/ 也不是 addons/），不可配置。
# 同步清单（相对 V社游戏根目录，或绝对路径）；默认在 addons 下
map = "left4dead2/addons/sync_map.toml"
# 分片下载线程数
threads = 2
# 分片大小（字节）
chunk_size = 8388608
# 固定缓冲池的 chunk 数量（总内存 = chunk_size * buffer_chunks）
buffer_chunks = 8
# 无玩家持续多少秒后才自动同步
idle_seconds = 120
# 归档解压：auto | none | stream | after（条目可单独覆盖）
# auto: .tar.zst/.zst 边下边解；.gz/.tar.gz 下载后解；zip 不解
extract = "auto"
# 解压到 dest/<归档名>/，默认 false 直接解到 dest/
extract_into_subdir = false
# 解压生产者/消费者队列下限（字节；运行时至少 2*chunk_size）
archive_queue_bytes = 4194304
# 传输策略：ranged（分片/可续传）| direct（OpenDAL 真流式，默认）
#
# 速度：大归档、高延迟或单连接带宽受限时，direct 通常远快于 ranged。
#   ranged 每片一次 range 请求，再按偏移重组；direct 只开一个 OpenDAL
#   BlockingReader，顺序把字节交给 ArchiveSink/libarchive，应用层不切分片、
#   不重组、不维护分片 digest/durable 状态，少大量请求/握手/调度开销。
# 进度保障：ranged 把每个已完成分片的 digest/durable 落盘，失败后只补未完成
#   分片，进度可续；direct 没有 .part 和断点，只有运行中的实时进度，失败或
#   取消后从 0 重来，不保证已完成字节。
# 范围：direct 只用于 extract=stream 的对象存储归档；普通文件和 after 模式
#   仍走 ranged。gamemaps/Steam URL 解析不受影响。
# 代价：direct 无断点，失败/取消从 0 重来；OpenDAL 无 reader 或
#   不支持时显式失败，不静默回退到 ranged。
# 建议：tar.zst 归档、网络稳定时默认用 direct；需要断点续传/进度保障时选
#   ranged（默认）。
transport = "direct"
# 是否做 sha256 校验
verify_sha256 = true
# 单个分片失败后的重试次数与退避
retries = 3
retry_backoff_ms = 1000
# R2/慢速对象存储：只记录，不因此中断
slow_chunk_ms = 30000
stall_seconds = 120

[storage]
# s3 / webdav
type = "s3"
endpoint = "https://s3.example.com"
region = "us-east-1"
bucket = "l4d2-assets"
path_style = true
# 请求超时：慢速对象存储可适当加大；0 表示不加 timeout layer
timeout_seconds = 30
io_timeout_seconds = 30
access_key = "${BUCKET_ACCESS_KEY}"
secret_key = "${BUCKET_SECRET_KEY}"

# ── 远程来源（gamemaps / Steam 创意工坊）────────────────────────────────
# 只支持 sync_map.toml 里的 url 条目。匿名优先；账号只写在这里或环境变量，
# SourcePawn 插件不读取、不打印、不缓存这些字段。
# remote_anonymous = true          # false = 必须使用配置的账号/API key
#
# [remote]
# user_agent = "bucket-sync/1.0"
#
# [remote.steam]
# api_base = "https://api.steampowered.com"
# details_api = "legacy"           # publishedfileservice 可返回必须物品
# degraded_fallback = "steamworkshopdownloader"  # 第三方详情降级通道
# swd_endpoint = "https://steamworkshopdownloader.io/api/details/file"
# api_fallbacks = ["https://steam-api-proxy.example.workers.dev"]
# failover_after = 3              # 0 = 关闭；连续 N 次可重试失败后切备用
# api_key = "${STEAM_API_KEY}"     # 公开 Web API 可省略
#
# [remote.gamemaps]
# base_url = "https://www.gamemaps.com"
# username = "${GAMEMAPS_USER}"
# password = "${GAMEMAPS_PASS}"
)";
    return static_cast<bool>(out);
}

bool WriteDefaultSyncMap(const std::filesystem::path &path, ConfigError &error,
                         bool overwrite)
{
    std::error_code ec;
    if (!overwrite && std::filesystem::exists(path, ec))
    {
        error.message = "sync map already exists: " + path.string();
        return false;
    }

    std::ofstream out(path);
    if (!out)
    {
        error.message = "cannot write sync map: " + path.string();
        return false;
    }

    out << R"(# sync_map.toml —— 默认位于 left4dead2/addons/，由 [sync].map 指定
#
# 这是“桶内对象 -> 本地文件”的完整同步约定，不是只给地图用的。
# VPK、BSP、材质、配置、素材都可以走同一套规则；新增资源类型不需要改代码。
#
# ── 字段约定 ────────────────────────────────────────────────────────────
# key
#   桶内对象路径（raw）。空格/中文直接写；不要写成 http:// 或 s3:// URL。
#   OpenDAL 负责 HTTP 层的百分号转义，这里不做二次编码。
#
# url
#   远程页面，与 key 互斥。只支持 gamemaps details 和 Steam 创意工坊；
#   由扩展在 worker 线程解析（匿名优先，账号只来自 bucket_sync.toml）。
#   gamemaps 产出 zip；Steam 合集展开为多个文件，dest 必须是目录。
#
# dest
#   本地目标，相对于 srcds 运行根目录（srcds_linux 所在目录，即 V社游戏根目录，
#   例如 /home/container；不是 left4dead2/ 也不是 addons/）。
#   · 省略              -> left4dead2/addons/<key 的文件名>
#   · 目录（末尾 /）    -> 目录 + <key 的文件名>
#   · basename 与 key 相同 -> 覆盖语义：替换同名本地文件
#   · basename 与 key 不同 -> 重命名语义：写到新文件名
#   重命名不会自动删除旧文件；旧文件需要 sync prune 或手动清理。
#   dest 里的 %XX 默认按 URL 解码（filename_encoding = "url"）；
#   如果要字面量 %XX，在 bucket_sync.toml 设 filename_encoding = "raw"。
#
# sync
#   true（默认）下载；false 保留条目但跳过下载，且不会被 sync prune 删除。
#   适合临时停用，不必注释掉；其残留仍由 sync clean 按既有规则清理。
#
# sha256
#   可选。64 位十六进制；配置后下载完成会强校验，不匹配保留旧文件。
#
#
# ── 示例 ────────────────────────────────────────────────────────────────

# 1) 显式覆盖：最常见的 addon VPK
[[files]]
key = "maps/c1m1_hotel.vpk"
dest = "left4dead2/addons/c1m1_hotel.vpk"
sync = true
# sha256 = "..."   # 可选

# 2) 省略 dest：覆盖 left4dead2/addons/stu_campus_08.vpk
[[files]]
key = "maps/stu_campus_08.vpk"

# 3) 目录 dest：同样落到 addons，文件名取 key 的 basename
[[files]]
key = "maps/another_map.vpk"
dest = "left4dead2/addons/"

# 4) 重命名语义：key 与本地文件名不同
[[files]]
key = "maps/original_name.vpk"
dest = "left4dead2/addons/display_name.vpk"

# 5) 非地图资源：材质/配置也走同一套同步
[[files]]
key = "materials/models/example/example.vmt"
dest = "left4dead2/materials/models/example/example.vmt"
sync = false

# 6) 归档解压：tar.zst 默认边下边解到目录（内容通常是 .vpk，逐个体检）
[[files]]
key = "packs/bayani.tar.zst"
dest = "left4dead2/addons/bayani/"
# extract = "auto"

# 7) 远程来源：gamemaps（解析出 zip，先当文件下载；不自动解压）
#    url 与 key 互斥；只允许 gamemaps details / Steam 创意工坊链接。
[[files]]
url = "https://www.gamemaps.com/details/36516"
dest = "left4dead2/addons/bayani.zip"

# 8) Steam 创意工坊：单 item 可给文件或目录；合集必须给目录（末尾 /），
#    解析出的每个子项独立下载、独立提交。
[[files]]
url = "https://steamcommunity.com/sharedfiles/filedetails/?id=3830961032"
dest = "left4dead2/addons/workshop/"
)";
    return static_cast<bool>(out);
}

std::filesystem::path DefaultConfigPath(std::string_view fallback)
{
    if (const char *env_path = std::getenv("BUCKET_SYNC_CONFIG"))
        return std::filesystem::path(env_path);
    return std::filesystem::path(std::string(fallback));
}

} // namespace bucket_sync
