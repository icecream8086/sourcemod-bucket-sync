#pragma once

#include "bucket_sync/extension/config_store.h"
#include "bucket_sync/extension/diagnostics.h"

#include <cstddef>
#include <optional>
#include <string_view>

namespace bucket_sync
{

// Application boundary for configuration commands and read-only queries.
// SourceMod adapters do not need to know how ConfigError is formatted or how
// the parsed snapshot is stored.
class ConfigService
{
public:
    ConfigService(ConfigStore &store, Diagnostics &diagnostics)
        : store_(store), diagnostics_(diagnostics)
    {
    }

    [[nodiscard]] bool Load();
    [[nodiscard]] bool Take(SyncConfig &out) const;
    [[nodiscard]] std::optional<std::size_t>
    FileIndex(std::string_view key) const;

    [[nodiscard]] ConfigStore &Store() noexcept { return store_; }
    [[nodiscard]] const ConfigStore &Store() const noexcept { return store_; }

private:
    ConfigStore &store_;
    Diagnostics &diagnostics_;
};

} // namespace bucket_sync
