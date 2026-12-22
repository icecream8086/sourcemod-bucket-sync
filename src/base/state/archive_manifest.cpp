#include "bucket_sync/archive_manifest.h"

#include "fsync.h"
#include "bucket_sync/sha256.h"

#include <json.hpp>

#include <fstream>
#include <functional>
#include <optional>
#include <span>
#include <string_view>
#include <system_error>

namespace bucket_sync
{
namespace
{

std::optional<std::uint64_t> JsonSize(const nlohmann::json &object,
                                      const char *key)
{
    const auto it = object.find(key);
    if (it == object.end())
        return std::uint64_t{0};
    if (it->is_number_unsigned())
        return it->get<std::uint64_t>();
    if (it->is_number_integer())
    {
        const auto value = it->get<std::int64_t>();
        if (value < 0)
            return std::nullopt;
        return static_cast<std::uint64_t>(value);
    }
    return std::nullopt;
}

std::optional<StateStore::ArchiveEntry>
parse_entry(const nlohmann::json &value)
{
    if (!value.is_object() || !value.contains("files") ||
        !value["files"].is_object())
        return std::nullopt;
    StateStore::ArchiveEntry archive;
    archive.key = value.value("key", std::string());
    const auto archive_size = JsonSize(value, "size");
    if (!archive_size)
        return std::nullopt;
    archive.size = *archive_size;
    archive.identity = value.value("identity", std::string());
    archive.managed_files = value.value("managed_files", true);
    archive.target_generation = TargetGeneration(
        value.value("target_generation", std::string()));
    for (const auto &[relative, object] : value["files"].items())
    {
        if (!object.is_object())
            continue;
        StateStore::ArchiveFile record;
        const auto file_size = JsonSize(object, "size");
        if (!file_size)
            continue;
        record.size = *file_size;
        record.sha256 = object.value("sha256", std::string());
        record.directory = object.value("directory", false);
        if (!record.directory && record.sha256.size() != 64)
            continue;
        archive.files[relative] = std::move(record);
    }
    if (archive.key.empty() || archive.size == 0)
        return std::nullopt;
    return archive;
}

bool parse_file(const std::filesystem::path &path,
                std::filesystem::path &target,
                StateStore::ArchiveEntries &entries, std::string &error)
{
    std::ifstream in(path);
    if (!in)
    {
        error = "cannot read archive manifest: " + path.string();
        return false;
    }
    try
    {
        nlohmann::json json;
        in >> json;
        if (!json.is_object() || json.value("version", 0) != 1 ||
            !json.contains("target") || !json.contains("entries") ||
            !json["entries"].is_object())
        {
            error = "invalid archive manifest: " + path.string();
            return false;
        }
        target = json["target"].get<std::string>();
        for (const auto &[key, value] : json["entries"].items())
        {
            if (auto entry = parse_entry(value))
                entries[key] = std::move(*entry);
        }
        return true;
    }
    catch (const std::exception &ex)
    {
        error = "invalid archive manifest JSON: " + std::string(ex.what());
        return false;
    }
}

nlohmann::json serialize(const std::filesystem::path &target,
                         const StateStore::ArchiveEntries &entries)
{
    nlohmann::json json;
    json["version"] = 1;
    json["target"] = target.generic_string();
    json["entries"] = nlohmann::json::object();
    for (const auto &[key, archive] : entries)
    {
        nlohmann::json objects = nlohmann::json::object();
        for (const auto &[relative, object] : archive.files)
            objects[relative] = {{"size", object.size},
                                 {"sha256", object.sha256},
                                 {"directory", object.directory}};
        json["entries"][key] = {{"key", archive.key},
                                {"size", archive.size},
                                {"identity", archive.identity},
                                {"managed_files", archive.managed_files},
                                {"target_generation",
                                 archive.target_generation.value},
                                {"files", std::move(objects)}};
    }
    return json;
}

} // namespace

std::filesystem::path
ArchiveManifestDirectory(const std::filesystem::path &state_path)
{
    if (state_path.empty())
        return {};
    return state_path.parent_path() / "bucket_sync_manifests";
}

StateStore::ArchiveEntry MakeArchiveManifestEntry(
    std::string key, std::uint64_t size, std::string identity,
    std::map<std::string, StateStore::ArchiveFile> files)
{
    StateStore::ArchiveEntry record;
    record.key = std::move(key);
    record.size = size;
    record.identity = std::move(identity);
    record.managed_files = true;
    record.files = std::move(files);
    return record;
}

TargetGeneration AssignArchiveGeneration(StateStore::ArchiveEntries &entries)
{
    const TargetGeneration generation = ArchiveGenerationFor(entries);
    for (auto &[key, archive] : entries)
    {
        (void)key;
        archive.target_generation = generation;
    }
    return generation;
}

TargetGeneration ArchiveGenerationFor(const StateStore::ArchiveEntries &entries)
{
    Sha256 hash;
    auto update = [&](std::string_view value) {
        hash.Update(std::as_bytes(std::span(value)));
    };
    for (const auto &[key, archive] : entries)
    {
        update(key);
        update("\0");
        update(archive.identity);
        update("\0");
        update(std::to_string(archive.size));
        update("\0");
        for (const auto &[relative, file] : archive.files)
        {
            update(relative);
            update(file.directory ? "D" : "F");
            update(std::to_string(file.size));
            update(file.sha256);
            update("\0");
        }
    }
    return TargetGeneration(Sha256::Hex(hash.Final()));
}

bool WriteArchiveGenerationMarker(const std::filesystem::path &target,
                                  std::string_view generation,
                                  std::string &error)
{
    std::error_code ec;
    std::filesystem::create_directories(target, ec);
    if (ec)
    {
        error = "cannot create target for generation marker: " + ec.message();
        return false;
    }
    const std::filesystem::path marker = target / kArchiveGenerationFileName;
    std::ofstream out(marker, std::ios::binary | std::ios::trunc);
    if (!out)
    {
        error = "cannot write target generation marker: " + marker.string();
        return false;
    }
    out << generation << '\n';
    out.close();
    if (!out)
    {
        error = "cannot flush target generation marker: " + marker.string();
        return false;
    }
    Result<void> synced = FsyncFile(marker);
    if (!synced)
    {
        error = synced.error().message;
        return false;
    }
    return true;
}

bool ReadArchiveGenerationMarker(const std::filesystem::path &target,
                                 TargetGeneration &generation,
                                 std::string &error)
{
    const std::filesystem::path marker = target / kArchiveGenerationFileName;
    std::ifstream in(marker, std::ios::binary);
    if (!in)
    {
        error = "missing target generation marker: " + marker.string();
        return false;
    }
    std::string value;
    std::getline(in, value);
    if (value.empty())
    {
        error = "empty target generation marker: " + marker.string();
        return false;
    }
    generation = TargetGeneration(std::move(value));
    return true;
}

std::filesystem::path ArchiveManifestStore::path_for(
    const std::filesystem::path &target) const
{
    const std::string name = target.lexically_normal().generic_string();
    // Stable across processes and libstdc++ upgrades, unlike std::hash.
    std::uint64_t hash = 1469598103934665603ull;
    for (const char raw : name)
    {
        const auto byte = static_cast<unsigned char>(raw);
        hash ^= byte;
        hash *= 1099511628211ull;
    }
    return directory_ / (std::to_string(hash) + ".json");
}

bool ArchiveManifestStore::Load(const std::filesystem::path &target,
                                Entries &entries, std::string &error) const
{
    if (!HasPath())
    {
        entries.clear();
        return true;
    }
    const std::filesystem::path path = path_for(target);
    std::error_code ec;
    if (!std::filesystem::exists(path, ec))
    {
        entries.clear();
        return true;
    }
    std::filesystem::path stored_target;
    Entries parsed;
    if (!parse_file(path, stored_target, parsed, error))
    {
        entries.clear();
        return false;
    }
    if (stored_target.lexically_normal() != target.lexically_normal())
    {
        error = "archive manifest target mismatch: " + path.string();
        entries.clear();
        return false;
    }
    entries = std::move(parsed);
    return true;
}

bool ArchiveManifestStore::WriteTemp(const std::filesystem::path &target,
                                     const Entries &entries,
                                     std::filesystem::path &temp,
                                     std::string &error) const
{
    if (!HasPath())
    {
        temp.clear();
        return true;
    }
    std::error_code ec;
    std::filesystem::create_directories(directory_, ec);
    if (ec)
    {
        error = "cannot create archive manifest directory: " + ec.message();
        return false;
    }
    temp = std::filesystem::path(path_for(target).string() + ".tmp");
    {
        std::ofstream out(temp, std::ios::trunc);
        if (!out)
        {
            error = "cannot write archive manifest: " + temp.string();
            return false;
        }
        out << serialize(target, entries).dump(2) << '\n';
        if (!out)
        {
            error = "cannot flush archive manifest: " + temp.string();
            return false;
        }
    }
    Result<void> synced = FsyncFile(temp);
    if (!synced)
    {
        error = synced.error().message;
        return false;
    }
    return true;
}

bool ArchiveManifestStore::Commit(const std::filesystem::path &temp,
                                  const std::filesystem::path &target,
                                  std::string &error) const
{
    if (temp.empty())
        return true;
    std::error_code ec;
    std::filesystem::rename(temp, path_for(target), ec);
    if (ec)
    {
        error = "cannot commit archive manifest: " + ec.message();
        return false;
    }
    Result<void> synced = FsyncDirectory(path_for(target));
    if (!synced)
    {
        error = synced.error().message;
        return false;
    }
    return true;
}

bool ArchiveManifestStore::Remove(const std::filesystem::path &target,
                                  const ArchiveKey &key, std::string &error)
{
    Entries entries;
    if (!Load(target, entries, error))
        return false;
    if (entries.erase(key.value) == 0)
        return true;
    if (entries.empty())
    {
        std::error_code ec;
        std::filesystem::remove(path_for(target), ec);
        if (ec)
        {
            error = "cannot remove archive manifest: " + ec.message();
            return false;
        }
        return true;
    }
    std::filesystem::path temp;
    if (!WriteTemp(target, entries, temp, error))
        return false;
    return Commit(temp, target, error);
}

bool ArchiveManifestStore::Scan(std::vector<Record> &records,
                                std::string &error) const
{
    if (!HasPath())
    {
        records.clear();
        return true;
    }
    std::error_code ec;
    if (!std::filesystem::is_directory(directory_, ec))
    {
        records.clear();
        return true;
    }
    std::vector<Record> found;
    for (const auto &entry :
         std::filesystem::directory_iterator(directory_, ec))
    {
        if (ec)
        {
            error = "cannot scan archive manifests: " + ec.message();
            return false;
        }
        if (!entry.is_regular_file(ec) || entry.path().extension() != ".json")
            continue;
        Record record;
        if (!parse_file(entry.path(), record.target, record.entries, error))
            return false;
        found.push_back(std::move(record));
    }
    if (ec)
    {
        error = "cannot scan archive manifests: " + ec.message();
        return false;
    }
    records = std::move(found);
    return true;
}

} // namespace bucket_sync
