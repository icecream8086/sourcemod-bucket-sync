#pragma once

#include "bucket_sync/config.h"

#include <filesystem>
#include <mutex>
#include <optional>
#include <string>

namespace bucket_sync
{

// Thread-safe parsed-config snapshot. The extension never holds config_mutex_
// or a SyncConfig field directly.
class ConfigStore
{
public:
    void SetPaths(std::filesystem::path config_path,
                  std::filesystem::path game_root);
    void SetStatePath(std::filesystem::path state_path);

    // Replaces the snapshot on success; on failure clears it.
    [[nodiscard]] bool Load(ConfigError &error);

    [[nodiscard]] std::optional<SyncConfig> Snapshot() const;
    [[nodiscard]] std::size_t FileCount() const;
    [[nodiscard]] unsigned IdleSeconds() const;
    void Reset();

    [[nodiscard]] const std::filesystem::path &ConfigPath() const
    {
        return config_path_;
    }
    [[nodiscard]] const std::filesystem::path &GameRoot() const
    {
        return game_root_;
    }

private:
    std::filesystem::path config_path_;
    std::filesystem::path game_root_;
    std::filesystem::path state_path_;
    mutable std::mutex mutex_;
    std::optional<SyncConfig> config_;
};

} // namespace bucket_sync
