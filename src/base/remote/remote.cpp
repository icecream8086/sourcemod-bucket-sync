#include "bucket_sync/remote.h"
#include "bucket_sync/remote/http_gateway.h"
#include "bucket_sync/remote/json_support.h"
#include "bucket_sync/remote/steam_details.h"
#include "bucket_sync/remote/steam_graph.h"

#include <json.hpp>

#include <algorithm>
#include <cctype>
#include <charconv>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace bucket_sync
{
namespace
{

using Json = nlohmann::json;

// Steam Web API accepts at most 100 ids per GetPublishedFileDetails call.
constexpr std::string_view kSteamCollectionPath =
    "/ISteamRemoteStorage/GetCollectionDetails/v1/";
constexpr std::string_view kSteamPublishedFilesPath =
    "/ISteamRemoteStorage/GetPublishedFileDetails/v1/";
// SanitizeRemoteFilename() returns this when every candidate was empty; the
// resolver uses it to detect that a field-based fallback is still needed.
constexpr std::string_view kSanitizedFallback = "download.bin";

std::string LowerAscii(std::string_view text)
{
    std::string lowered(text);
    std::transform(lowered.begin(), lowered.end(), lowered.begin(),
                   [](unsigned char c) {
                       return static_cast<char>(std::tolower(c));
                   });
    return lowered;
}

// Digits only, empty string and overflow rejected; zero is accepted.
std::optional<std::uint64_t> ParseDecimal(std::string_view text)
{
    const auto value = ParseUintDigits(text);
    if (!value || *value == 0)
        return std::nullopt;
    return value;
}

// Returns the raw query value for `key` (no percent-decoding; ids are digits).
[[nodiscard]] std::optional<std::string_view>
QueryValue(std::string_view url, std::string_view key)
{
    const std::size_t question = url.find('?');
    if (question == std::string_view::npos)
        return std::nullopt;
    std::string_view query = url.substr(question + 1);
    const std::size_t fragment = query.find('#');
    if (fragment != std::string_view::npos)
        query = query.substr(0, fragment);
    while (!query.empty())
    {
        const std::size_t ampersand = query.find('&');
        const std::string_view pair = query.substr(0, ampersand);
        const std::size_t equals = pair.find('=');
        if (equals != std::string_view::npos &&
            pair.substr(0, equals) == key)
            return pair.substr(equals + 1);
        if (ampersand == std::string_view::npos)
            break;
        query.remove_prefix(ampersand + 1);
    }
    return std::nullopt;
}

[[nodiscard]] bool HasHost(std::string_view lower_url, std::string_view host)
{
    const std::size_t scheme = lower_url.find("://");
    if (scheme == std::string_view::npos)
        return false;
    std::string_view rest = lower_url.substr(scheme + 3);
    const std::size_t slash = rest.find('/');
    if (slash != std::string_view::npos)
        rest = rest.substr(0, slash);
    // Drop a port and userinfo; the allow-list only cares about the host.
    const std::size_t at = rest.rfind('@');
    if (at != std::string_view::npos)
        rest.remove_prefix(at + 1);
    const std::size_t colon = rest.find(':');
    if (colon != std::string_view::npos)
        rest = rest.substr(0, colon);
    return rest == host || (rest.size() > host.size() &&
                            rest.ends_with(host) &&
                            rest[rest.size() - host.size() - 1] == '.');
}

// ------------------------------------------------------------- text helpers

[[nodiscard]] std::string TrimTrailingSlashes(std::string_view text)
{
    std::string out(text);
    while (!out.empty() && out.back() == '/')
        out.pop_back();
    return out;
}

[[nodiscard]] std::string_view UrlScheme(std::string_view url)
{
    const std::size_t scheme = url.find("://");
    return scheme == std::string_view::npos ? std::string_view("https")
                                            : url.substr(0, scheme);
}

// "https://host:port/path" -> "https://host:port"
[[nodiscard]] std::string_view UrlOrigin(std::string_view url)
{
    const std::size_t scheme = url.find("://");
    if (scheme == std::string_view::npos)
        return {};
    const std::size_t path = url.find('/', scheme + 3);
    if (path == std::string_view::npos)
        return url;
    return url.substr(0, path);
}

// Last path component of a URL, without query or fragment.
[[nodiscard]] std::string_view UrlBasename(std::string_view url)
{
    const std::size_t scheme = url.find("://");
    const std::string_view rest =
        scheme == std::string_view::npos ? url : url.substr(scheme + 3);
    const std::size_t slash = rest.find('/');
    if (slash == std::string_view::npos)
        return {};
    std::string_view path = rest.substr(slash);
    const std::size_t cut = path.find_first_of("?#");
    if (cut != std::string_view::npos)
        path = path.substr(0, cut);
    const std::size_t last = path.find_last_of('/');
    if (last == std::string_view::npos)
        return path;
    return path.substr(last + 1);
}

[[nodiscard]] bool HasHttpScheme(std::string_view url)
{
    const std::string lower = LowerAscii(url);
    return lower.starts_with("http://") || lower.starts_with("https://");
}

[[nodiscard]] std::string EncodeSpaces(std::string_view url)
{
    std::string out;
    out.reserve(url.size());
    for (const char c : url)
    {
        if (c == ' ')
            out += "%20";
        else
            out.push_back(c);
    }
    return out;
}

// Collapses "." / ".." path segments without touching the query string.
[[nodiscard]] std::string NormalizeUrl(std::string_view url)
{
    const std::size_t scheme = url.find("://");
    if (scheme == std::string_view::npos)
        return std::string(url);
    const std::size_t path_at = url.find('/', scheme + 3);
    if (path_at == std::string_view::npos)
        return std::string(url);

    const std::string_view origin = url.substr(0, path_at);
    std::string_view rest = url.substr(path_at);
    std::string_view suffix;
    if (const std::size_t cut = rest.find_first_of("?#");
        cut != std::string_view::npos)
    {
        suffix = rest.substr(cut);
        rest = rest.substr(0, cut);
    }

    std::vector<std::string_view> segments;
    std::size_t cursor = 0;
    while (cursor < rest.size())
    {
        const std::size_t slash = rest.find('/', cursor + 1);
        const std::size_t end =
            slash == std::string_view::npos ? rest.size() : slash;
        const std::string_view segment =
            rest.substr(cursor + 1, end - cursor - 1);
        if (segment.empty() || segment == ".")
        {
            // nothing
        }
        else if (segment == "..")
        {
            if (!segments.empty())
                segments.pop_back();
        }
        else
        {
            segments.push_back(segment);
        }
        if (slash == std::string_view::npos)
            break;
        cursor = slash;
    }

    std::string out(origin);
    for (const std::string_view segment : segments)
    {
        out.push_back('/');
        out.append(segment);
    }
    if (segments.empty())
        out.push_back('/');
    out.append(suffix);
    return out;
}

// Resolves an href against the page URL the response came from. Relative,
// root-relative, scheme-relative and absolute targets are all supported;
// anything that does not end up as http(s) is rejected (empty result).
[[nodiscard]] std::string ResolveUrl(std::string_view base,
                                     std::string_view target)
{
    if (target.empty())
        return {};
    const std::string lower = LowerAscii(target);
    std::string out;
    if (lower.starts_with("http://") || lower.starts_with("https://"))
    {
        out.assign(target);
    }
    else if (lower.starts_with("//"))
    {
        out = std::string(UrlScheme(base));
        out.append(target);
    }
    else if (target.front() == '/')
    {
        out = std::string(UrlOrigin(base));
        out.append(target);
    }
    else if (target.front() == '?')
    {
        std::string_view plain = base;
        if (const std::size_t cut = plain.find_first_of("?#");
            cut != std::string_view::npos)
            plain = plain.substr(0, cut);
        out.assign(plain);
        out.append(target);
    }
    else
    {
        if (base.find("://") == std::string_view::npos)
            return {};
        const std::size_t scheme = base.find("://");
        const std::size_t slash = base.find('/', scheme + 3);
        if (slash == std::string_view::npos)
        {
            out.assign(base);
            out.push_back('/');
        }
        else
        {
            out.assign(base.substr(0, slash + 1));
        }
        out.append(target);
    }
    out = NormalizeUrl(EncodeSpaces(out));
    if (!HasHttpScheme(out))
        return {};
    return out;
}

[[nodiscard]] std::string PickRemoteFilename(std::string_view raw,
                                             std::string_view url,
                                             std::string_view fallback)
{
    std::string safe = SanitizeRemoteFilename(raw, "");
    if (!safe.empty() && safe != kSanitizedFallback)
        return safe;
    safe = SanitizeRemoteFilename(UrlBasename(url), "");
    if (!safe.empty() && safe != kSanitizedFallback)
        return safe;
    return SanitizeRemoteFilename(fallback, kSanitizedFallback);
}

// ------------------------------------------------------------- HTML helpers

[[nodiscard]] std::string DecodeAmpersands(std::string_view text)
{
    std::string out;
    out.reserve(text.size());
    for (std::size_t i = 0; i < text.size();)
    {
        if (text.compare(i, 5, "&amp;") == 0)
        {
            out.push_back('&');
            i += 5;
            continue;
        }
        out.push_back(text[i]);
        ++i;
    }
    return out;
}

[[nodiscard]] bool IsDownloadTarget(std::string_view href)
{
    const std::string decoded = LowerAscii(DecodeAmpersands(href));
    if (decoded.empty())
        return false;
    if (decoded.starts_with("javascript:") || decoded.starts_with("mailto:") ||
        decoded.starts_with("#"))
        return false;
    if (decoded.find("/download/") != std::string::npos)
        return true;
    if (decoded.find("download.php") != std::string::npos)
        return true;
    std::string_view path(decoded);
    if (const std::size_t cut = path.find_first_of("?#");
        cut != std::string_view::npos)
        path = path.substr(0, cut);
    return path.ends_with(".zip");
}

[[nodiscard]] bool AnchorMentionsDownload(std::string_view html,
                                          std::size_t href_at,
                                          std::size_t value_end)
{
    const std::size_t open = html.rfind('<', href_at);
    if (open == std::string_view::npos)
        return false;
    std::size_t close = html.find("</a", value_end);
    if (close == std::string_view::npos)
        close = std::min(html.size(), value_end + 200);
    if (close <= open)
        return false;
    const std::string anchor = LowerAscii(html.substr(open, close - open));
    return anchor.find("download") != std::string::npos;
}

[[nodiscard]] std::optional<std::string>
FindDownloadLink(std::string_view html, std::string_view base_url)
{
    const std::string lower = LowerAscii(html);
    std::optional<std::string> first_match;
    std::size_t cursor = 0;
    while (cursor < lower.size())
    {
        const std::size_t at = lower.find("href=", cursor);
        if (at == std::string::npos)
            break;
        cursor = at + 5;
        std::size_t begin = cursor;
        while (begin < html.size() &&
               (html[begin] == ' ' || html[begin] == '\t' ||
                html[begin] == '\r' || html[begin] == '\n'))
            ++begin;
        if (begin >= html.size())
            break;
        std::size_t value_end;
        std::string raw;
        if (html[begin] == '"' || html[begin] == '\'')
        {
            const char quote = html[begin];
            const std::size_t close = html.find(quote, begin + 1);
            if (close == std::string::npos)
                break;
            raw.assign(html.substr(begin + 1, close - begin - 1));
            value_end = close + 1;
        }
        else
        {
            const std::size_t close = html.find_first_of(" \t\r\n>", begin);
            const std::size_t end =
                close == std::string::npos ? html.size() : close;
            raw.assign(html.substr(begin, end - begin));
            value_end = end;
        }
        cursor = value_end;
        // HTML entities like &amp; must be decoded before the URL is used.
        const std::string decoded = DecodeAmpersands(raw);
        if (!IsDownloadTarget(decoded))
            continue;
        const std::string resolved = ResolveUrl(base_url, decoded);
        if (resolved.empty())
            continue;
        if (!first_match)
            first_match = resolved;
        if (AnchorMentionsDownload(html, at, value_end))
            return resolved;
    }
    return first_match;
}

[[nodiscard]] bool LooksLikeLoginForm(std::string_view html)
{
    const std::string lower = LowerAscii(html);
    return lower.find("name=\"password\"") != std::string::npos ||
           lower.find("name='password'") != std::string::npos ||
           lower.find("/login") != std::string::npos;
}

// Returns {field name, value} for a hidden _token/csrf_token input.
[[nodiscard]] std::optional<std::pair<std::string, std::string>>
FindHiddenToken(std::string_view html)
{
    const std::string lower = LowerAscii(html);
    static constexpr std::string_view kNames[] = {"_token", "csrf_token"};
    for (const std::string_view name : kNames)
    {
        static constexpr std::string_view kQuotes[] = {"\"", "'"};
        for (const std::string_view quote : kQuotes)
        {
            const std::string needle =
                "name=" + std::string(quote) + std::string(name) +
                std::string(quote);
            const std::size_t at = lower.find(needle);
            if (at == std::string::npos)
                continue;
            const std::size_t open = lower.rfind('<', at);
            const std::size_t close = lower.find('>', at);
            const std::size_t begin = open == std::string::npos ? 0 : open;
            const std::size_t end =
                close == std::string::npos ? lower.size() : close;
            if (begin >= end)
                continue;
            const std::size_t value_at = lower.find("value=", begin);
            if (value_at == std::string::npos || value_at >= end)
                continue;
            std::size_t cursor = value_at + 6;
            if (cursor >= html.size())
                continue;
            while (cursor < html.size() &&
                   (html[cursor] == ' ' || html[cursor] == '\t' ||
                    html[cursor] == '\r' || html[cursor] == '\n'))
                ++cursor;
            if (cursor >= html.size())
                continue;
            if (html[cursor] == '"' || html[cursor] == '\'')
            {
                const char value_quote = html[cursor];
                const std::size_t value_close = html.find(value_quote, cursor + 1);
                if (value_close == std::string::npos || value_close == cursor + 1)
                    continue;
                return std::make_pair(
                    std::string(name),
                    std::string(html.substr(cursor + 1, value_close - cursor - 1)));
            }
            const std::size_t value_close =
                html.find_first_of(" \t\r\n>", cursor);
            const std::size_t value_end =
                value_close == std::string::npos ? html.size() : value_close;
            if (value_end <= cursor)
                continue;
            return std::make_pair(
                std::string(name),
                std::string(html.substr(cursor, value_end - cursor)));
        }
    }
    return std::nullopt;
}

} // namespace

std::optional<std::uint64_t> ParseSteamWorkshopId(std::string_view url)
{
    const std::string lower = LowerAscii(url);
    if (lower.rfind("steam://url/communityfilepage/", 0) == 0)
    {
        const std::string_view id =
            std::string_view(lower).substr(std::string_view("steam://url/communityfilepage/").size());
        return ParseDecimal(id);
    }
    if (!HasHost(lower, "steamcommunity.com"))
        return std::nullopt;
    if (lower.find("/sharedfiles/filedetails") == std::string_view::npos &&
        lower.find("/workshop/filedetails") == std::string_view::npos)
        return std::nullopt;
    const auto id = QueryValue(lower, "id");
    if (!id)
        return std::nullopt;
    return ParseDecimal(*id);
}

std::optional<std::string> ParseGamemapsId(std::string_view url)
{
    const std::string lower = LowerAscii(url);
    if (!HasHost(lower, "gamemaps.com"))
        return std::nullopt;
    const std::size_t scheme = lower.find("://");
    if (scheme == std::string::npos)
        return std::nullopt;
    std::string_view rest = std::string_view(lower).substr(scheme + 3);
    const std::size_t slash = rest.find('/');
    if (slash == std::string_view::npos)
        return std::nullopt;
    std::string_view path = rest.substr(slash);
    const std::size_t query = path.find_first_of("?#");
    if (query != std::string_view::npos)
        path = path.substr(0, query);
    if (!path.starts_with("/details/"))
        return std::nullopt;
    std::string_view id = path.substr(std::string_view("/details/").size());
    while (!id.empty() && id.back() == '/')
        id.remove_suffix(1);
    const std::size_t dash = id.find('-');
    if (dash != std::string_view::npos)
        id = id.substr(0, dash);
    const auto parsed = ParseDecimal(id);
    if (!parsed)
        return std::nullopt;
    return std::to_string(*parsed);
}

namespace
{

// Steam filenames are not guaranteed unique inside one collection. Keep the
// first name and suffix later collisions (-2, -3, ...) instead of failing the
// whole collection in the downloader's duplicate-target guard.
void DeduplicateFilenames(std::vector<FetchPart> &parts)
{
    std::set<std::string> used;
    for (FetchPart &part : parts)
    {
        if (part.filename.empty())
            part.filename = "download.bin";
        std::string candidate = part.filename;
        std::string stem = candidate;
        std::string extension;
        const std::size_t dot = candidate.find_last_of('.');
        if (dot != std::string::npos && dot > 0)
        {
            stem = candidate.substr(0, dot);
            extension = candidate.substr(dot);
        }
        unsigned suffix = 2;
        while (!used.insert(candidate).second)
        {
            candidate = stem + "-" + std::to_string(suffix++) + extension;
            if (suffix > 10000)
            {
                // Defensive: a pathologically long plan still terminates.
                candidate = stem + "-" + std::to_string(used.size()) +
                            extension;
                used.insert(candidate);
                break;
            }
        }
        part.filename = std::move(candidate);
    }
}

// Steam Workshop through the public Web API (no login required). Child
// ordering follows sortorder; ids are deduplicated in first-seen order.
class RemoteResolverImpl final : public RemoteResolver
{
public:
    RemoteResolverImpl(HttpTransport &http, RemoteConfig options,
                       std::function<void(std::string_view)> logger)
        : gateway_(http, options, logger), options_(gateway_.Options()),
          logger_(std::move(logger)),
          details_(gateway_, options_, logger_)
    {
    }

    [[nodiscard]] HttpTransport *Transport() override { return gateway_.Transport(); }

    [[nodiscard]] Result<FetchPlan>
    Resolve(const RemoteUrl &url, const CancellationToken &token) override
    {
        if (token.IsCancelled())
            return Fail("cancelled");
        Log(std::string("remote resolve kind=") +
            (url.kind == RemoteKind::SteamWorkshop ? "steam" : "gamemaps") +
            " url=" + url.value);
        switch (url.kind)
        {
        case RemoteKind::SteamWorkshop:
            return ResolveSteam(url, token);
        case RemoteKind::Gamemaps:
            return ResolveGamemaps(url, token);
        }
        return Fail("unsupported remote kind for " + url.value);
    }

private:
    void Log(std::string_view message) const
    {
        if (logger_)
            logger_(message);
    }

    [[nodiscard]] Result<FetchPart> MakeSteamPart(std::uint64_t id,
                                                  const Json &detail) const
    {
        const Json *result_field = JsonField(detail, "result");
        const auto result_code =
            result_field ? JsonUint(*result_field) : std::nullopt;
        if (!result_code)
            return Fail("Steam item " + std::to_string(id) +
                        " unavailable: missing result code");
        if (*result_code == 9)
            return Fail("Steam item " + std::to_string(id) + " not found");
        if (*result_code != 1)
            return Fail("Steam item " + std::to_string(id) +
                        " unavailable (result " + std::to_string(*result_code) +
                        ")");

        FetchPart part;
        const Json *url_field = JsonField(detail, "file_url");
        const std::optional<std::string> file_url =
            url_field ? JsonString(*url_field) : std::nullopt;
        if (!file_url || file_url->empty())
            return Fail("Steam item " + std::to_string(id) +
                        " has no downloadable file");
        if (!HasHttpScheme(*file_url))
            return Fail("Steam item " + std::to_string(id) +
                        " has no downloadable file: unsupported file_url");
        part.url = *file_url;
        part.identity = "steam:" + std::to_string(id);

        part.size = 0;
        part.size_known = false;
        if (const Json *size_field = JsonField(detail, "file_size"))
        {
            if (const auto size = JsonUint(*size_field);
                size && *size > 0)
            {
                part.size = *size;
                part.size_known = true;
            }
        }

        std::string raw_name;
        if (const Json *name_field = JsonField(detail, "filename"))
        {
            if (const auto name = JsonString(*name_field))
                raw_name = *name;
        }
        part.filename =
            PickRemoteFilename(raw_name, part.url,
                               std::to_string(id) + ".vpk");
        return part;
    }

    [[nodiscard]] Result<FetchPlan>
    ResolveSteamPublished(const RemoteUrl &url,
                          const CancellationToken &token)
    {
        const auto parsed_id = ParseSteamWorkshopId(url.value);
        if (!parsed_id)
            return Fail("unsupported Steam Workshop URL: " + url.value);
        if (!options_.anonymous && !gateway_.HasSteamApiKey())
            return Fail("remote_anonymous=false requires "
                        "[remote.steam].api_key for " +
                        url.value);
        const std::uint64_t root_id = *parsed_id;

        SteamGraph graph(details_, logger_);
        auto resolved = graph.Build(root_id, token);
        if (!resolved)
            return Fail(resolved.error().message);

        FetchPlan plan;
        plan.parts.reserve(resolved->file_ids.size());
        for (const std::uint64_t id : resolved->file_ids)
        {
            const auto detail = resolved->details.find(id);
            if (detail == resolved->details.end())
                return Fail("Steam item " + std::to_string(id) +
                            " detail missing after graph build");
            auto part = MakeSteamPart(id, detail->second);
            if (!part)
                return Fail(part.error().message);
            plan.parts.push_back(std::move(*part));
        }
        if (plan.parts.empty())
            return Fail("Steam item " + std::to_string(root_id) +
                        " resolved to no downloadable files");

        if (resolved->root_collection)
            plan.name = "Steam collection " + std::to_string(root_id) + " (" +
                        std::to_string(plan.parts.size()) + " items)";
        else
            plan.name = resolved->root_title.empty()
                            ? "Steam item " + std::to_string(root_id)
                            : resolved->root_title;
        DeduplicateFilenames(plan.parts);
        Log("steam resolved parts=" + std::to_string(plan.parts.size()) +
            " collection=" +
            (resolved->root_collection ? "true" : "false") +
            " required-first");
        return plan;
    }
    [[nodiscard]] Result<FetchPlan>
    ResolveSteam(const RemoteUrl &url, const CancellationToken &token)
    {
        if (options_.steam.details_api != SteamDetailsApi::Legacy)
            return ResolveSteamPublished(url, token);
        return ResolveSteamLegacy(url, token);
    }

    [[nodiscard]] Result<FetchPlan>
    ResolveSteamLegacy(const RemoteUrl &url, const CancellationToken &token)
    {
        const auto parsed_id = ParseSteamWorkshopId(url.value);
        if (!parsed_id)
            return Fail("unsupported Steam Workshop URL: " + url.value);
        if (!options_.anonymous && !gateway_.HasSteamApiKey())
            return Fail("remote_anonymous=false requires "
                        "[remote.steam].api_key for " +
                        url.value);
        const std::uint64_t collection_id = *parsed_id;

        Log("steam details_api=legacy has no children; required items cannot "
            "be detected (use details_api=publishedfileservice)");

        // A collection id returns children; a plain workshop item reports
        // result 1 with an empty collectiondetails list. Anything unexpected
        // falls through to the single-item path, whose errors are clearer.
        std::vector<std::uint64_t> item_ids;
        bool is_collection = false;
        {
            std::string body =
                "collectioncount=1&publishedfileids%5B0%5D=" +
                std::to_string(collection_id);
            const auto response =
                gateway_.PostSteamForm(kSteamCollectionPath, std::move(body), token,
                              "Steam GetCollectionDetails");
            if (!response)
                return Fail(response.error().message);

            const Result<Json> parsed = ParseJsonBody(
                *response, "Steam GetCollectionDetails");
            if (!parsed)
            {
                Log("steam collection probe ignored: " +
                    parsed.error().message);
            }
            else
            {
                const Json *response_object =
                    JsonField(*parsed, "response");
                const Json *result_field =
                    response_object ? JsonField(*response_object, "result")
                                    : nullptr;
                const Json *details_field =
                    response_object
                        ? JsonField(*response_object, "collectiondetails")
                        : nullptr;
                const auto result_code =
                    result_field ? JsonUint(*result_field) : std::nullopt;
                if (result_code && *result_code == 1 && details_field &&
                    details_field->is_array() && !details_field->empty())
                {
                    const Json *children =
                        JsonField(details_field->front(), "children");
                    struct Child
                    {
                        std::uint64_t id = 0;
                        std::optional<std::int64_t> sortorder;
                        std::size_t index = 0;
                    };
                    std::vector<Child> children_ids;
                    if (children && children->is_array())
                    {
                        for (const Json &child : *children)
                        {
                            if (token.IsCancelled())
                                return Fail("cancelled");
                            const Json *id_field =
                                JsonField(child, "publishedfileid");
                            const auto child_id =
                                id_field ? JsonUint(*id_field) : std::nullopt;
                            if (!child_id || *child_id == 0 ||
                                *child_id == collection_id)
                                continue;
                            if (std::find_if(
                                    children_ids.begin(), children_ids.end(),
                                    [&](const Child &seen) {
                                        return seen.id == *child_id;
                                    }) != children_ids.end())
                                continue;
                            Child entry;
                            entry.id = *child_id;
                            entry.index = children_ids.size();
                            const Json *order_field =
                                JsonField(child, "sortorder");
                            if (order_field)
                            {
                                if (order_field->is_number_integer() ||
                                    order_field->is_number_unsigned())
                                {
                                    if (const auto order =
                                            JsonUint(*order_field))
                                        entry.sortorder = static_cast<
                                            std::int64_t>(
                                            std::min<std::uint64_t>(
                                                *order,
                                                static_cast<std::uint64_t>(
                                                    INT64_MAX)));
                                }
                            }
                            children_ids.push_back(entry);
                        }
                    }
                    // Live collections start sortorder at 1; the recorded
                    // index keeps the API order for children without one.
                    std::sort(children_ids.begin(), children_ids.end(),
                              [](const Child &a, const Child &b) {
                                  const std::int64_t left =
                                      a.sortorder.value_or(INT64_MAX);
                                  const std::int64_t right =
                                      b.sortorder.value_or(INT64_MAX);
                                  if (left != right)
                                      return left < right;
                                  return a.index < b.index;
                              });
                    for (const Child &child : children_ids)
                        item_ids.push_back(child.id);
                }
            }
        }

        if (!item_ids.empty())
        {
            is_collection = true;
            Log("steam collection " + std::to_string(collection_id) +
                " children=" + std::to_string(item_ids.size()));
        }
        else
        {
            item_ids.push_back(collection_id);
        }

        FetchPlan plan;
        std::string single_title;
        for (std::size_t offset = 0; offset < item_ids.size();
             offset += 100)
        {
            if (token.IsCancelled())
                return Fail("cancelled");
            const std::size_t count =
                std::min<std::size_t>(100, item_ids.size() - offset);
            std::string body = "itemcount=" + std::to_string(count);
            for (std::size_t index = 0; index < count; ++index)
            {
                body += "&publishedfileids%5B";
                body += std::to_string(index);
                body += "%5D=";
                body += std::to_string(item_ids[offset + index]);
            }
            const auto response =
                gateway_.PostSteamForm(kSteamPublishedFilesPath, std::move(body), token,
                              "Steam GetPublishedFileDetails");
            if (!response)
                return Fail(response.error().message);

            const Result<Json> parsed = ParseJsonBody(
                *response, "Steam GetPublishedFileDetails");
            if (!parsed)
                return Fail(parsed.error().message);
            const Json *response_object = JsonField(*parsed, "response");
            if (!response_object)
                return Fail("Steam GetPublishedFileDetails: missing response");
            const Json *details =
                JsonField(*response_object, "publishedfiledetails");
            if (!details)
                details = JsonField(*response_object, "filedetails");
            if (!details || !details->is_array())
                return Fail("Steam GetPublishedFileDetails: missing "
                            "publishedfiledetails array");

            for (std::size_t index = 0; index < count; ++index)
            {
                const std::uint64_t wanted = item_ids[offset + index];
                const Json *detail = nullptr;
                for (const Json &candidate : *details)
                {
                    const Json *id_field =
                        JsonField(candidate, "publishedfileid");
                    const auto candidate_id =
                        id_field ? JsonUint(*id_field) : std::nullopt;
                    if (candidate_id && *candidate_id == wanted)
                    {
                        detail = &candidate;
                        break;
                    }
                }
                // Some responses omit publishedfileid; a positional match is
                // acceptable when the array is exactly the requested batch.
                if (detail == nullptr && details->size() == count)
                {
                    const Json &positional = (*details)[index];
                    if (JsonField(positional, "publishedfileid") == nullptr)
                        detail = &positional;
                }
                if (detail == nullptr)
                {
                    if (is_collection)
                    {
                        Log("steam collection child " + std::to_string(wanted) +
                            " missing from GetPublishedFileDetails; skipped");
                        continue;
                    }
                    return Fail("Steam item " + std::to_string(wanted) +
                                " not found in GetPublishedFileDetails");
                }
                const Json *result_field = JsonField(*detail, "result");
                const auto result_code =
                    result_field ? JsonUint(*result_field) : std::nullopt;
                if (is_collection && result_code && *result_code == 9)
                {
                    // Deleted/private collection members are a deterministic
                    // source absence, not a transient resolution failure.
                    Log("steam collection child " + std::to_string(wanted) +
                        " unavailable (result 9); skipped");
                    continue;
                }
                const Result<FetchPart> part = MakeSteamPart(wanted, *detail);
                if (!part)
                    return Fail(part.error().message);
                if (!is_collection && single_title.empty())
                {
                    if (const Json *title_field =
                            JsonField(*detail, "title"))
                    {
                        if (const auto title = JsonString(*title_field))
                            single_title = *title;
                    }
                }
                plan.parts.push_back(std::move(*part));
            }
        }

        if (plan.parts.empty())
            return Fail("Steam item " + std::to_string(collection_id) +
                        " resolved to no downloadable files");
        if (is_collection)
        {
            plan.name = "Steam collection " +
                        std::to_string(collection_id) + " (" +
                        std::to_string(plan.parts.size()) + " items)";
        }
        else
        {
            plan.name = single_title.empty()
                            ? "Steam item " + std::to_string(collection_id)
                            : single_title;
        }
        DeduplicateFilenames(plan.parts);
        Log("steam resolved parts=" + std::to_string(plan.parts.size()) +
            " collection=" + (is_collection ? "true" : "false"));
        return plan;
    }

    [[nodiscard]] std::vector<HttpHeader> BrowserHeaders() const
    {
        std::vector<HttpHeader> headers;
        if (!options_.user_agent.empty())
            headers.push_back(HttpHeader{"User-Agent", options_.user_agent});
        headers.push_back(HttpHeader{
            "Accept",
            "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"});
        headers.push_back(
            HttpHeader{"Accept-Language", "en-US,en;q=0.9"});
        return headers;
    }

    struct GamemapsPage
    {
        std::string body;
        std::string effective_url;
    };

    [[nodiscard]] Result<GamemapsPage>
    FetchGamemapsPage(std::string_view target, const CancellationToken &token,
                      std::string_view what)
    {
        HttpRequest request;
        request.url = std::string(target);
        request.headers = BrowserHeaders();
        request.timeout_ms = 30000;
        const auto response = gateway_.Send(std::move(request), token, what);
        if (!response)
            return Fail(response.error().message);
        GamemapsPage page;
        page.body = response->body;
        page.effective_url = response->effective_url.empty()
                                 ? std::string(target)
                                 : response->effective_url;
        return page;
    }

    [[nodiscard]] Result<void> LoginGamemaps(const std::string &base,
                                             const CancellationToken &token)
    {
        HttpRequest page_request;
        page_request.url = base + "/login";
        page_request.headers = BrowserHeaders();
        page_request.timeout_ms = 30000;
        const auto login_response = gateway_.SendSensitive(
            std::move(page_request), token, "gamemaps login page");
        if (!login_response)
            return Fail(login_response.error().message);
        if (!options_.gamemaps.username || !options_.gamemaps.password)
            return Fail("gamemaps credentials are incomplete");
        const std::string login_effective =
            login_response->effective_url.empty()
                ? base + "/login"
                : login_response->effective_url;

        // Credentials and the CSRF token stay out of logs on every path.
        std::string body = "username=";
        body += FormUrlEncode(*options_.gamemaps.username);
        body += "&password=";
        body += FormUrlEncode(*options_.gamemaps.password);
        if (const auto token_field = FindHiddenToken(login_response->body))
        {
            body += "&";
            body += FormUrlEncode(token_field->first);
            body += "=";
            body += FormUrlEncode(token_field->second);
        }

        HttpRequest request;
        request.method = "POST";
        request.url = base + "/login";
        request.headers = BrowserHeaders();
        request.headers.push_back(
            HttpHeader{"Content-Type", "application/x-www-form-urlencoded"});
        request.headers.push_back(HttpHeader{"Referer", login_effective});
        request.body = std::move(body);
        request.timeout_ms = 30000;
        const auto response =
            gateway_.SendSensitive(std::move(request), token, "gamemaps login");
        if (!response)
            return Fail(response.error().message);
        return {};
    }

    [[nodiscard]] Result<FetchPlan>
    ResolveGamemaps(const RemoteUrl &url, const CancellationToken &token)
    {
        const auto parsed_id = ParseGamemapsId(url.value);
        if (!parsed_id)
            return Fail("unsupported gamemaps URL: " + url.value);
        if (!options_.anonymous && !gateway_.HasGamemapsCredentials())
            return Fail("remote_anonymous=false requires "
                        "[remote.gamemaps] credentials for " +
                        url.value);
        const std::string id = *parsed_id;

        auto page =
            FetchGamemapsPage(url.value, token, "gamemaps detail page");
        if (!page)
            return Fail("gamemaps resolution failed: " +
                        page.error().message);

        std::optional<std::string> download =
            FindDownloadLink(page->body, page->effective_url);
        if (download)
            Log("gamemaps download link " + *download);

        if (!download && LooksLikeLoginForm(page->body) &&
            gateway_.HasGamemapsCredentials())
        {
            const std::string base = TrimTrailingSlashes(options_.gamemaps.base_url);
            const Result<void> login = LoginGamemaps(base, token);
            if (!login)
            {
                Log("gamemaps login fallback failed: " +
                    login.error().message);
            }
            else
            {
                Log("gamemaps login fallback succeeded");
                auto retry = FetchGamemapsPage(
                    url.value, token, "gamemaps detail page (after login)");
                if (retry)
                {
                    page = std::move(*retry);
                    download = FindDownloadLink(page->body,
                                                page->effective_url);
                    if (download)
                        Log("gamemaps download link after login " + *download);
                }
                else
                {
                    Log("gamemaps detail page after login failed: " +
                        retry.error().message);
                }
            }
        }

        if (!download)
            return Fail("gamemaps resolution failed: no download link found "
                        "on " +
                        url.value);

        FetchPart part;
        part.url = *download;
        part.identity = "gamemaps:" + id;
        part.size = 0;
        part.size_known = false;
        part.filename = PickRemoteFilename(
            UrlBasename(*download), *download, "gamemaps-" + id + ".zip");
        part.headers.push_back(
            HttpHeader{"Referer", page->effective_url});

        FetchPlan plan;
        plan.name = "gamemaps " + id;
        plan.parts.push_back(std::move(part));
        return plan;
    }

    HttpGateway gateway_;
    const RemoteConfig &options_;
    std::function<void(std::string_view)> logger_;
    SteamDetailsProvider details_;
};

} // namespace

std::unique_ptr<RemoteResolver>
MakeRemoteResolver(HttpTransport &http, RemoteConfig options,
                   std::function<void(std::string_view)> logger)
{
    return std::make_unique<RemoteResolverImpl>(http, std::move(options),
                                               std::move(logger));
}

} // namespace bucket_sync
