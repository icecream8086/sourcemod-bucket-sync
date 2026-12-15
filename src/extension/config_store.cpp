#include "bucket_sync/extension/config_store.h"

#include <utility>

namespace bucket_sync
{

void ConfigStore::SetPaths(std::filesystem::path config_path,
                           std::filesystem::path game_root)
{
    std::lock_guard lock(mutex_);
    config_path_ = std::move(config_path);
    game_root_ = std::move(game_root);
}

void ConfigStore::SetStatePath(std::filesystem::path state_path)
{
    std::lock_guard lock(mutex_);
    state_path_ = std::move(state_path);
}

bool ConfigStore::Load(ConfigError &error)
{
    std::filesystem::path config_path;
    std::filesystem::path game_root;
    std::filesystem::path state_path;
    {
        std::lock_guard lock(mutex_);
        config_path = config_path_;
        game_root = game_root_;
        state_path = state_path_;
    }

    auto loaded = LoadConfig(config_path, game_root, error);
    std::lock_guard lock(mutex_);
    if (!loaded)
    {
        config_.reset();
        return false;
    }
    loaded->options.state_path = std::move(state_path);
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
