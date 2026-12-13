#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/remote/json_support.h"
#include "bucket_sync/remote/steam_details.h"
#include "bucket_sync/result.h"

#include <cstdint>
#include <functional>
#include <map>
#include <string>
#include <vector>

namespace bucket_sync
{

struct SteamGraphResult
{
    std::vector<std::uint64_t> file_ids; // required-first, deduplicated
    std::map<std::uint64_t, Json> details;
    std::string root_title;
    bool root_collection = false;
};

// Resolves a Steam item/collection into the downloadable leaf ids, including
// required-item traversal, sortorder and symmetric-cycle cutting. It does not
// build FetchPart or filenames.
class SteamGraph
{
public:
    using LogFn = std::function<void(std::string_view)>;

    SteamGraph(SteamDetailsProvider &details, LogFn logger);

    [[nodiscard]] Result<SteamGraphResult> Build(std::uint64_t root_id,
                                                const CancellationToken &token);

private:
    [[nodiscard]] std::vector<std::uint64_t>
    SortedChildren(const Json &detail) const;
    void Log(std::string_view message) const;

    SteamDetailsProvider &details_;
    LogFn logger_;
};

} // namespace bucket_sync
