#pragma once

#include <filesystem>
#include <string>
#include <string_view>
#include <utility>

namespace bucket_sync
{

// Lightweight boundary newtypes. They prevent path/key/generation strings from
// being passed across module boundaries in the wrong role while keeping the
// existing filesystem/JSON internals unchanged through explicit accessors.
struct TargetPath
{
    std::filesystem::path value;

    TargetPath() = default;
    explicit TargetPath(std::filesystem::path path)
        : value(std::move(path))
    {
    }

    [[nodiscard]] const std::filesystem::path &Path() const noexcept
    {
        return value;
    }
    [[nodiscard]] std::string String() const { return value.string(); }
    [[nodiscard]] operator const std::filesystem::path &() const noexcept
    {
        return value;
    }
};

struct StateKey
{
    std::string value;

    StateKey() = default;
    explicit StateKey(std::string key) : value(std::move(key)) {}

    [[nodiscard]] std::string_view View() const noexcept { return value; }
    [[nodiscard]] operator const std::string &() const noexcept
    {
        return value;
    }
};

struct ArchiveKey
{
    std::string value;

    ArchiveKey() = default;
    explicit ArchiveKey(std::string key) : value(std::move(key)) {}

    [[nodiscard]] std::string_view View() const noexcept { return value; }
    [[nodiscard]] operator const std::string &() const noexcept
    {
        return value;
    }
};

struct TargetGeneration
{
    std::string value;

    TargetGeneration() = default;
    explicit TargetGeneration(std::string generation)
        : value(std::move(generation))
    {
    }

    [[nodiscard]] std::string_view View() const noexcept { return value; }
    [[nodiscard]] bool Empty() const noexcept { return value.empty(); }
    [[nodiscard]] operator const std::string &() const noexcept
    {
        return value;
    }
    [[nodiscard]] operator std::string_view() const noexcept
    {
        return value;
    }
    friend bool operator==(const TargetGeneration &left,
                           const TargetGeneration &right) noexcept
    {
        return left.value == right.value;
    }
};

} // namespace bucket_sync
