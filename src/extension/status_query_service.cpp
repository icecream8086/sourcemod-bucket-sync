#include "bucket_sync/extension/status_query_service.h"

#include <filesystem>

namespace bucket_sync
{

StatusViewModel StatusQueryService::Status() const
{
    StatusViewModel view;
    view.progress = progress_.Snapshot();
    const auto config = config_.Snapshot();
    if (config &&
        view.progress.current_file < config->files.size())
    {
        view.current_key = SourceName(
            config->files[static_cast<std::size_t>(view.progress.current_file)]
                .source);
    }
    return view;
}

FileStatusViewModel StatusQueryService::FileStatus(int index) const
{
    FileStatusViewModel view;
    view.index = index;
    const auto config = config_.Snapshot();
    if (!config || index < 0 ||
        static_cast<std::size_t>(index) >= config->files.size())
        return view;

    const SyncEntry &entry = config->files[static_cast<std::size_t>(index)];
    const std::filesystem::path target =
        config->options.root / entry.destination.path;
    const std::filesystem::path part =
        std::filesystem::path(target.string() + ".part");
    std::error_code ec;
    view.available = true;
    view.source = SourceName(entry.source);
    view.destination = entry.destination.path.string();
    view.local_exists = std::filesystem::exists(target, ec);
    view.local_size = view.local_exists
                          ? static_cast<std::uint64_t>(
                                std::filesystem::file_size(target, ec))
                          : 0;
    view.partial_exists = std::filesystem::exists(part, ec);
    view.partial_size = view.partial_exists
                            ? static_cast<std::uint64_t>(
                                  std::filesystem::file_size(part, ec))
                            : 0;
    view.renamed = entry.destination.renamed;
    view.sync_enabled = entry.sync;
    return view;
}

} // namespace bucket_sync
