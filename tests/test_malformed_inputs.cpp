#include "bucket_sync/archive_manifest.h"
#include "bucket_sync/config.h"
#include "bucket_sync/http.h"
#include "bucket_sync/remote.h"
#include "bucket_sync/state_store.h"
#include "json_support.h"
#include "url_codec.h"
#include "vpk.h"

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <string_view>
#include <system_error>
#include <vector>

namespace
{
namespace fs = std::filesystem;

struct TempDir
{
    fs::path path;
    TempDir()
    {
        const auto stamp = std::chrono::steady_clock::now()
                               .time_since_epoch()
                               .count();
        path = fs::temp_directory_path() /
               ("bucket_malformed_" + std::to_string(stamp));
        std::error_code ec;
        fs::remove_all(path, ec);
        fs::create_directories(path, ec);
    }
    ~TempDir()
    {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

bool WriteFile(const fs::path &path, std::string_view data)
{
    std::ofstream out(path, std::ios::binary | std::ios::trunc);
    out.write(data.data(), static_cast<std::streamsize>(data.size()));
    return static_cast<bool>(out);
}

int failures = 0;

void Check(bool condition, std::string_view name)
{
    if (!condition)
    {
        std::cerr << "FAIL: " << name << '\n';
        ++failures;
    }
}

std::string Le16Bytes(std::uint16_t value)
{
    std::string bytes;
    bytes.push_back(static_cast<char>(value & 0xffu));
    bytes.push_back(static_cast<char>((value >> 8u) & 0xffu));
    return bytes;
}

std::string Le32Bytes(std::uint32_t value)
{
    std::string bytes;
    bytes.push_back(static_cast<char>(value & 0xffu));
    bytes.push_back(static_cast<char>((value >> 8u) & 0xffu));
    bytes.push_back(static_cast<char>((value >> 16u) & 0xffu));
    bytes.push_back(static_cast<char>((value >> 24u) & 0xffu));
    return bytes;
}

std::string Vpk(std::uint32_t version, std::uint32_t tree_size,
                std::string_view tree, bool include_v2_header = true)
{
    std::string bytes;
    bytes += Le32Bytes(0x55aa1234u);
    bytes += Le32Bytes(version);
    bytes += Le32Bytes(tree_size);
    if (version == 2 && include_v2_header)
        bytes.append(16, '\0');
    bytes.append(tree);
    return bytes;
}

void TestTomlMalformed(TempDir &dir)
{
    struct Case
    {
        std::string_view name;
        std::string_view text;
    };
    const std::vector<Case> cases = {
        {"empty TOML", ""},
        {"malformed table header", "[[[Gfilesfiles]][]"},
        {"truncated value", "[[files]]\nkey = \"maps/a.vpk\"\ndest ="},
        {"numeric key", "[[files]]\nkey = 123\ndest = \"addons/\"\n"},
        {"extract wrong type",
         "[[files]]\nkey = \"maps/a.vpk\"\ndest = \"addons/\"\n"
         "extract = \"bogus\"\n"},
        {"path traversal",
         "[[files]]\nkey = \"maps/a.vpk\"\ndest = \"../escape/\"\n"},
        {"absolute destination",
         "[[files]]\nkey = \"maps/a.vpk\"\ndest = \"/abs/\"\n"},
        {"bad percent escape",
         "[[files]]\nkey = \"maps/a.vpk\"\ndest = \"addons/%2\"\n"},
    };
    for (const Case &item : cases)
    {
        const fs::path path = dir.path / "bad.toml";
        if (!WriteFile(path, item.text))
        {
            Check(false, std::string(item.name) + " write");
            continue;
        }
        bucket_sync::ConfigError error;
        const auto entries = bucket_sync::LoadSyncMap(path, error);
        Check(!entries.has_value() && !error.message.empty(), item.name);
    }

    const fs::path valid = dir.path / "valid.toml";
    const std::string valid_text =
        "[[files]]\nkey = \"maps/a.vpk\"\ndest = \"addons/\"\n"
        "extract = \"none\"\n";
    Check(WriteFile(valid, valid_text), "valid TOML write");
    bucket_sync::ConfigError valid_error;
    const auto entries = bucket_sync::LoadSyncMap(valid, valid_error);
    Check(entries.has_value() && entries->size() == 1, "valid TOML accepted");
}

void TestEnvironmentMalformed()
{
    bucket_sync::ConfigError error;
    Check(!bucket_sync::ExpandEnvironment("${", error), "unterminated env");
    Check(!bucket_sync::ExpandEnvironment("${}", error), "empty env");
    Check(!bucket_sync::ExpandEnvironment(
              "${BUCKET_SYNC_MALFORMED_TEST_UNSET_VAR}", error),
          "missing env");
    error = {};
    const auto plain = bucket_sync::ExpandEnvironment("plain-value", error);
    Check(plain && *plain == "plain-value", "plain env value");
}

void TestJsonHelpers()
{
    using namespace bucket_sync;
    const std::vector<std::string> bad_bodies = {
        "", "{", "[1,", "{\"response\":", "this is not json", "{not json}",
    };
    for (const std::string &body : bad_bodies)
    {
        HttpResponse response;
        response.status = 200;
        response.body = body;
        const Result<Json> parsed = ParseJsonBody(response, "test");
        Check(!parsed.has_value(), "malformed JSON body: " + body);
    }

    HttpResponse non_object;
    non_object.body = "[]";
    const Result<Json> array = ParseJsonBody(non_object, "test");
    Check(array.has_value() && JsonField(*array, "response") == nullptr,
          "non-object JSON safely rejected by JsonField");

    HttpResponse text;
    text.body = "\"text\"";
    const Result<Json> string = ParseJsonBody(text, "test");
    Check(string.has_value() && JsonString(*string).has_value(),
          "JSON string parses");
    Check(!JsonString(Json(123)).has_value(), "JsonString rejects number");
    Check(!JsonUint(Json(-1)).has_value(), "JsonUint rejects negative");
    Check(!JsonUint(Json("abc")).has_value(), "JsonUint rejects text");
    Check(!JsonUint(Json(1.5)).has_value(), "JsonUint rejects fraction");
    Check(JsonUint(Json("42")).value_or(0) == 42, "JsonUint accepts decimal");
    Check(!ParseUintDigits("").has_value(), "empty digits rejected");
    Check(!ParseUintDigits("18446744073709551616").has_value(),
          "uint64 overflow rejected");
    Check(!ParseUintDigits("12abc").has_value(), "digits trailing garbage rejected");
}

void TestStateMalformed(TempDir &dir)
{
    struct Case
    {
        std::string_view name;
        std::string_view text;
    };
    const std::vector<Case> cases = {
        {"empty state", ""},
        {"not JSON state", "{not json"},
        {"truncated state", R"({"version":2,"files":{)"},
        {"state not object", "[]"},
        {"unsupported state version",
         R"({"version":99,"files":{}})"},
        {"state version wrong type",
         R"({"version":"2","files":{}})"},
        {"state files wrong type",
         R"({"version":1,"files":[]})"},
    };
    for (const Case &item : cases)
    {
        const fs::path path = dir.path / "state.json";
        if (!WriteFile(path, item.text))
        {
            Check(false, std::string(item.name) + " write");
            continue;
        }
        bucket_sync::StateStore state(path);
        const auto loaded = state.Load();
        Check(!loaded.has_value(), item.name);
    }

    const fs::path ignored = dir.path / "ignored-state.json";
    WriteFile(ignored,
              R"({"version":1,"files":{"a":{"key":"k","size":3,"sha256":"short"}}})");
    bucket_sync::StateStore accepted(ignored);
    const auto result = accepted.Load();
    Check(result.has_value() && accepted.Entries().empty(),
          "short sha entry ignored");

    const fs::path negative = dir.path / "negative-state.json";
    WriteFile(negative,
              R"({"version":1,"files":{"a":{"key":"k","size":-1,"sha256":"0000000000000000000000000000000000000000000000000000000000000000"}}})");
    bucket_sync::StateStore negative_state(negative);
    const auto negative_result = negative_state.Load();
    Check(negative_result.has_value() && negative_state.Entries().empty(),
          "negative size entry ignored instead of wrapping");
}

void TestArchiveManifestMalformed(TempDir &dir)
{
    const std::vector<std::string> cases = {
        "",
        "{not json",
        R"({"version":1,"target":"x","entries":)",
        "[]",
        R"({"version":2,"target":"x","entries":{}})",
        R"({"version":1,"entries":{}})",
        R"({"version":1,"target":123,"entries":{}})",
        R"({"version":1,"target":"x","entries":[]})",
    };
    const fs::path manifest_dir = dir.path / "manifests";
    std::error_code ec;
    fs::create_directories(manifest_dir, ec);
    const fs::path bad = manifest_dir / "bad.json";
    for (const std::string &text : cases)
    {
        WriteFile(bad, text);
        bucket_sync::ArchiveManifestStore store(manifest_dir);
        std::vector<bucket_sync::ArchiveManifestStore::Record> records;
        std::string error;
        Check(!store.Scan(records, error) && !error.empty(),
              "malformed archive manifest rejected");
    }
    WriteFile(bad,
              R"({"version":1,"target":"x","entries":{"k":{"key":"k","size":-1,"files":{}}}})");
    bucket_sync::ArchiveManifestStore negative_store(manifest_dir);
    std::vector<bucket_sync::ArchiveManifestStore::Record> records;
    std::string error;
    const bool scanned = negative_store.Scan(records, error);
    Check(scanned && records.size() == 1 && records[0].entries.empty(),
          "manifest negative size entry ignored instead of wrapping");
}

void TestVpkMalformed(TempDir &dir)
{
    struct Case
    {
        std::string_view name;
        std::string bytes;
    };
    const std::string valid = Vpk(1, 2, std::string_view("\xff\xff", 2));
    std::string truncated_entry(3, '\0');
    truncated_entry.append(8, '\0');
    std::string preload(3, '\0');
    preload += Le16Bytes(5);
    preload += Le16Bytes(0);
    preload += Le32Bytes(0);
    preload += Le32Bytes(0);
    std::string embedded(3, '\0');
    embedded += Le16Bytes(0);
    embedded += Le16Bytes(0x7fffu);
    embedded += Le32Bytes(10);
    embedded += Le32Bytes(100);

    std::vector<Case> cases;
    cases.push_back({"empty VPK", ""});
    cases.push_back({"short VPK", std::string(11, '\0')});
    cases.push_back({"bad magic", std::string(12, '\0')});
    cases.push_back({"unsupported version", Vpk(3, 2, std::string_view("\xff\xff", 2))});
    cases.push_back({"v2 short header", Vpk(2, 2, std::string_view("\xff\xff", 2), false)});
    cases.push_back({"tree exceeds file", Vpk(1, 100, std::string_view("\xff\xff", 2))});
    cases.push_back({"huge tree size", Vpk(1, 0xffffffffu, std::string_view("\xff\xff", 2))});
    cases.push_back({"missing terminator", Vpk(1, 2, std::string_view("\0\0", 2))});
    cases.push_back({"truncated tree string", Vpk(1, 3, truncated_entry)});
    cases.push_back({"truncated entry", Vpk(1, 11, truncated_entry)});
    cases.push_back({"preload exceeds tree", Vpk(1, static_cast<std::uint32_t>(preload.size()), preload)});
    cases.push_back({"embedded exceeds archive", Vpk(1, static_cast<std::uint32_t>(embedded.size()), embedded)});

    for (const Case &item : cases)
    {
        const fs::path path = dir.path / "bad.vpk";
        WriteFile(path, item.bytes);
        const auto result = bucket_sync::ValidateVpk(path);
        Check(!result.has_value(), item.name);
    }
    const fs::path good = dir.path / "good.vpk";
    WriteFile(good, valid);
    Check(bucket_sync::ValidateVpk(good).has_value(), "valid VPK accepted");
}

void TestUrlAndFilenameMalformed()
{
    using namespace bucket_sync;
    for (const std::string_view bad : {"%", "%2", "%zz", "%G0", "%0G", "a%2"})
    {
        const auto decoded = DecodeUrlKey(bad);
        Check(!decoded.has_value(), "bad URL escape rejected");
    }
    const auto nul = DecodeUrlKey("a%00b");
    Check(nul.has_value() && nul->size() == 3, "percent NUL does not crash");

    const std::string names[] = {
        "", ".", "..", "../x", "/abs", "a/b", "a\\b", " . ", "a\nb",
    };
    for (const std::string &raw : names)
    {
        const std::string safe = SanitizeRemoteFilename(raw, "fallback");
        Check(!safe.empty() && safe != "." && safe != ".." &&
                  safe.find('/') == std::string::npos &&
                  safe.find('\\') == std::string::npos,
              "sanitized filename stays one component");
    }
}

} // namespace

int main()
{
    TempDir dir;
    TestTomlMalformed(dir);
    TestEnvironmentMalformed();
    TestJsonHelpers();
    TestStateMalformed(dir);
    TestArchiveManifestMalformed(dir);
    TestVpkMalformed(dir);
    TestUrlAndFilenameMalformed();
    if (failures != 0)
    {
        std::cerr << failures << " malformed input checks failed\n";
        return 1;
    }
    std::cout << "malformed input tests passed\n";
    return 0;
}
