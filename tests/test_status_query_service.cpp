#include "bucket_sync/extension/status_query_service.h"

#include "bucket_sync/progress.h"
#include "bucket_sync/extension/runtime_paths.h"

#include <filesystem>
#include <fstream>
#include <iostream>

namespace
{

class TempDir
{
public:
    TempDir()
    {
        const auto base = std::filesystem::temp_directory_path();
        for (int attempt = 0; attempt < 100; ++attempt)
        {
            const auto candidate =
                base / ("bucket_sync_status_query_" + std::to_string(attempt));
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
    const auto root = temp.Path();
    const auto config_path = root / "bucket_sync.toml";
    const auto map_path = root / "left4dead2/addons/sync_map.toml";
    std::filesystem::create_directories(map_path.parent_path());
    WriteFile(map_path, R"(
[[files]]
key = "maps/disabled.vpk"
dest = "left4dead2/addons/disabled.vpk"
sync = false

[[files]]
key = "maps/enabled.vpk"
dest = "left4dead2/addons/enabled.vpk"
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

    bucket_sync::ConfigStore store;
    store.SetRuntimePaths(bucket_sync::MakeRuntimePaths(
        root, config_path,
        root / "left4dead2/addons/sourcemod/data/bucket_sync_state.json",
        root / "left4dead2/addons/sourcemod/logs/bucket_sync.log"));
    bucket_sync::ConfigError error;
    if (!store.Load(error))
    {
        std::cerr << "FAIL: load config: " << error.Format() << '\n';
        return 1;
    }

    bucket_sync::ProgressTracker progress;
    bucket_sync::StatusQueryService status(store, progress);
    progress.Begin(200, 2);
    // Job index 0 belongs to the second configured entry because index 0 is
    // disabled. The status view must use the job's captured display key.
    progress.FileStarted(0, 100, "maps/enabled.vpk");
    progress.AddBytes(40);
    const bucket_sync::StatusViewModel view = status.Status();
    if (view.current_key != "maps/enabled.vpk" ||
        view.progress.current_file_bytes_total != 100 ||
        view.progress.current_file_bytes_done != 40)
    {
        std::cerr << "FAIL: current job key/bytes mismatch: "
                  << view.current_key << '\n';
        return 1;
    }

    progress.Begin(100, 1);
    if (!status.Status().current_key.empty())
    {
        std::cerr << "FAIL: completed run leaked previous current key\n";
        return 1;
    }

    std::cout << "status query service tests passed\n";
    return 0;
}
