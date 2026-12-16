#include "bucket_sync/extension/config_store.h"
#include "bucket_sync/extension/runtime_paths.h"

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

class TempDir
{
public:
    TempDir()
    {
        std::filesystem::path base = std::filesystem::temp_directory_path();
        for (int attempt = 0; attempt < 100; ++attempt)
        {
            const std::filesystem::path candidate =
                base / ("bucket_sync_config_store_" +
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

} // namespace

int main()
{
    TempDir temp;
    const std::filesystem::path root = temp.Path();
    const std::filesystem::path config_path = root / "bucket_sync.toml";
    const std::filesystem::path map_path =
        root / "left4dead2/addons/sync_map.toml";
    std::filesystem::create_directories(map_path.parent_path());
    WriteFile(map_path, R"(
[[files]]
key = "maps/a.vpk"
dest = "addons/a.vpk"
)");
    WriteFile(config_path, R"(
[sync]
map = "left4dead2/addons/sync_map.toml"

[storage]
type = "webdav"
endpoint = "https://dav.example.com"
bucket = "assets"
access_key = "access"
secret_key = "secret"
)");

    const std::filesystem::path state_path =
        root / "left4dead2/addons/sourcemod/data/bucket_sync_state.json";
    const std::filesystem::path log_path =
        root / "left4dead2/addons/sourcemod/logs/bucket_sync.log";
    bucket_sync::ConfigStore store;
    const bucket_sync::RuntimePaths paths = bucket_sync::MakeRuntimePaths(
        root, config_path, state_path, log_path);
    Check(paths.Valid(), "runtime paths valid");
    Check(paths.manifest_dir == state_path.parent_path() /
                                     "bucket_sync_manifests",
          "manifest dir derived from state path");
    store.SetRuntimePaths(paths);

    bucket_sync::ConfigError error;
    Check(store.Load(error), "config store load: " + error.Format());
    const auto snapshot = store.Snapshot();
    Check(snapshot.has_value(), "snapshot exists");
    if (snapshot)
    {
        Check(snapshot->options.state_path == state_path,
              "snapshot receives runtime state path");
        Check(snapshot->options.root == root, "snapshot receives game root");
        Check(snapshot->files.size() == 1, "map entries loaded");
    }

    bucket_sync::ConfigStore unconfigured;
    bucket_sync::ConfigError missing_error;
    Check(!unconfigured.Load(missing_error),
          "unconfigured runtime paths must fail fast");
    Check(!unconfigured.Snapshot().has_value(),
          "failed load leaves no snapshot");

    if (g_failures != 0)
    {
        std::cerr << g_failures << " test(s) failed\n";
        return 1;
    }
    std::cout << "config store tests passed\n";
    return 0;
}
