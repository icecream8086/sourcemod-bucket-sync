#include "bucket_sync/extension/config_service.h"

#include <filesystem>

namespace bucket_sync
{

bool ConfigService::Load()
{
    ConfigError config_error;
    if (!store_.Load(config_error))
    {
        diagnostics_.Error(
            "config error (config=" + store_.ConfigPath().string() +
            " root=" + store_.GameRoot().string() + "): " +
            config_error.Format());
        return false;
    }
    return true;
}

bool ConfigService::Take(SyncConfig &out) const
{
    auto config = store_.Snapshot();
    if (!config)
        return false;
    out = *config;
    return true;
}

std::optional<std::size_t> ConfigService::FileIndex(std::string_view key) const
{
    auto config = store_.Snapshot();
    if (!config)
        return std::nullopt;
    for (std::size_t i = 0; i < config->files.size(); ++i)
    {
        const SyncEntry &entry = config->files[i];
        if (SourceName(entry.source) == key)
            return i;
        if (const std::string *object = ObjectKeyOf(entry.source))
        {
            if (std::filesystem::path(*object).filename() == key)
                return i;
        }
        if (entry.destination.path.string() == key ||
            entry.destination.path.filename() == key)
            return i;
    }
    return std::nullopt;
}

} // namespace bucket_sync
