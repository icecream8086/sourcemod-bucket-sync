#include "bucket_sync/config.h"

#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <string_view>

namespace
{

int g_failures = 0;

void Check(bool condition, std::string_view what)
{
    if (!condition)
    {
        std::cerr << "FAIL: " << what << '\n';
        ++g_failures;
    }
}

void SetEnv(const char *name, const char *value)
{
    if (value == nullptr)
        unsetenv(name);
    else
        setenv(name, value, 1);
}

class TempDir
{
public:
    TempDir()
    {
        std::filesystem::path base = std::filesystem::temp_directory_path();
        for (int attempt = 0; attempt < 100; ++attempt)
        {
            std::filesystem::path candidate =
                base / ("bucket_sync_test_" + std::to_string(std::rand()) + "_" +
                        std::to_string(attempt));
            std::error_code ec;
            if (std::filesystem::create_directory(candidate, ec))
            {
                path_ = candidate;
                break;
            }
        }
    }

    ~TempDir()
    {
        std::error_code ec;
        std::filesystem::remove_all(path_, ec);
    }

    TempDir(const TempDir &) = delete;
    TempDir &operator=(const TempDir &) = delete;

    [[nodiscard]] const std::filesystem::path &Path() const { return path_; }

private:
    std::filesystem::path path_;
};

void WriteFile(const std::filesystem::path &path, std::string_view text)
{
    std::ofstream out(path);
    out << text;
}

std::string KeyOf(const bucket_sync::SyncEntry &entry)
{
    const auto *key = std::get_if<bucket_sync::ObjectKey>(&entry.source);
    return key ? key->value : std::string();
}

std::string ConfigText(std::string_view map = "left4dead2/addons/sync_map.toml")
{
    std::string text = R"(
[sync]
map = "sync_map.toml"
threads = 3
chunk_size = 1048576
idle_seconds = 7
verify_sha256 = false

[storage]
type = "webdav"
endpoint = "https://dav.example.com"
bucket = "assets"
access_key = "${TEST_ACCESS_KEY}"
secret_key = "explicit-secret"
path_style = true
)";
    const std::string placeholder = "sync_map.toml";
    const std::size_t pos = text.find(placeholder);
    if (pos != std::string::npos)
        text.replace(pos, placeholder.size(), std::string(map));
    return text;
}

} // namespace

int main()
{
    TempDir temp;
    const std::filesystem::path root = temp.Path();
    const std::filesystem::path config_path = root / "bucket_sync.toml";
    const std::filesystem::path map_path = root / "left4dead2/addons/sync_map.toml";
    std::filesystem::create_directories(map_path.parent_path());

    std::filesystem::create_directories(map_path.parent_path());
    WriteFile(map_path, R"(
# a comment
[[files]]
key = "maps/a.vpk"
dest = "addons/a.vpk"

# another comment
[[files]]
key = "maps/b.bsp"
dest = "maps/b.bsp"
sha256 = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
sync = false
)");

    SetEnv("TEST_ACCESS_KEY", "from-env");
    SetEnv("TEST_EXPLICIT", nullptr);

    WriteFile(config_path, ConfigText());

    bucket_sync::ConfigError error;
    auto config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "LoadConfig succeeds: " + error.Format());
    if (config)
    {
        Check(config->options.download.threads == 3, "threads from TOML");
        Check(config->options.download.chunk_size == 1048576, "chunk_size from TOML");
        Check(config->options.idle_seconds == 7, "idle_seconds from TOML");
        Check(!config->options.download.verify_sha256, "verify_sha256 from TOML");
        Check(config->storage.type == "webdav", "storage type");
        Check(config->storage.access_key == "from-env", "access_key from environment");
        Check(config->storage.secret_key == "explicit-secret",
              "explicit secret wins over environment");
        Check(config->files.size() == 2, "two sync entries");
        Check(!config->files[1].sync, "sync=false parsed");
        Check(config->files[0].destination.path == "addons/a.vpk",
              "relative destination kept");
        Check(!config->files[0].sha256.has_value(), "sha256 optional");
        Check(config->files[1].sha256.has_value(), "sha256 parsed");
    }

    // Missing environment variable must fail, not silently expand to empty.
    SetEnv("BUCKET_SYNC_ROOT", nullptr);
    WriteFile(config_path, ConfigText());
    SetEnv("TEST_ACCESS_KEY", nullptr);
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "missing environment variable is rejected");

    // TOML syntax error carries line/column.
    WriteFile(config_path, "[sync\nroot = \"/tmp\"\n");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "invalid TOML rejected");
    Check(error.line > 0, "TOML error has line number");

    // Object keys stay raw (OpenDAL escapes them); dest filenames are
    // URL-decoded by default so config can write %20 instead of a literal
    // space without producing a "%20" file on disk.
    WriteFile(map_path, R"(
[[files]]
key = "maps/map%20Monte%20Grande%20City2.vpk"
dest = "left4dead2/addons/map%20Monte%20Grande%20City2.vpk"
)");
    WriteFile(config_path, ConfigText());
    SetEnv("TEST_ACCESS_KEY", "x");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "URL-encoded filename accepted");
    if (config)
    {
        Check(KeyOf(config->files[0]) == "maps/map%20Monte%20Grande%20City2.vpk",
              "object key stays raw");
        Check(config->files[0].destination.path ==
                  "left4dead2/addons/map Monte Grande City2.vpk",
              "dest filename decoded");
    }

    WriteFile(map_path, R"(
[[files]]
key = "maps/raw.vpk"
dest = "addons/bad%ZZ.vpk"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "invalid filename URL escape rejected");

    // Object keys and dest paths may contain spaces (TOML quoted strings).
    WriteFile(map_path, R"(
[[files]]
key = "maps/map_Monte Grande City2.vpk"
dest = "left4dead2/addons/map Monte Grande City2.vpk"
)");
    WriteFile(config_path, ConfigText());
    SetEnv("TEST_ACCESS_KEY", "x");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "key/dest with spaces is accepted");
    if (config)
    {
        Check(KeyOf(config->files[0]) == "maps/map_Monte Grande City2.vpk",
              "key spaces preserved");
        Check(config->files[0].destination.path ==
                  "left4dead2/addons/map Monte Grande City2.vpk",
              "dest spaces preserved");
    }

    // dest can be omitted, or be a directory ending in '/': the object
    // basename becomes the local filename.
    WriteFile(map_path, R"(
[[files]]
key = "maps/simple map.vpk"
)");
    WriteFile(config_path, ConfigText());
    SetEnv("TEST_ACCESS_KEY", "x");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "dest may be omitted");
    if (config)
    {
        Check(config->files[0].destination.path ==
                  "left4dead2/addons/simple map.vpk",
              "omitted dest uses key basename");
        Check(!config->files[0].destination.renamed,
              "omitted dest is overwrite semantics");
    }

    WriteFile(map_path, R"(
[[files]]
key = "maps/dir map.vpk"
dest = "left4dead2/addons/"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "dest directory accepted");
    if (config)
    {
        Check(config->files[0].destination.path ==
                  "left4dead2/addons/dir map.vpk",
              "dest directory uses key basename");
        Check(!config->files[0].destination.renamed,
              "directory dest is overwrite semantics");
    }

    WriteFile(map_path, R"(
[[files]]
key = "maps/original.vpk"
dest = "left4dead2/addons/renamed.vpk"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "renamed dest accepted");
    if (config)
        Check(config->files[0].destination.renamed,
              "different basename is rename semantics");

    WriteFile(map_path, R"(
[[files]]
key = "maps/tuned.vpk"
chunk_size = 1048576
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "per-entry tuning rejected (single control source)");

    // A disabled historical entry may share a dest with the enabled one.
    WriteFile(map_path, R"(
[[files]]
key = "old.vpk"
dest = "addons/target.vpk"
sync = false

[[files]]
key = "new.vpk"
dest = "addons/target.vpk"
sync = true
)");
    WriteFile(config_path, ConfigText());
    SetEnv("TEST_ACCESS_KEY", "x");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "disabled duplicate dest is allowed");

    // Two enabled entries must not race for one target.
    WriteFile(map_path, R"(
[[files]]
key = "a.vpk"
dest = "addons/target.vpk"

[[files]]
key = "b.vpk"
dest = "addons/target.vpk"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "enabled duplicate dest is rejected");

    // The source key is the identity; it may not be repeated even when the
    // destinations differ.
    WriteFile(map_path, R"(
[[files]]
key = "same.vpk"
dest = "addons/a.vpk"

[[files]]
key = "same.vpk"
dest = "addons/b.vpk"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "duplicate enabled source key is rejected");

    // Multiple archives may share a directory; they are a target group.
    WriteFile(map_path, R"(
[[files]]
key = "a.tar.zst"
dest = "addons/shared/"
extract = "stream"

[[files]]
key = "b.tar.zst"
dest = "addons/shared/"
extract = "stream"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "shared archive dest is allowed");

    // A directory dest for a plain object key appends the basename and is a
    // file target, not a directory target. Prune/clean depend on this kind.
    WriteFile(map_path, R"(
[[files]]
key = "maps/foo.vpk"
dest = "left4dead2/addons/"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "object key with dir dest parses: " + error.Format());
    if (config)
    {
        Check(config->files[0].destination.kind ==
                  bucket_sync::DestinationKind::File,
              "object key with dir dest is a file target");
        Check(config->files[0].destination.path ==
                  "left4dead2/addons/foo.vpk",
              "object key basename is appended to dir dest");
    }

    // Directory targets may also be shared by a stream archive and an
    // unresolved URL part, or by two URL entries. Concrete filenames are
    // resolved later and JobBuilder still rejects collisions.
    WriteFile(map_path, R"(
[[files]]
key = "a.tar.zst"
dest = "addons/shared/"
extract = "stream"

[[files]]
url = "https://steamcommunity.com/sharedfiles/filedetails/?id=3830961032"
dest = "addons/shared/"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(),
          "archive and url may share a directory: " + error.Format());

    WriteFile(map_path, R"(
[[files]]
url = "https://steamcommunity.com/sharedfiles/filedetails/?id=3830961032"
dest = "addons/shared/"

[[files]]
url = "https://steamcommunity.com/sharedfiles/filedetails/?id=3830961033"
dest = "addons/shared/"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(),
          "two url entries may share a directory: " + error.Format());

    // Path traversal in dest is rejected.
    WriteFile(map_path, R"(
[[files]]
key = "a.vpk"
dest = "../escape.vpk"
)");
    WriteFile(config_path, ConfigText());
    SetEnv("TEST_ACCESS_KEY", "x");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "dest traversal rejected");

    // Archive extraction mode resolution.
    WriteFile(map_path, R"(
[[files]]
key = "packs/a.tar.zst"
dest = "addons/pack/"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "tar.zst extraction entry parses: " + error.Format());
    if (config)
    {
        Check(config->files[0].extract == bucket_sync::ExtractMode::Stream,
              "tar.zst auto resolves to stream");
        Check(config->files[0].destination.path == "addons/pack",
              "directory dest drops trailing slash");
        Check(!config->options.archive.into_subdir,
              "extract_into_subdir defaults to false");
        Check(config->options.archive.queue_bytes == 4u * 1024u * 1024u,
              "archive_queue_bytes default");
    }

    std::string subdir_config = ConfigText();
    subdir_config.insert(subdir_config.find("[storage]"),
                         "extract_into_subdir = true\n");
    WriteFile(config_path, subdir_config);
    WriteFile(map_path, R"(
[[files]]
key = "packs/a.tar.zst"
dest = "addons/pack/"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value() && config->options.archive.into_subdir,
          "extract_into_subdir parses");

    std::string after_config = ConfigText();
    after_config.insert(after_config.find("[storage]"), "extract = \"after\"\n");
    WriteFile(config_path, after_config);
    WriteFile(map_path, R"(
[[files]]
key = "packs/a.zst"
dest = "addons/pack/"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value() && config->files[0].extract ==
                                  bucket_sync::ExtractMode::After,
          "global extract=after overrides zstd default");

    WriteFile(config_path, ConfigText());
    WriteFile(map_path, R"(
[[files]]
key = "packs/a.zip"
dest = "addons/pack.zip"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value() && config->files[0].extract ==
                                  bucket_sync::ExtractMode::None,
          "zip is not auto-extracted");

    WriteFile(map_path, R"(
[[files]]
key = "packs/a.zip"
dest = "addons/pack.zip"
extract = "after"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "zip with extract=after is rejected");

    WriteFile(map_path, R"(
[[files]]
key = "packs/a.tar.zst"
dest = "addons/pack"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "extraction requires a directory dest");

    WriteFile(map_path, R"(
[[files]]
key = "packs/a.tar.zst"
dest = "addons/pack/"
extract = "none"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value() && config->files[0].extract ==
                                  bucket_sync::ExtractMode::None,
          "entry extract=none disables extraction");

    // Remote URL entries are parsed into Source::RemoteUrl; resolution is the
    // next layer's job.
    WriteFile(map_path, R"(
[[files]]
url = "https://www.gamemaps.com/details/36516"
dest = "addons/bayani.zip"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "gamemaps url parses: " + error.Format());
    if (config)
    {
        const auto *remote =
            std::get_if<bucket_sync::RemoteUrl>(&config->files[0].source);
        Check(remote != nullptr &&
                  remote->kind == bucket_sync::RemoteKind::Gamemaps,
              "gamemaps url source kind");
    }

    WriteFile(map_path, R"(
[[files]]
url = "https://steamcommunity.com/sharedfiles/filedetails/?id=3830961032"
dest = "left4dead2/addons/workshop/"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "steam url parses: " + error.Format());
    if (config)
    {
        const auto *remote =
            std::get_if<bucket_sync::RemoteUrl>(&config->files[0].source);
        Check(remote != nullptr &&
                  remote->kind == bucket_sync::RemoteKind::SteamWorkshop,
              "steam url source kind");
    }

    WriteFile(map_path, R"(
[[files]]
key = "packs/a.zst"
url = "https://www.gamemaps.com/details/36516"
dest = "addons/pack/"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "key and url are mutually exclusive");

    WriteFile(map_path, R"(
[[files]]
url = "https://example.com/details/1"
dest = "addons/a.zip"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "unsupported url host is rejected");

    // Remote accounts/endpoints: credentials are config-only, secrets are
    // expanded from the environment, and non-https bases are rejected.
    WriteFile(map_path, R"(
[[files]]
url = "https://steamcommunity.com/sharedfiles/filedetails/?id=3830961032"
dest = "left4dead2/addons/workshop/"
)");
    SetEnv("TEST_STEAM_KEY", "steam-key-value");
    SetEnv("TEST_GAMEMAPS_USER", "gm-user");
    WriteFile(config_path, R"(
[sync]
map = "left4dead2/addons/sync_map.toml"
remote_anonymous = false

[storage]
type = "webdav"
endpoint = "https://dav.example.com"
bucket = "assets"

[remote]
user_agent = "bucket-test/1.0"

[remote.steam]
api_base = "https://api.steampowered.com/"
details_api = "publishedfileservice"
degraded_fallback = "steamworkshopdownloader"
api_fallbacks = ["https://proxy1.example", "https://proxy1.example/", "https://proxy2.example"]
failover_after = 2
api_key = "${TEST_STEAM_KEY}"
username = "steam-user"

[remote.gamemaps]
base_url = "https://www.gamemaps.com/"
username = "${TEST_GAMEMAPS_USER}"
password = "gm-pass"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "remote config parses: " + error.Format());
    if (config)
    {
        Check(!config->remote.anonymous, "remote_anonymous parsed");
        Check(config->remote.steam.api_base == "https://api.steampowered.com",
              "steam base trailing slash trimmed");
        Check(config->remote.steam.api_key == "steam-key-value",
              "steam api key from environment");
        Check(config->remote.steam.api_fallbacks.size() == 2,
              "steam api fallbacks deduped/normalized");
        Check(config->remote.steam.failover_after == 2,
              "steam failover_after parsed");
        Check(config->remote.steam.details_api ==
                  bucket_sync::SteamDetailsApi::PublishedFileService,
              "steam details_api parsed");
        Check(config->remote.steam.degraded_swd,
              "steam degraded fallback parsed");
        Check(config->remote.steam.username == "steam-user",
              "steam username parsed");
        Check(config->remote.gamemaps.username == "gm-user",
              "gamemaps username from environment");
        Check(config->remote.gamemaps.password == "gm-pass",
              "gamemaps password parsed");
        Check(config->remote.user_agent == "bucket-test/1.0",
              "remote user agent parsed");
    }
    SetEnv("TEST_STEAM_KEY", nullptr);
    SetEnv("TEST_GAMEMAPS_USER", nullptr);

    WriteFile(config_path, R"(
[sync]
map = "left4dead2/addons/sync_map.toml"

[remote.steam]
api_base = "http://insecure.example.com"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "non-https remote base is rejected");

    WriteFile(config_path, R"(
[sync]
map = "left4dead2/addons/sync_map.toml"

[remote.steam]
api_fallbacks = ["http://insecure-proxy.example.com"]
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "non-https api fallback is rejected");

    WriteFile(config_path, R"(
[sync]
map = "left4dead2/addons/sync_map.toml"

[remote.steam]
details_api = "invalid"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(), "invalid details_api is rejected");

    WriteFile(config_path, R"(
[sync]
map = "left4dead2/addons/sync_map.toml"

[remote.steam]
details_api = "steamworkshopdownloader"
swd_endpoint = "https://swd.test/api/details/file"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "swd details provider parses");
    if (config)
    {
        Check(config->remote.steam.details_api ==
                  bucket_sync::SteamDetailsApi::SteamWorkshopDownloader,
              "swd details_api flag");
        Check(config->remote.steam.swd_endpoint ==
                  "https://swd.test/api/details/file",
              "swd endpoint parsed");
    }

    WriteFile(config_path, R"(
[sync]
map = "left4dead2/addons/sync_map.toml"

[remote.steam]
details_api = "legacy"
degraded_fallback = "steamworkshopdownloader"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(!config.has_value(),
          "degraded fallback requires publishedfileservice");

    // Generated templates are self-documenting and parseable.
    const std::filesystem::path gen_config = root / "generated.toml";
    const std::filesystem::path gen_map = root / "generated_map.toml";
    Check(bucket_sync::WriteDefaultConfig(gen_config, error), "write default config");
    Check(bucket_sync::WriteDefaultSyncMap(gen_map, error), "write default sync map");
    Check(!bucket_sync::WriteDefaultConfig(gen_config, error),
          "default config is not overwritten");
    Check(bucket_sync::WriteDefaultConfig(gen_config, error, true),
          "force reset overwrites config template");
    Check(bucket_sync::WriteDefaultSyncMap(gen_map, error, true),
          "force reset overwrites sync map template");

    if (g_failures != 0)
    {
        std::cerr << g_failures << " test(s) failed\n";
        return 1;
    }
    std::cout << "config tests passed\n";
    return 0;
}
