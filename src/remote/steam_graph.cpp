#include "bucket_sync/remote/steam_graph.h"

#include <algorithm>
#include <cstdint>
#include <limits>
#include <optional>
#include <set>
#include <utility>
#include <vector>

namespace bucket_sync
{

SteamGraph::SteamGraph(SteamDetailsProvider &details, LogFn logger)
    : details_(details), logger_(std::move(logger))
{
}

void SteamGraph::Log(std::string_view message) const
{
    if (logger_)
        logger_(message);
}

std::vector<std::uint64_t> SteamGraph::SortedChildren(const Json &detail) const
{
    struct Child
    {
        std::uint64_t id = 0;
        std::optional<std::int64_t> sortorder;
        std::size_t index = 0;
    };
    std::vector<Child> children;
    const Json *array = JsonField(detail, "children");
    if (array != nullptr && array->is_array())
    {
        for (const Json &node : *array)
        {
            const Json *id_field = JsonField(node, "publishedfileid");
            const auto id = id_field ? JsonUint(*id_field) : std::nullopt;
            if (!id || *id == 0)
                continue;
            if (std::find_if(children.begin(), children.end(),
                             [&](const Child &seen) {
                                 return seen.id == *id;
                             }) != children.end())
                continue;
            Child child;
            child.id = *id;
            child.index = children.size();
            if (const Json *order = JsonField(node, "sortorder"))
            {
                if (order->is_number_integer() || order->is_number_unsigned())
                {
                    if (const auto value = JsonUint(*order))
                        child.sortorder = static_cast<std::int64_t>(
                            std::min<std::uint64_t>(
                                *value,
                                static_cast<std::uint64_t>(INT64_MAX)));
                }
            }
            children.push_back(child);
        }
    }
    std::sort(children.begin(), children.end(),
              [](const Child &a, const Child &b) {
                  const std::int64_t left = a.sortorder.value_or(INT64_MAX);
                  const std::int64_t right = b.sortorder.value_or(INT64_MAX);
                  if (left != right)
                      return left < right;
                  return a.index < b.index;
              });
    std::vector<std::uint64_t> ids;
    ids.reserve(children.size());
    for (const Child &child : children)
        ids.push_back(child.id);
    return ids;
}

Result<SteamGraphResult> SteamGraph::Build(std::uint64_t root_id,
                                            const CancellationToken &token)
{
    std::map<std::uint64_t, Json> details;
    std::set<std::uint64_t> active;
    std::set<std::uint64_t> done;
    std::set<std::uint64_t> missing;
    SteamGraphResult result;
    bool cycle_logged = false;

    auto ensure = [&](const std::vector<std::uint64_t> &ids)
        -> Result<void> {
        std::vector<std::uint64_t> wanted;
        for (const std::uint64_t id : ids)
        {
            if (id != 0 && details.find(id) == details.end() &&
                missing.find(id) == missing.end())
                wanted.push_back(id);
        }
        if (wanted.empty())
            return {};
        auto fetched = details_.Fetch(wanted, token);
        if (!fetched)
            return Fail(fetched.error().message);
        for (auto &[id, detail] : *fetched)
            details[id] = std::move(detail);
        for (const std::uint64_t id : wanted)
        {
            if (details.find(id) == details.end())
                missing.insert(id);
        }
        return {};
    };

    std::function<Result<void>(std::uint64_t, bool, bool)> visit;
    visit = [&](std::uint64_t id, bool collection_member,
                bool required) -> Result<void> {
        if (done.find(id) != done.end())
            return {};
        if (active.find(id) != active.end())
        {
            if (!cycle_logged)
            {
                Log("steam required-item cycle edge at " + std::to_string(id) +
                    "; cut and deduped");
                cycle_logged = true;
            }
            return {};
        }
        if (details.find(id) == details.end())
        {
            const auto loaded = ensure({id});
            if (!loaded)
                return Fail(loaded.error().message);
        }
        const auto found = details.find(id);
        if (found == details.end())
        {
            if (required)
                return Fail("Steam required item " + std::to_string(id) +
                            " was not returned by GetDetails");
            if (collection_member)
            {
                Log("steam collection child " + std::to_string(id) +
                    " missing from GetDetails; skipped");
                done.insert(id);
                return {};
            }
            return Fail("Steam item " + std::to_string(id) +
                        " was not returned by GetDetails");
        }

        const Json &detail = found->second;
        const Json *result_field = JsonField(detail, "result");
        const auto code_result =
            result_field ? JsonUint(*result_field) : std::nullopt;
        if (!code_result || *code_result != 1)
        {
            const std::string code =
                code_result ? std::to_string(*code_result) : "missing";
            if (required)
                return Fail("Steam required item " + std::to_string(id) +
                            " unavailable (result " + code + ")");
            if (collection_member)
            {
                Log("steam collection child " + std::to_string(id) +
                    " unavailable (result " + code + "); skipped");
                done.insert(id);
                return {};
            }
            return Fail("Steam item " + std::to_string(id) +
                        " unavailable (result " + code + ")");
        }

        const Json *type_field = JsonField(detail, "file_type");
        const auto file_type =
            type_field ? JsonUint(*type_field) : std::nullopt;
        if (!file_type)
            return Fail("Steam item " + std::to_string(id) +
                        " missing file_type; cannot distinguish required "
                        "items from collection members");
        const bool collection = *file_type == 2;
        if (id == root_id)
            result.root_collection = collection;

        const std::vector<std::uint64_t> children = SortedChildren(detail);
        active.insert(id);
        if (collection)
        {
            if (children.empty())
            {
                active.erase(id);
                return Fail("Steam collection " + std::to_string(id) +
                            " has no children");
            }
            const auto loaded = ensure(children);
            if (!loaded)
            {
                active.erase(id);
                return Fail(loaded.error().message);
            }
            for (const std::uint64_t child : children)
            {
                const auto visited = visit(child, true, false);
                if (!visited)
                {
                    active.erase(id);
                    return Fail(visited.error().message);
                }
            }
        }
        else
        {
            if (!children.empty())
            {
                const auto loaded = ensure(children);
                if (!loaded)
                {
                    active.erase(id);
                    return Fail(loaded.error().message);
                }
                for (const std::uint64_t child : children)
                {
                    const auto visited = visit(child, false, true);
                    if (!visited)
                    {
                        active.erase(id);
                        return Fail(visited.error().message);
                    }
                }
            }
            if (id == root_id && result.root_title.empty())
            {
                if (const Json *title_field = JsonField(detail, "title"))
                {
                    if (const auto title = JsonString(*title_field))
                        result.root_title = *title;
                }
            }
            result.file_ids.push_back(id);
        }
        active.erase(id);
        done.insert(id);
        return {};
    };

    const auto root_loaded = ensure({root_id});
    if (!root_loaded)
        return Fail(root_loaded.error().message);
    const auto visited = visit(root_id, false, false);
    if (!visited)
        return Fail(visited.error().message);
    if (result.file_ids.empty())
        return Fail("Steam item " + std::to_string(root_id) +
                    " resolved to no downloadable files");

    result.details = std::move(details);
    return result;
}

} // namespace bucket_sync
