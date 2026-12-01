#include "bucket_sync/config.h"
#include "bucket_sync/url_codec.h"

#include <toml.hpp>

#include <algorithm>
#include <limits>
#include <set>
#include <cctype>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <system_error>

namespace bucket_sync
{
namespace
{

[[nodiscard]] bool IsHexSha256(std::string_view text)
{
    if (text.size() != 64)
        return false;
    return std::all_of(text.begin(), text.end(), [](unsigned char c) {
        return std::isxdigit(c) != 0;
    });
}

[[nodiscard]] bool HasParentEscape(const std::filesystem::path &relative)
{
    for (const auto &part : relative)
    {
        if (part == "..")
            return true;
    }
    return false;
}

[[nodiscard]] std::optional<toml::table> ParseFile(const std::filesystem::path &path,
                                                   ConfigError &error)
{
    toml::parse_result result = toml::parse_file(path.string());
    if (!result)
    {
        const toml::parse_error &parse_error = result.error();
        error.message = "file '" + path.string() + "': " +
                        std::string(parse_error.description());
        error.line = static_cast<int>(parse_error.source().begin.line);
        error.column = static_cast<int>(parse_error.source().begin.column);
        return std::nullopt;
    }
    return std::move(result).table();
}

[[nodiscard]] std::optional<std::string> ResolveString(const toml::table &table,
                                                       std::string_view key,
                                                       std::string_view env_name,
                                                       bool required,
                                                       std::string_view fallback,
                                                       ConfigError &error)
{
    if (auto value = table[std::string(key)].value<std::string>())
    {
        auto expanded = ExpandEnvironment(*value, error);
        if (!expanded)
            return std::nullopt;
        return expanded;
    }

    if (!env_name.empty())
    {
        if (const char *env_value = std::getenv(std::string(env_name).c_str()))
            return std::string(env_value);
    }

    if (!fallback.empty())
        return std::string(fallback);

    if (required)
    {
        error.message = "missing required key '" + std::string(key) + "'";
        error.line = 0;
        error.column = 0;
        return std::nullopt;
    }
    return std::string{};
}

[[nodiscard]] std::optional<std::uint64_t> ResolveUint(const toml::table &table,
                                                       std::string_view key,
                                                       std::string_view env_name,
                                                       std::uint64_t fallback,
                                                       ConfigError &error)
{
    if (auto value = table[std::string(key)].value<std::int64_t>())
    {
        if (*value < 0)
        {
            error.message = "key '" + std::string(key) + "' must be non-negative";
            return std::nullopt;
        }
        return static_cast<std::uint64_t>(*value);
    }

    if (!env_name.empty())
    {
        if (const char *env_value = std::getenv(std::string(env_name).c_str()))
        {
            std::istringstream stream(env_value);
            std::uint64_t parsed = 0;
            stream >> parsed;
            if (!stream.fail() && stream.eof())
                return parsed;
            error.message = "environment variable " + std::string(env_name) +
                            " is not a non-negative integer";
            return std::nullopt;
        }
    }

    return fallback;
}

[[nodiscard]] std::optional<bool> ResolveBool(const toml::table &table, std::string_view key,
                                              std::string_view env_name, bool fallback,
                                              ConfigError &error)
{
    if (auto value = table[std::string(key)].value<bool>())
        return *value;

    if (!env_name.empty())
    {
        if (const char *env_value = std::getenv(std::string(env_name).c_str()))
        {
            std::string lowered(env_value);
            std::transform(lowered.begin(), lowered.end(), lowered.begin(),
                           [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
            if (lowered == "1" || lowered == "true" || lowered == "yes" || lowered == "on")
                return true;
            if (lowered == "0" || lowered == "false" || lowered == "no" || lowered == "off")
                return false;
            error.message = "environment variable " + std::string(env_name) +
                            " is not a boolean (1/0/true/false)";
            return std::nullopt;
        }
    }

    return fallback;
}

} // namespace

std::string ConfigError::Format() const
{
    if (line > 0)
        return message + " (line " + std::to_string(line) + ", column " +
               std::to_string(column) + ")";
    return message;
}

std::optional<std::string> ExpandEnvironment(std::string_view input, ConfigError &error)
{
    std::string output;
    output.reserve(input.size());

    for (std::size_t i = 0; i < input.size();)
    {
        if (input[i] == '$' && i + 1 < input.size() && input[i + 1] == '{')
        {
            const std::size_t end = input.find('}', i + 2);
            if (end == std::string_view::npos)
            {
                error.message = "unterminated ${...} in value";
                return std::nullopt;
            }

            const std::string name(input.substr(i + 2, end - i - 2));
            if (name.empty())
            {
                error.message = "empty ${} in value";
                return std::nullopt;
            }

            const char *value = std::getenv(name.c_str());
            if (value == nullptr)
            {
                error.message = "environment variable " + name + " is not set";
                return std::nullopt;
            }

            output.append(value);
            i = end + 1;
            continue;
        }

        output.push_back(input[i]);
        ++i;
    }

    return output;
}

std::optional<SyncConfig> LoadConfig(const std::filesystem::path &path,
                                     const std::filesystem::path &game_root,
                                     ConfigError &error)
{
    if (game_root.is_relative())
    {
        error.message = "game root must be absolute";
        return std::nullopt;
    }

    auto table = ParseFile(path, error);
    if (!table)
        return std::nullopt;

    SyncConfig config;
    config.options.root = game_root;

    const toml::table *sync = (*table)["sync"].as_table();
    if (sync == nullptr)
    {
        error.message = "missing [sync] table";
        return std::nullopt;
    }

    auto map = ResolveString(*sync, "map", "BUCKET_SYNC_MAP", false,
                             "left4dead2/addons/sync_map.toml", error);
    if (!map)
        return std::nullopt;
    config.options.map = *map;

    auto key_encoding = ResolveString(*sync, "key_encoding", "BUCKET_SYNC_KEY_ENCODING",
                                      false, "raw", error);
    if (!key_encoding)
        return std::nullopt;
    if (*key_encoding != "url" && *key_encoding != "raw")
    {
        error.message = "[sync].key_encoding must be 'url' or 'raw'";
        return std::nullopt;
    }
    config.options.key_encoding = *key_encoding;

    auto filename_encoding = ResolveString(
        *sync, "filename_encoding", "BUCKET_SYNC_FILENAME_ENCODING", false, "url", error);
    if (!filename_encoding)
        return std::nullopt;
    if (*filename_encoding != "url" && *filename_encoding != "raw")
    {
        error.message = "[sync].filename_encoding must be 'url' or 'raw'";
        return std::nullopt;
    }
    config.options.filename_encoding = *filename_encoding;

    auto threads = ResolveUint(*sync, "threads", "BUCKET_SYNC_THREADS", 2, error);
    if (!threads)
        return std::nullopt;
    if (*threads == 0 || *threads > 64)
    {
        error.message = "[sync].threads must be between 1 and 64";
        return std::nullopt;
    }
    config.options.threads = static_cast<unsigned>(*threads);

    auto chunk = ResolveUint(*sync, "chunk_size", "BUCKET_SYNC_CHUNK_SIZE",
                             8u * 1024u * 1024u, error);
    if (!chunk || *chunk == 0)
    {
        if (!chunk)
            return std::nullopt;
        error.message = "[sync].chunk_size must be positive";
        return std::nullopt;
    }
    config.options.chunk_size = *chunk;

    auto buffer_chunks = ResolveUint(*sync, "buffer_chunks", "BUCKET_SYNC_BUFFER_CHUNKS", 8, error);
    if (!buffer_chunks || *buffer_chunks == 0 || *buffer_chunks > 64)
    {
        if (!buffer_chunks)
            return std::nullopt;
        error.message = "[sync].buffer_chunks must be between 1 and 64";
        return std::nullopt;
    }
    config.options.buffer_chunks = static_cast<unsigned>(*buffer_chunks);

    // 32-bit process: bound the fixed buffer pool explicitly. The downloader
    // allocates chunk_size * buffer_chunks up front and never grows it.
    constexpr std::uint64_t kMaxBufferBytes = 512ull * 1024ull * 1024ull;
    if (config.options.chunk_size > kMaxBufferBytes ||
        config.options.chunk_size >
            std::numeric_limits<std::size_t>::max() /
                config.options.buffer_chunks ||
        config.options.chunk_size * config.options.buffer_chunks >
            kMaxBufferBytes)
    {
        error.message =
            "[sync] chunk_size * buffer_chunks exceeds the 512 MiB 32-bit budget";
        return std::nullopt;
    }

    auto idle = ResolveUint(*sync, "idle_seconds", "BUCKET_SYNC_IDLE_SECONDS", 120, error);
    if (!idle)
        return std::nullopt;
    config.options.idle_seconds = static_cast<unsigned>(*idle);

    auto verify = ResolveBool(*sync, "verify_sha256", "BUCKET_SYNC_VERIFY_SHA256", true, error);
    if (!verify)
        return std::nullopt;
    config.options.verify_sha256 = *verify;

    auto retries = ResolveUint(*sync, "retries", "BUCKET_SYNC_RETRIES", 3, error);
    if (!retries || *retries > 10)
    {
        if (!retries)
            return std::nullopt;
        error.message = "[sync].retries must be between 0 and 10";
        return std::nullopt;
    }
    config.options.retries = static_cast<unsigned>(*retries);

    auto backoff = ResolveUint(*sync, "retry_backoff_ms", "BUCKET_SYNC_RETRY_BACKOFF_MS",
                               1000, error);
    if (!backoff)
        return std::nullopt;
    config.options.retry_backoff_ms = static_cast<unsigned>(*backoff);

    auto slow = ResolveUint(*sync, "slow_chunk_ms", "BUCKET_SYNC_SLOW_CHUNK_MS",
                            30000, error);
    if (!slow)
        return std::nullopt;
    config.options.slow_chunk_ms = static_cast<unsigned>(*slow);

    auto stall = ResolveUint(*sync, "stall_seconds", "BUCKET_SYNC_STALL_SECONDS", 120, error);
    if (!stall)
        return std::nullopt;
    config.options.stall_seconds = static_cast<unsigned>(*stall);

    if (const toml::table *storage = (*table)["storage"].as_table())
    {
        auto type = ResolveString(*storage, "type", "BUCKET_TYPE", false, "s3", error);
        if (!type)
            return std::nullopt;
        config.storage.type = *type;

        auto endpoint = ResolveString(*storage, "endpoint", "BUCKET_ENDPOINT", false, {}, error);
        if (!endpoint)
            return std::nullopt;
        config.storage.endpoint = *endpoint;

        auto region = ResolveString(*storage, "region", "BUCKET_REGION", false, {}, error);
        if (!region)
            return std::nullopt;
        config.storage.region = *region;

        auto bucket = ResolveString(*storage, "bucket", "BUCKET_NAME", false, {}, error);
        if (!bucket)
            return std::nullopt;
        config.storage.bucket = *bucket;

        auto access = ResolveString(*storage, "access_key", "BUCKET_ACCESS_KEY", false, {}, error);
        if (!access)
            return std::nullopt;
        if (!access->empty())
            config.storage.access_key = *access;

        auto secret = ResolveString(*storage, "secret_key", "BUCKET_SECRET_KEY", false, {}, error);
        if (!secret)
            return std::nullopt;
        if (!secret->empty())
            config.storage.secret_key = *secret;

        auto path_style = ResolveBool(*storage, "path_style", "BUCKET_PATH_STYLE", false, error);
        if (!path_style)
            return std::nullopt;
        config.storage.path_style = *path_style;

        auto timeout = ResolveUint(*storage, "timeout_seconds",
                                   "BUCKET_TIMEOUT_SECONDS", 120, error);
        if (!timeout)
            return std::nullopt;
        config.storage.timeout_seconds = *timeout;

        auto io_timeout = ResolveUint(*storage, "io_timeout_seconds",
                                      "BUCKET_IO_TIMEOUT_SECONDS", 60, error);
        if (!io_timeout)
            return std::nullopt;
        config.storage.io_timeout_seconds = *io_timeout;
    }

    const std::filesystem::path map_path = config.options.map.is_absolute()
                                               ? config.options.map
                                               : game_root / config.options.map;
    auto files = LoadSyncMap(map_path, error, config.options.key_encoding,
                             config.options.filename_encoding);
    if (!files)
        return std::nullopt;
    config.files = std::move(*files);
    return config;
}

std::optional<std::vector<SyncEntry>> LoadSyncMap(const std::filesystem::path &path,
                                                  ConfigError &error,
                                                  std::string_view key_encoding,
                                                  std::string_view filename_encoding)
{
    auto table = ParseFile(path, error);
    if (!table)
        return std::nullopt;

    const toml::array *files = (*table)["files"].as_array();
    if (files == nullptr)
    {
        error.message = "missing [[files]] array";
        return std::nullopt;
    }

    std::vector<SyncEntry> entries;
    entries.reserve(files->size());
    std::set<std::string> seen_keys;
    std::set<std::string> seen_dests;

    for (const auto &node : *files)
    {
        const toml::table *entry = node.as_table();
        if (entry == nullptr)
        {
            error.message = "each [[files]] entry must be a table";
            return std::nullopt;
        }

        auto key = (*entry)["key"].value<std::string>();
        if (!key || key->empty())
        {
            error.message = "[[files]].key is required (object key, not a URL)";
            return std::nullopt;
        }
        if (key->find("://") != std::string::npos)
        {
            error.message = "[[files]].key must be an object key, not a URL";
            return std::nullopt;
        }
        if (key_encoding == "url")
        {
            std::string decoded;
            std::string decode_error;
            if (!DecodeUrlKey(*key, decoded, decode_error))
            {
                error.message = "[[files]].key URL decode failed: " + decode_error;
                return std::nullopt;
            }
            *key = std::move(decoded);
        }

        auto dest = (*entry)["dest"].value<std::string>();
        bool dest_is_directory = false;
        if (!dest || dest->empty())
        {
            // The default is the addons directory; the object basename is the
            // local filename. No repeated "....vpk" in every entry.
            dest = "left4dead2/addons/";
            dest_is_directory = true;
        }
        else if (filename_encoding == "url")
        {
            std::string decoded;
            std::string decode_error;
            if (!DecodeUrlKey(*dest, decoded, decode_error))
            {
                error.message = "[[files]].dest URL decode failed: " + decode_error;
                return std::nullopt;
            }
            *dest = std::move(decoded);
        }
        if (!dest_is_directory)
        {
            const std::string &value = *dest;
            dest_is_directory = !value.empty() &&
                                (value.back() == '/' || value.back() == '\\');
        }

        std::filesystem::path relative(*dest);
        if (dest_is_directory)
        {
            const std::filesystem::path filename =
                std::filesystem::path(*key).filename();
            if (filename.empty())
            {
                error.message = "[[files]].key has no filename for dest directory";
                return std::nullopt;
            }
            relative /= filename;
        }
        if (relative.empty() || relative == "." || !relative.is_relative() ||
            HasParentEscape(relative))
        {
            error.message = "[[files]].dest must be a relative path inside root";
            return std::nullopt;
        }
        SyncEntry item;
        item.key = *key;
        item.dest = relative;
        item.renamed = relative.filename() != std::filesystem::path(*key).filename();

        if (auto sync = (*entry)["sync"].value<bool>())
            item.sync = *sync;

        // Only enabled entries race for a target. A disabled historical entry
        // sharing the same dest must not block the whole map.
        if (item.sync)
        {
            if (!seen_keys.insert(*key).second)
            {
                error.message = "duplicate enabled key in sync map: " + *key;
                return std::nullopt;
            }
            if (!seen_dests.insert(relative.lexically_normal().string()).second)
            {
                error.message = "duplicate enabled dest in sync map: " + *dest;
                return std::nullopt;
            }
        }

        if (auto sha = (*entry)["sha256"].value<std::string>())
        {
            if (!IsHexSha256(*sha))
            {
                error.message = "[[files]].sha256 must be 64 hex characters";
                return std::nullopt;
            }
            item.sha256 = *sha;
        }

        // Single control source: global [sync] in bucket_sync.toml. Reject
        // per-entry tuning instead of silently ignoring it.
        for (const char *name : {"chunk_size", "threads", "buffer_chunks", "retries"})
        {
            if ((*entry)[name])
            {
                error.message = std::string("[[files]].") + name +
                                " is not supported; tune [sync] in bucket_sync.toml";
                return std::nullopt;
            }
        }

        entries.push_back(std::move(item));
    }

    if (entries.empty())
    {
        error.message = "sync map contains no files";
        return std::nullopt;
    }

    return entries;
}

bool WriteDefaultConfig(const std::filesystem::path &path, ConfigError &error,
                        bool overwrite)
{
    std::error_code ec;
    if (!overwrite && std::filesystem::exists(path, ec))
    {
        error.message = "config already exists: " + path.string();
        return false;
    }

    std::ofstream out(path);
    if (!out)
    {
        error.message = "cannot write config: " + path.string();
        return false;
    }

    out << R"(# bucket_sync.toml —— 首次运行自动生成；显式值 > 环境变量 > 默认值
# 任意密钥都可以写成 "${ENV_NAME}"，由环境变量注入。

[sync]
# 根目录固定为 srcds 运行根目录（srcds_linux 所在目录，即 V社游戏根目录，
# 例如 /home/container；不是 left4dead2/ 也不是 addons/），不可配置。
# 同步清单（相对 V社游戏根目录，或绝对路径）；默认在 addons 下
map = "left4dead2/addons/sync_map.toml"
# 分片下载线程数
threads = 2
# 分片大小（字节）
chunk_size = 8388608
# 固定缓冲池的 chunk 数量（总内存 = chunk_size * buffer_chunks）
buffer_chunks = 8
# 无玩家持续多少秒后才自动同步
idle_seconds = 120
# 是否做 sha256 校验
verify_sha256 = true
# 单个分片失败后的重试次数与退避
retries = 3
retry_backoff_ms = 1000
# R2/慢速对象存储：只记录，不因此中断
slow_chunk_ms = 30000
stall_seconds = 120

[storage]
# s3 / webdav
type = "s3"
endpoint = "https://s3.example.com"
region = "us-east-1"
bucket = "l4d2-assets"
path_style = true
# 请求超时：慢速对象存储可适当加大；0 表示不加 timeout layer
timeout_seconds = 120
io_timeout_seconds = 60
access_key = "${BUCKET_ACCESS_KEY}"
secret_key = "${BUCKET_SECRET_KEY}"
)";
    return static_cast<bool>(out);
}

bool WriteDefaultSyncMap(const std::filesystem::path &path, ConfigError &error,
                         bool overwrite)
{
    std::error_code ec;
    if (!overwrite && std::filesystem::exists(path, ec))
    {
        error.message = "sync map already exists: " + path.string();
        return false;
    }

    std::ofstream out(path);
    if (!out)
    {
        error.message = "cannot write sync map: " + path.string();
        return false;
    }

    out << R"(# sync_map.toml —— 默认位于 left4dead2/addons/，由 [sync].map 指定
#
# 这是“桶内对象 -> 本地文件”的完整同步约定，不是只给地图用的。
# VPK、BSP、材质、配置、素材都可以走同一套规则；新增资源类型不需要改代码。
#
# ── 字段约定 ────────────────────────────────────────────────────────────
# key
#   桶内对象路径（raw）。空格/中文直接写；不要写成 http:// 或 s3:// URL。
#   OpenDAL 负责 HTTP 层的百分号转义，这里不做二次编码。
#
# dest
#   本地目标，相对于 srcds 运行根目录（srcds_linux 所在目录，即 V社游戏根目录，
#   例如 /home/container；不是 left4dead2/ 也不是 addons/）。
#   · 省略              -> left4dead2/addons/<key 的文件名>
#   · 目录（末尾 /）    -> 目录 + <key 的文件名>
#   · basename 与 key 相同 -> 覆盖语义：替换同名本地文件
#   · basename 与 key 不同 -> 重命名语义：写到新文件名
#   重命名不会自动删除旧文件；旧文件需要 sync prune 或手动清理。
#   dest 里的 %XX 默认按 URL 解码（filename_encoding = "url"）；
#   如果要字面量 %XX，在 bucket_sync.toml 设 filename_encoding = "raw"。
#
# sync
#   true（默认）下载；false 保留条目但跳过。适合临时停用，不必注释掉。
#
# sha256
#   可选。64 位十六进制；配置后下载完成会强校验，不匹配保留旧文件。
#
#
# ── 示例 ────────────────────────────────────────────────────────────────

# 1) 显式覆盖：最常见的 addon VPK
[[files]]
key = "maps/c1m1_hotel.vpk"
dest = "left4dead2/addons/c1m1_hotel.vpk"
sync = true
# sha256 = "..."   # 可选

# 2) 省略 dest：覆盖 left4dead2/addons/stu_campus_08.vpk
[[files]]
key = "maps/stu_campus_08.vpk"

# 3) 目录 dest：同样落到 addons，文件名取 key 的 basename
[[files]]
key = "maps/another_map.vpk"
dest = "left4dead2/addons/"

# 4) 重命名语义：key 与本地文件名不同
[[files]]
key = "maps/original_name.vpk"
dest = "left4dead2/addons/display_name.vpk"

# 5) 非地图资源：材质/配置也走同一套同步
[[files]]
key = "materials/models/example/example.vmt"
dest = "left4dead2/materials/models/example/example.vmt"
sync = false
)";
    return static_cast<bool>(out);
}

std::filesystem::path DefaultConfigPath(std::string_view fallback)
{
    if (const char *env_path = std::getenv("BUCKET_SYNC_CONFIG"))
        return std::filesystem::path(env_path);
    return std::filesystem::path(std::string(fallback));
}

} // namespace bucket_sync
