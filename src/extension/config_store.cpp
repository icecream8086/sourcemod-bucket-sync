#include "bucket_sync/extension/config_store.h"

#include <utility>

namespace bucket_sync
{

void ConfigStore::SetRuntimePaths(RuntimePaths paths)
{
    std::lock_guard lock(mutex_);
    runtime_paths_ = std::move(paths);
}

bool ConfigStore::Load(ConfigError &error)
{
    RuntimePaths paths;
    {
        std::lock_guard lock(mutex_);
        paths = runtime_paths_;
    }

    if (!paths.Valid())
    {
        error.message = "runtime paths are incomplete";
        error.line = 0;
        error.column = 0;
        std::lock_guard lock(mutex_);
        config_.reset();
        return false;
    }

    auto loaded = LoadConfig(paths.config_file, paths.game_root, error);
    std::lock_guard lock(mutex_);
    if (!loaded)
    {
        config_.reset();
        return false;
    }
    loaded->options.state_path = std::move(paths.state_file);
    config_ = std::move(loaded);
    return true;
}

std::optional<SyncConfig> ConfigStore::Snapshot() const
{
    std::lock_guard lock(mutex_);
    return config_;
}

std::size_t ConfigStore::FileCount() const
{
    std::lock_guard lock(mutex_);
    return config_ ? config_->files.size() : 0;
}

unsigned ConfigStore::IdleSeconds() const
{
    std::lock_guard lock(mutex_);
    return config_ ? config_->options.idle_seconds : 120;
}

void ConfigStore::Reset()
{
    std::lock_guard lock(mutex_);
    config_.reset();
}

} // namespace bucket_sync
