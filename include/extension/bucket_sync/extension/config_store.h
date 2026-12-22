#pragma once

#include "bucket_sync/config.h"
#include "bucket_sync/extension/runtime_paths.h"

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
    void SetRuntimePaths(RuntimePaths paths);

    // Replaces the snapshot on success; on failure clears it.
    [[nodiscard]] bool Load(ConfigError &error);

    [[nodiscard]] std::optional<SyncConfig> Snapshot() const;
    [[nodiscard]] std::size_t FileCount() const;
    [[nodiscard]] unsigned IdleSeconds() const;
    void Reset();

    [[nodiscard]] const std::filesystem::path &ConfigPath() const
    {
        return runtime_paths_.config_file;
    }
    [[nodiscard]] const std::filesystem::path &GameRoot() const
    {
        return runtime_paths_.game_root;
    }

private:
    RuntimePaths runtime_paths_;
    mutable std::mutex mutex_;
    std::optional<SyncConfig> config_;
};

} // namespace bucket_sync
