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
        Check(config->options.threads == 3, "threads from TOML");
        Check(config->options.chunk_size == 1048576, "chunk_size from TOML");
        Check(config->options.idle_seconds == 7, "idle_seconds from TOML");
        Check(!config->options.verify_sha256, "verify_sha256 from TOML");
        Check(config->storage.type == "webdav", "storage type");
        Check(config->storage.access_key == "from-env", "access_key from environment");
        Check(config->storage.secret_key == "explicit-secret",
              "explicit secret wins over environment");
        Check(config->files.size() == 2, "two sync entries");
        Check(!config->files[1].sync, "sync=false parsed");
        Check(config->files[0].dest == "addons/a.vpk", "relative destination kept");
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
        Check(config->files[0].key == "maps/map%20Monte%20Grande%20City2.vpk",
              "object key stays raw");
        Check(config->files[0].dest ==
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
        Check(config->files[0].key == "maps/map_Monte Grande City2.vpk",
              "key spaces preserved");
        Check(config->files[0].dest ==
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
        Check(config->files[0].dest ==
                  "left4dead2/addons/simple map.vpk",
              "omitted dest uses key basename");
        Check(!config->files[0].renamed, "omitted dest is overwrite semantics");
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
        Check(config->files[0].dest ==
                  "left4dead2/addons/dir map.vpk",
              "dest directory uses key basename");
        Check(!config->files[0].renamed, "directory dest is overwrite semantics");
    }

    WriteFile(map_path, R"(
[[files]]
key = "maps/original.vpk"
dest = "left4dead2/addons/renamed.vpk"
)");
    config = bucket_sync::LoadConfig(config_path, root, error);
    Check(config.has_value(), "renamed dest accepted");
    if (config)
        Check(config->files[0].renamed, "different basename is rename semantics");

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
