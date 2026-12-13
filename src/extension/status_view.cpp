#include "bucket_sync/extension/status_view.h"

#include "bucket_sync/progress_bar.h"

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <filesystem>
#include <string>

namespace bucket_sync
{
namespace
{

std::string HumanBytes(std::uint64_t bytes)
{
    char text[64]{};
    if (bytes < 1024)
    {
        std::snprintf(text, sizeof(text), "%llu B",
                      static_cast<unsigned long long>(bytes));
    }
    else if (bytes < 1024ull * 1024)
    {
        std::snprintf(text, sizeof(text), "%.1f KiB", static_cast<double>(bytes) / 1024.0);
    }
    else if (bytes < 1024ull * 1024 * 1024)
    {
        std::snprintf(text, sizeof(text), "%.1f MiB",
                      static_cast<double>(bytes) / (1024.0 * 1024.0));
    }
    else
    {
        std::snprintf(text, sizeof(text), "%.1f GiB",
                      static_cast<double>(bytes) / (1024.0 * 1024.0 * 1024.0));
    }
    return text;
}

std::string PercentText(double percent)
{
    char text[16]{};
    std::snprintf(text, sizeof(text), "%.1f%%", percent);
    return text;
}

} // namespace

void StatusView::RenderStatus(const ProgressSnapshot &snapshot,
                              std::string_view current_key, char *buffer,
                              std::size_t maxlen)
{
    (void)current_key;
    const std::string overall_bar =
        FormatProgressBar(snapshot.Percent(), 20);
    const std::string state(ToString(snapshot.state));
    const std::uint64_t shown_done =
        std::min(snapshot.bytes_done, snapshot.bytes_total);

    std::string text;
    text.reserve(220);
    text += "[bucket-sync] overall ";
    text += overall_bar;
    text += " ";
    text += PercentText(snapshot.Percent());
    text += " ";
    text += state;
    text += " | files ";
    text += std::to_string(static_cast<unsigned long long>(snapshot.files_done));
    text += "/";
    text += std::to_string(static_cast<unsigned long long>(snapshot.files_total));
    text += " | ";
    text += HumanBytes(shown_done);
    text += "/";
    text += HumanBytes(snapshot.bytes_total);
    text += " | ";
    text += HumanBytes(snapshot.speed_bytes_per_second);
    text += "/s";

    std::snprintf(buffer, maxlen, "%s", text.c_str());
}

void StatusView::RenderCurrentStatus(const ProgressSnapshot &snapshot,
                                     std::string_view current_key, char *buffer,
                                     std::size_t maxlen)
{
    if (snapshot.files_total == 0 || current_key.empty())
    {
        if (maxlen > 0)
            buffer[0] = '\0';
        return;
    }

    const std::string file_bar =
        FormatProgressBar(snapshot.CurrentFilePercent(), 18);
    std::string key(current_key.substr(
        0, std::min<std::size_t>(current_key.size(), 96)));
    const std::uint64_t shown_done =
        std::min(snapshot.current_file_bytes_done,
                 snapshot.current_file_bytes_total);

    std::string text;
    text.reserve(180);
    text += "[bucket-sync] current ";
    text += file_bar;
    text += " ";
    text += PercentText(snapshot.CurrentFilePercent());
    text += " | ";
    text += HumanBytes(shown_done);
    text += "/";
    text += HumanBytes(snapshot.current_file_bytes_total);
    text += " | ";
    text += key;

    std::snprintf(buffer, maxlen, "%s", text.c_str());
}

int StatusView::RenderFileStatus(const SyncConfig &config, int index,
                                 char *buffer, std::size_t maxlen)
{
    if (index < 0 || static_cast<std::size_t>(index) >= config.files.size())
    {
        std::snprintf(buffer, maxlen, "[%d] unavailable", index);
        return 0;
    }

    const SyncEntry &entry = config.files[static_cast<std::size_t>(index)];
    const std::filesystem::path target =
        config.options.root / entry.destination.path;
    const std::filesystem::path part =
        std::filesystem::path(target.string() + ".part");
    std::error_code ec;
    const bool local = std::filesystem::exists(target, ec);
    const std::uintmax_t local_size =
        local ? std::filesystem::file_size(target, ec) : 0;
    const bool partial = std::filesystem::exists(part, ec);
    const std::uintmax_t part_size =
        partial ? std::filesystem::file_size(part, ec) : 0;

    std::snprintf(
        buffer, maxlen,
        "[%d] %s -> %s | local %s %s | part %s %s | %s | sync %s", index,
        SourceName(entry.source).c_str(),
        entry.destination.path.string().c_str(), local ? "yes" : "no",
        HumanBytes(local_size).c_str(), partial ? "yes" : "no",
        HumanBytes(part_size).c_str(),
        entry.destination.renamed ? "rename" : "overwrite",
        entry.sync ? "on" : "off");
    return 1;
}

} // namespace bucket_sync
