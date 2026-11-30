#include "bucket_sync/state_store.h"

#include <json.hpp>

#include <fstream>
#include <system_error>

namespace bucket_sync
{

bool StateStore::Load(std::string &error)
{
    files_.clear();
    if (path_.empty())
        return true;
    std::error_code ec;
    if (!std::filesystem::exists(path_, ec))
        return true;

    std::ifstream in(path_);
    if (!in)
    {
        error = "cannot read state: " + path_.string();
        return false;
    }
    try
    {
        nlohmann::json json;
        in >> json;
        if (!json.is_object() || json.value("version", 0) != 1 ||
            !json.contains("files") || !json["files"].is_object())
        {
            error = "invalid state format: " + path_.string();
            return false;
        }
        for (const auto &[dest, value] : json["files"].items())
        {
            if (!value.is_object())
                continue;
            Entry entry;
            entry.key = value.value("key", std::string());
            entry.size = value.value("size", std::uint64_t{0});
            entry.sha256 = value.value("sha256", std::string());
            if (!entry.key.empty() && entry.size > 0 && entry.sha256.size() == 64)
                files_[dest] = std::move(entry);
        }
        return true;
    }
    catch (const std::exception &ex)
    {
        error = "invalid state JSON: " + std::string(ex.what());
        return false;
    }
}

bool StateStore::Save(std::string &error) const
{
    if (path_.empty())
        return true;
    nlohmann::json json;
    json["version"] = 1;
    json["files"] = nlohmann::json::object();
    for (const auto &[dest, entry] : files_)
    {
        json["files"][dest] = {{"key", entry.key},
                               {"size", entry.size},
                               {"sha256", entry.sha256}};
    }

    const std::filesystem::path temp = path_.string() + ".tmp";
    {
        std::ofstream out(temp, std::ios::trunc);
        if (!out)
        {
            error = "cannot write state: " + temp.string();
            return false;
        }
        out << json.dump(2) << '\n';
        if (!out)
        {
            error = "cannot flush state: " + temp.string();
            return false;
        }
    }
    std::error_code ec;
    std::filesystem::rename(temp, path_, ec);
    if (ec)
    {
        error = "cannot replace state: " + ec.message();
        return false;
    }
    return true;
}

bool StateStore::Match(const std::string &dest, const std::string &key,
                       std::uint64_t size, const std::string &sha256) const
{
    const auto it = files_.find(dest);
    return it != files_.end() && it->second.key == key &&
           it->second.size == size && it->second.sha256 == sha256;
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

} // namespace bucket_sync
