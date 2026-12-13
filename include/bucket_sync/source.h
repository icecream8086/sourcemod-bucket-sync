#pragma once

#include <string>
#include <variant>

namespace bucket_sync
{

// Remote sources are resolved by the extension (Network layer), never by the
// SourcePawn plugin.
enum class RemoteKind
{
    Gamemaps,
    SteamWorkshop,
};

struct ObjectKey
{
    std::string value;
};

struct RemoteUrl
{
    std::string value;
    RemoteKind kind = RemoteKind::Gamemaps;
};

// A sync entry points either at an object-storage key or at a remote page.
// The downloader dispatches on this variant instead of overloading `key`.
using Source = std::variant<ObjectKey, RemoteUrl>;

[[nodiscard]] inline bool IsObjectKey(const Source &source) noexcept
{
    return std::holds_alternative<ObjectKey>(source);
}

[[nodiscard]] inline const std::string *ObjectKeyOf(const Source &source) noexcept
{
    const auto *key = std::get_if<ObjectKey>(&source);
    return key ? &key->value : nullptr;
}

[[nodiscard]] inline std::string SourceName(const Source &source)
{
    if (const auto *key = std::get_if<ObjectKey>(&source))
        return key->value;
    return std::get<RemoteUrl>(source).value;
}

} // namespace bucket_sync
