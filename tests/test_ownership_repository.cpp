#include "bucket_sync/ownership_repository.h"

#include <filesystem>
#include <iostream>
#include <string>
#include <string_view>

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
                base / ("bucket_sync_ownership_" + std::to_string(attempt));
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

} // namespace

int main()
{
    TempDir temp;
    const std::filesystem::path root = temp.Path();
    const std::filesystem::path state_path = root / "state.json";
    bucket_sync::OwnershipRepository repository(state_path);
    Check(repository.HasPath(), "repository has state path");
    Check(repository.Manifests().HasPath(),
          "repository derives manifest store path");

    const auto empty = repository.LoadState();
    Check(empty.has_value(), "missing state loads as empty");

    bucket_sync::OwnershipUnitOfWork work(repository);
    auto opened = work.Open();
    Check(opened.has_value(), "unit of work opens");
    const std::string digest(64, 'a');
    work.State().Update("addons/a.vpk", "maps/a.vpk", 12, digest);
    auto committed = work.Commit();
    Check(committed.has_value(), "unit of work commits state");

    const auto loaded = repository.LoadState();
    Check(loaded.has_value(), "state reloads");
    if (loaded)
    {
        Check(loaded->Match("addons/a.vpk", "maps/a.vpk", 12, digest),
              "committed state entry is visible");
    }

    const auto missing_manifest =
        repository.LoadArchiveManifest(root / "addons/missing");
    Check(missing_manifest.has_value() && missing_manifest->empty(),
          "missing archive manifest is an empty result");

    bucket_sync::OwnershipRepository no_path(std::filesystem::path{});
    const auto invalid = no_path.LoadState();
    Check(!invalid &&
              invalid.error().kind == bucket_sync::ErrorKind::InvalidArgument,
          "repository rejects empty state path");

    bucket_sync::OwnershipUnitOfWork memory_only(
        bucket_sync::OwnershipRepository(std::filesystem::path{}));
    Check(memory_only.Open().has_value(),
          "unit of work opens without a state path");
    memory_only.State().Update("addons/memory.vpk", "maps/memory.vpk", 3,
                               digest);
    Check(memory_only.Commit().has_value(),
          "unit of work commits without a state path");

    if (g_failures != 0)
    {
        std::cerr << g_failures << " test(s) failed\n";
        return 1;
    }
    std::cout << "ownership repository tests passed\n";
    return 0;
}
