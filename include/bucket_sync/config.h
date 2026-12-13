#pragma once

#include "bucket_sync/config/model.h"

#include <filesystem>
#include <optional>
#include <string>
#include <string_view>

namespace bucket_sync
{

struct ConfigError
{
    std::string message;
    int line = 0;
    int column = 0;

    [[nodiscard]] std::string Format() const;
};

// Loads the main config (TOML) and the sync map it points at. Environment
// variables are consulted only when the TOML value is absent; an explicit
// TOML value wins. "${VAR}" inside values is expanded.
// game_root is the fixed V社 game root (srcds directory). The sync map path is
// resolved relative to it, so the default "left4dead2/addons/sync_map.toml"
// lives under addons.
[[nodiscard]] std::optional<SyncConfig> LoadConfig(const std::filesystem::path &path,
                                                   const std::filesystem::path &game_root,
                                                   ConfigError &error);

// Reads the sync map (TOML with [[files]] entries) and validates destinations
// against root (relative, no '..' escape).
[[nodiscard]] std::optional<std::vector<SyncEntry>> LoadSyncMap(
    const std::filesystem::path &path, ConfigError &error,
    std::string_view key_encoding = "raw",
    std::string_view filename_encoding = "url",
    ExtractMode default_extract = ExtractMode::Auto);

// Single-pass ${VAR} expansion. Missing variables are an error.
[[nodiscard]] std::optional<std::string> ExpandEnvironment(std::string_view input,
                                                           ConfigError &error);

// Writes self-documenting templates; never overwrites an existing file.
[[nodiscard]] bool WriteDefaultConfig(const std::filesystem::path &path, ConfigError &error,
                                      bool overwrite = false);
[[nodiscard]] bool WriteDefaultSyncMap(const std::filesystem::path &path, ConfigError &error,
                                       bool overwrite = false);

// Config path from BUCKET_SYNC_CONFIG, else the given fallback.
[[nodiscard]] std::filesystem::path DefaultConfigPath(std::string_view fallback);

} // namespace bucket_sync
