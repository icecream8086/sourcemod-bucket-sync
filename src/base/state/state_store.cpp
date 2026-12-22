#include "bucket_sync/state_store.h"
#include "fsync.h"

#include <json.hpp>

#include <fstream>
#include <optional>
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

} // namespace

Result<void> StateStore::Load()
{
    files_.clear();
    if (path_.empty())
        return {};
    std::error_code ec;
    if (!std::filesystem::exists(path_, ec))
        return {};

    std::ifstream in(path_);
    if (!in)
        return Fail(ErrorKind::Io,
                    "cannot read state: " + path_.string());
    try
    {
        nlohmann::json json;
        in >> json;
        if (!json.is_object() || (json.value("version", 0) != 1 &&
                                  json.value("version", 0) != 2) ||
            !json.contains("files") || !json["files"].is_object())
            return Fail(ErrorKind::InvalidArgument,
                        "invalid state format: " + path_.string());
        for (const auto &[dest, value] : json["files"].items())
        {
            if (!value.is_object())
                continue;
            Entry entry;
            entry.key = value.value("key", std::string());
            const auto size = JsonSize(value, "size");
            if (!size)
                continue;
            entry.size = *size;
            entry.sha256 = value.value("sha256", std::string());
            if (!entry.key.empty() && entry.size > 0 && entry.sha256.size() == 64)
                files_[dest] = std::move(entry);
        }

        if (json.contains("archives") && json["archives"].is_object())
        {
            auto parse_entry = [](const nlohmann::json &value)
                -> std::optional<ArchiveEntry> {
                if (!value.is_object() || !value.contains("files") ||
                    !value["files"].is_object())
                    return std::nullopt;
                ArchiveEntry archive;
                archive.key = value.value("key", std::string());
                const auto archive_size = JsonSize(value, "size");
                if (!archive_size)
                    return std::nullopt;
                archive.size = *archive_size;
                archive.identity = value.value("identity", std::string());
                archive.managed_files =
                    value.value("managed_files", false);
                archive.target_generation = TargetGeneration(
                    value.value("target_generation", std::string()));
                for (const auto &[relative, file] : value["files"].items())
                {
                    if (!file.is_object())
                        continue;
                    ArchiveFile record;
                    const auto file_size = JsonSize(file, "size");
                    if (!file_size)
                        continue;
                    record.size = *file_size;
                    record.sha256 = file.value("sha256", std::string());
                    record.directory = file.value("directory", false);
                    if (record.directory)
                    {
                        archive.files[relative] = std::move(record);
                        continue;
                    }
                    if (record.sha256.size() != 64)
                        continue;
                    archive.files[relative] = std::move(record);
                }
                if (archive.key.empty() || archive.size == 0)
                    return std::nullopt;
                return archive;
            };
            for (const auto &[dest, value] : json["archives"].items())
            {
                if (!value.is_object())
                    continue;
                // v1: target -> one entry (entry has "key"/"files").
                // v2: target -> key -> entry.
                if (value.contains("key") && value["key"].is_string())
                {
                    if (auto archive = parse_entry(value))
                        archives_[dest][archive->key] = std::move(*archive);
                    continue;
                }
                ArchiveEntries entries;
                for (const auto &[key, entry] : value.items())
                {
                    if (auto archive = parse_entry(entry))
                        entries[key] = std::move(*archive);
                }
                if (!entries.empty())
                    archives_[dest] = std::move(entries);
            }
        }
        return {};
    }
    catch (const std::exception &ex)
    {
        return Fail(ErrorKind::InvalidArgument,
                    "invalid state JSON: " + std::string(ex.what()));
    }
}

Result<void> StateStore::Save() const
{
    if (path_.empty())
        return {};
    nlohmann::json json;
    json["version"] = 2;
    json["files"] = nlohmann::json::object();
    for (const auto &[dest, entry] : files_)
    {
        json["files"][dest] = {{"key", entry.key},
                               {"size", entry.size},
                               {"sha256", entry.sha256}};
    }
    json["archives"] = nlohmann::json::object();
    for (const auto &[dest, entries] : archives_)
    {
        nlohmann::json target = nlohmann::json::object();
        for (const auto &[key, archive] : entries)
        {
            nlohmann::json files = nlohmann::json::object();
            for (const auto &[relative, record] : archive.files)
                files[relative] = {{"size", record.size},
                                   {"sha256", record.sha256},
                                   {"directory", record.directory}};
            target[key] = {{"key", archive.key},
                           {"size", archive.size},
                           {"identity", archive.identity},
                           {"managed_files", archive.managed_files},
                           {"target_generation", archive.target_generation.value},
                           {"files", std::move(files)}};
        }
        json["archives"][dest] = std::move(target);
    }

    const std::filesystem::path temp = path_.string() + ".tmp";
    {
        std::ofstream out(temp, std::ios::trunc);
        if (!out)
            return Fail(ErrorKind::Io,
                        "cannot write state: " + temp.string());
        out << json.dump(2) << '\n';
        if (!out)
            return Fail(ErrorKind::Io,
                        "cannot flush state: " + temp.string());
    }
    std::error_code ec;
    Result<void> synced = FsyncFile(temp);
    if (!synced)
        return Fail(synced.error());
    std::filesystem::rename(temp, path_, ec);
    if (ec)
        return Fail(ErrorKind::Io,
                    "cannot replace state: " + ec.message());
    synced = FsyncDirectory(path_);
    if (!synced)
        return Fail(synced.error());
    return {};
}

bool StateStore::Match(const std::string &dest, const std::string &key,
                       std::uint64_t size, const std::string &sha256) const
{
    const auto it = files_.find(dest);
    return it != files_.end() && it->second.key == key &&
           it->second.size == size && it->second.sha256 == sha256;
}

bool StateStore::MatchOrMigrate(const std::string &dest,
                                const std::string &key, std::uint64_t size,
                                const std::string &sha256, bool *migrated)
{
    auto it = files_.find(dest);
    if (it == files_.end())
        return false;
    if (it->second.key == key && it->second.size == size &&
        it->second.sha256 == sha256)
        return true;
    // Same target content, different identity spelling: migrate the record.
    if (it->second.size == size && it->second.sha256 == sha256)
    {
        it->second.key = key;
        if (migrated != nullptr)
            *migrated = true;
        return true;
    }
    return false;
}


void StateStore::Update(const std::string &dest, const std::string &key,
                        std::uint64_t size, const std::string &sha256)
{
    files_[dest] = Entry{key, size, sha256};
}

void StateStore::Erase(const std::string &dest)
{
    files_.erase(dest);
}

const StateStore::ArchiveEntry *
StateStore::FindArchive(const std::string &dest, const std::string &key) const
{
    const auto target = archives_.find(dest);
    if (target == archives_.end())
        return nullptr;
    const auto entry = target->second.find(key);
    return entry == target->second.end() ? nullptr : &entry->second;
}

const StateStore::ArchiveEntries *
StateStore::FindArchives(const std::string &dest) const
{
    const auto it = archives_.find(dest);
    return it == archives_.end() ? nullptr : &it->second;
}

void StateStore::UpdateArchive(const std::string &dest,
                               const std::string &key, ArchiveEntry entry)
{
    archives_[dest][key] = std::move(entry);
}

void StateStore::EraseArchive(const std::string &dest, const std::string &key)
{
    const auto target = archives_.find(dest);
    if (target == archives_.end())
        return;
    target->second.erase(key);
    if (target->second.empty())
        archives_.erase(target);
}

void StateStore::EraseArchives(const std::string &dest)
{
    archives_.erase(dest);
}

} // namespace bucket_sync
