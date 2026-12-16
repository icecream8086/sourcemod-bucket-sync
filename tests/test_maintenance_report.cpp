#include "bucket_sync/maintenance.h"

#include "maintenance_test_helpers.h"

#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <string_view>
#include <utility>

namespace
{

int g_failures = 0;

void Check(bool condition, std::string_view what)
{
    if (!condition)
    {
        std::cerr << "FAIL: " << what << '\n';
        ++g_failures;
    }
}

class TempDir
{
public:
    TempDir()
    {
        const std::filesystem::path base =
            std::filesystem::temp_directory_path();
        for (int attempt = 0; attempt < 100; ++attempt)
        {
            const std::filesystem::path candidate =
                base / ("bucket_sync_maint_report_" +
                        std::to_string(attempt));
            std::error_code ec;
            if (std::filesystem::create_directory(candidate, ec))
            {
                path_ = candidate;
                break;
            }
        }
    }

    ~TempDir()
    {
        std::error_code ec;
        std::filesystem::remove_all(path_, ec);
    }

    TempDir(const TempDir &) = delete;
    TempDir &operator=(const TempDir &) = delete;

    [[nodiscard]] const std::filesystem::path &Path() const { return path_; }

private:
    std::filesystem::path path_;
};

void AddFileEntry(bucket_sync::SyncConfig &config, std::string key,
                  std::string dest)
{
    bucket_sync::SyncEntry entry;
    entry.source = bucket_sync::ObjectKey{std::move(key)};
    entry.destination.path = std::move(dest);
    entry.destination.kind = bucket_sync::DestinationKind::File;
    entry.extract = bucket_sync::ExtractMode::None;
    config.files.push_back(std::move(entry));
}

} // namespace

int main()
{
    TempDir temp;
    const std::filesystem::path root = temp.Path();
    bucket_sync::SyncConfig config;
    config.options.root = root;
    config.options.state_path = root / "state.json";
    AddFileEntry(config, "maps/first.vpk", "addons/first.vpk");
    AddFileEntry(config, "maps/second.vpk", "addons/second.vpk");

    for (const char *relative : {"addons/first.vpk", "addons/second.vpk"})
    {
        const std::filesystem::path target = root / relative;
        std::filesystem::create_directories(target);
        std::ofstream(target / "child.txt") << "child";
    }

    const bucket_sync::MaintenanceReport report =
        bucket_sync::PruneDownloadedFilesReport(config);
    Check(report.removed == 0, "non-empty directory targets are not removed");
    Check(report.issues.size() == 2,
          "one maintenance issue per failed target");
    for (const auto &issue : report.issues)
    {
        Check(issue.kind == bucket_sync::MaintenanceIssueKind::Remove,
              "failure is classified as remove");
        Check(issue.context.find("addons/") != std::string::npos,
              "failed target appears in issue context");
        Check(!issue.message.empty(), "failure reason is present");
    }

    bucket_sync::SyncConfig empty;
    const auto plan = bucket_sync::PlanPrune(empty);
    Check(!plan, "prune plan rejects an empty game root");
    Check(plan.error().kind == bucket_sync::ErrorKind::InvalidArgument,
          "empty game root is an invalid argument");

    {
        bucket_sync::SyncConfig prune_config;
        prune_config.options.root = root / "prune_disabled";
        prune_config.options.state_path =
            prune_config.options.root / "state.json";
        AddFileEntry(prune_config, "maps/enabled.vpk",
                     "addons/enabled.vpk");
        AddFileEntry(prune_config, "maps/disabled.vpk",
                     "addons/disabled.vpk");
        prune_config.files.back().sync = false;

        std::filesystem::create_directories(
            prune_config.options.root / "addons");
        std::ofstream(prune_config.options.root / "addons/enabled.vpk")
            << "enabled";
        std::ofstream(prune_config.options.root / "addons/disabled.vpk")
            << "disabled";

        const auto prune_plan = bucket_sync::PlanPrune(prune_config);
        Check(prune_plan.has_value(), "prune plan with disabled entry");
        Check(prune_plan && prune_plan->config.files.size() == 1,
              "prune plan excludes sync=false entries");

        const auto prune_report =
            bucket_sync::PruneDownloadedFilesReport(prune_config);
        Check(prune_report.removed == 1 && prune_report.Ok(),
              "prune removes only enabled entries");
        Check(!std::filesystem::exists(prune_config.options.root /
                                       "addons/enabled.vpk"),
              "prune removes the enabled target");
        Check(std::filesystem::exists(prune_config.options.root /
                                      "addons/disabled.vpk"),
              "prune preserves the sync=false target");
    }

    if (g_failures != 0)
    {
        std::cerr << g_failures << " test(s) failed\n";
        return 1;
    }
    std::cout << "maintenance report tests passed\n";
    return 0;
}
