#include "bucket_sync/extension/status_view.h"

#include "bucket_sync/extension/progress_bar.h"

#include <algorithm>
#include <cstdint>
#include <cstdio>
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

void StatusView::RenderStatus(const StatusViewModel &view, char *buffer,
                              std::size_t maxlen)
{
    const ProgressSnapshot &snapshot = view.progress;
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

void StatusView::RenderCurrentStatus(const StatusViewModel &view, char *buffer,
                                     std::size_t maxlen)
{
    const ProgressSnapshot &snapshot = view.progress;
    const std::string &current_key = view.current_key;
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

int StatusView::RenderFileStatus(const FileStatusViewModel &view, char *buffer,
                                 std::size_t maxlen)
{
    if (!view.available)
    {
        std::snprintf(buffer, maxlen, "[%d] unavailable", view.index);
        return 0;
    }

    std::snprintf(
        buffer, maxlen,
        "[%d] %s -> %s | local %s %s | part %s %s | %s | sync %s",
        view.index, view.source.c_str(), view.destination.c_str(),
        view.local_exists ? "yes" : "no",
        HumanBytes(view.local_size).c_str(),
        view.partial_exists ? "yes" : "no",
        HumanBytes(view.partial_size).c_str(),
        view.renamed ? "rename" : "overwrite",
        view.sync_enabled ? "on" : "off");
    return 1;
}

} // namespace bucket_sync
