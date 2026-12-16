#pragma once

#include <filesystem>
#include <utility>

namespace bucket_sync
{

// Runtime-only paths built by the extension host. They are not parsed from
// bucket_sync.toml and must be complete before the first config snapshot.
struct RuntimePaths
{
    std::filesystem::path game_root;
    std::filesystem::path config_file;
    std::filesystem::path state_file;
    std::filesystem::path manifest_dir;
    std::filesystem::path log_file;

    [[nodiscard]] bool Valid() const noexcept
    {
        return !game_root.empty() && !config_file.empty() &&
               !state_file.empty() && !manifest_dir.empty() &&
               !log_file.empty();
    }
};

[[nodiscard]] inline RuntimePaths MakeRuntimePaths(
    std::filesystem::path game_root, std::filesystem::path config_file,
    std::filesystem::path state_file, std::filesystem::path log_file)
{
    RuntimePaths paths;
    paths.manifest_dir =
        state_file.empty() ? std::filesystem::path{}
                           : state_file.parent_path() / "bucket_sync_manifests";
    paths.game_root = std::move(game_root);
    paths.config_file = std::move(config_file);
    paths.state_file = std::move(state_file);
    paths.log_file = std::move(log_file);
    return paths;
}

} // namespace bucket_sync
