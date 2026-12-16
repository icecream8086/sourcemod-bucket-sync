#include "bucket_sync/config.h"
#include "bucket_sync/archive_manifest.h"
#include "bucket_sync/maintenance/archive_gc.h"
#include "bucket_sync/download/file_sink.h"
#include "bucket_sync/sha256.h"
#include "bucket_sync/download/publisher.h"
#include "bucket_sync/download/resume_store.h"
#include "bucket_sync/download/target_policy.h"
#include "bucket_sync/downloader.h"
#include "bucket_sync/state_store.h"

#include <gtest/gtest.h>

#include <atomic>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

namespace
{

namespace fs = std::filesystem;
using namespace bucket_sync;

std::size_t PruneLegacyCompat(const SyncConfig &config, std::string &error)
{
    const MaintenanceReport report = PruneDownloadedFilesReport(config);
    error = report.Summary();
    return report.removed;
}

std::size_t CleanLegacyCompat(
    const SyncConfig &config, std::string &error,
    const std::function<bool(std::string_view)> &still_configured = {})
{
    const MaintenanceReport report =
        CleanupPartialFilesReport(config, still_configured);
    error = report.Summary();
    return report.removed;
}

class FsSafetyTest : public ::testing::Test
{
protected:
    void SetUp() override
    {
        static std::atomic<unsigned> next{0};
        root_ = fs::temp_directory_path() /
                ("bucket_fs_safety_" + std::to_string(next++));
        std::error_code ec;
        fs::create_directories(root_, ec);
        ASSERT_FALSE(ec);
        config_.options.root = root_;
        config_.options.state_path = root_ / "state.json";
        config_.options.archive.into_subdir = false;
    }

    void TearDown() override
    {
        std::error_code ec;
        fs::remove_all(root_, ec);
    }

    void AddArchiveEntry(std::string dest, std::string key)
    {
        SyncEntry entry;
        entry.source = ObjectKey{std::move(key)};
        entry.destination.path = std::move(dest);
        entry.destination.kind = DestinationKind::Directory;
        entry.extract = ExtractMode::Stream;
        config_.files.push_back(std::move(entry));
    }

    void WriteArchiveRecord(std::string dest_key, bool managed,
                            const std::vector<std::string> &files)
    {
        StateStore state(config_.options.state_path);
        StateStore::ArchiveEntry record;
        record.key = "packs/pack.tar.zst";
        record.size = 1;
        record.identity = "etag:test";
        record.managed_files = managed;
        for (const std::string &name : files)
            record.files[name] = StateStore::ArchiveFile{
                1, std::string(64, '0')};
        const std::string key = record.key;
        state.UpdateArchive(dest_key, key, std::move(record));
        std::string error;
        ASSERT_TRUE(state.Save(error)) << error;
    }

    void WriteManifestRecord(std::string dest, std::string key,
                             const std::vector<std::string> &files)
    {
        StateStore::ArchiveEntries entries;
        StateStore::ArchiveEntry record;
        record.key = key;
        record.size = 1;
        record.identity = "etag:test";
        record.managed_files = true;
        record.target_generation = bucket_sync::TargetGeneration("gen-test");
        for (const std::string &name : files)
        {
            const std::filesystem::path path = root_ / dest / name;
            std::string sha(64, '0');
            if (fs::is_regular_file(path))
            {
                std::string hash_error;
                const std::string actual =
                    Sha256::FileHex(path.string(), hash_error);
                if (hash_error.empty())
                    sha = actual;
            }
            record.files[name] = StateStore::ArchiveFile{1, sha, false};
        }
        entries.emplace(key, std::move(record));
        WriteFile(root_ / dest / kArchiveGenerationFileName, "gen-test\n");

        ArchiveManifestStore store(
            ArchiveManifestDirectory(config_.options.state_path));
        std::filesystem::path temp;
        std::string error;
        ASSERT_TRUE(store.WriteTemp(root_ / dest, entries, temp, error))
            << error;
        ASSERT_TRUE(store.Commit(temp, root_ / dest, error)) << error;
    }

    void WriteFile(const fs::path &path, std::string_view content)
    {
        std::error_code ec;
        fs::create_directories(path.parent_path(), ec);
        std::ofstream out(path, std::ios::binary);
        out << content;
        ASSERT_TRUE(out.good()) << path;
    }

    std::string ReadFile(const fs::path &path)
    {
        std::ifstream in(path, std::ios::binary);
        return std::string(std::istreambuf_iterator<char>(in),
                           std::istreambuf_iterator<char>());
    }

    fs::path root_;
    SyncConfig config_;
};

TEST_F(FsSafetyTest, StateLoadsLegacySingleArchiveRecord)
{
    const std::string zero_hash(64, '0');
    std::ofstream out(config_.options.state_path);
    out << R"({"version":1,"files":{},"archives":{)"
        << R"("addons":{"key":"packs/legacy.tar.zst","size":1,)"
        << R"("identity":"etag:legacy","managed_files":true,)"
        << R"("files":{"victim.txt":{"size":1,"sha256":")"
        << zero_hash << R"("}}}}})";
    out.close();

    StateStore state(config_.options.state_path);
    std::string error;
    ASSERT_TRUE(state.Load(error)) << error;
    const auto *records = state.FindArchives("addons");
    ASSERT_NE(records, nullptr);
    EXPECT_EQ(records->size(), 1u);
    EXPECT_NE(state.FindArchive("addons", "packs/legacy.tar.zst"), nullptr);
}

TEST_F(FsSafetyTest, ManagedManifestPreservesSharedDestination)
{
    WriteFile(root_ / "addons/keep.txt", "keep");
    WriteFile(root_ / "addons/victim.txt", "victim");
    AddArchiveEntry("addons", "packs/pack.tar.zst");
    WriteArchiveRecord("addons", true, {"victim.txt"});
    WriteManifestRecord("addons", "packs/pack.tar.zst", {"victim.txt"});

    std::string error;
    (void)PruneLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    EXPECT_FALSE(fs::exists(root_ / "addons/victim.txt"));
    EXPECT_TRUE(fs::exists(root_ / "addons/keep.txt"));
    EXPECT_TRUE(fs::is_directory(root_ / "addons"));
}

TEST_F(FsSafetyTest, UnmanagedManifestRefusesSharedDestination)
{
    WriteFile(root_ / "addons/keep.txt", "keep");
    WriteFile(root_ / "addons/victim.txt", "victim");
    AddArchiveEntry("addons", "packs/pack.tar.zst");
    WriteArchiveRecord("addons", false, {"victim.txt"});

    std::string error;
    (void)PruneLegacyCompat(config_, error);

    EXPECT_FALSE(error.empty());
    EXPECT_NE(error.find("refusing"), std::string::npos);
    EXPECT_TRUE(fs::exists(root_ / "addons/victim.txt"));
    EXPECT_TRUE(fs::exists(root_ / "addons/keep.txt"));
}

TEST_F(FsSafetyTest, ManagedManifestRejectsPathTraversal)
{
    WriteFile(root_ / "escape.txt", "outside");
    WriteFile(root_ / "addons/victim.txt", "victim");
    AddArchiveEntry("addons", "packs/pack.tar.zst");
    WriteArchiveRecord("addons", true, {"../escape.txt", "victim.txt"});
    WriteManifestRecord("addons", "packs/pack.tar.zst",
                        {"../escape.txt", "victim.txt"});

    std::string error;
    (void)PruneLegacyCompat(config_, error);

    EXPECT_FALSE(error.empty());
    EXPECT_TRUE(fs::exists(root_ / "escape.txt"));
}

TEST_F(FsSafetyTest, CleanOnlyRemovesStagingAndMerge)
{
    WriteFile(root_ / "addons/keep.txt", "keep");
    WriteFile(root_ / "addons.extract.tmp/junk", "junk");
    WriteFile(root_ / "addons.merge.tmp/junk", "junk");
    AddArchiveEntry("addons", "packs/pack.tar.zst");

    std::string error;
    (void)CleanLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    EXPECT_TRUE(fs::exists(root_ / "addons/keep.txt"));
    EXPECT_FALSE(fs::exists(root_ / "addons.extract.tmp"));
    EXPECT_FALSE(fs::exists(root_ / "addons.merge.tmp"));
}

TEST_F(FsSafetyTest, FileCleanLeavesPublishedFileAlone)
{
    WriteFile(root_ / "addons/a.bin", "payload");
    WriteFile(root_ / "addons/a.bin.part", "partial");
    WriteFile(root_ / "addons/a.bin.part.sha256", "digest");
    WriteFile(root_ / "addons/a.bin.part.durable", "marker");
    SyncEntry entry;
    entry.source = ObjectKey{"packs/a.bin"};
    entry.destination.path = "addons/a.bin";
    entry.destination.kind = DestinationKind::File;
    config_.files.push_back(entry);

    std::string error;
    (void)CleanLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    EXPECT_TRUE(fs::exists(root_ / "addons/a.bin"));
    EXPECT_FALSE(fs::exists(root_ / "addons/a.bin.part"));
    EXPECT_FALSE(fs::exists(root_ / "addons/a.bin.part.sha256"));
    EXPECT_FALSE(fs::exists(root_ / "addons/a.bin.part.durable"));
}

TEST_F(FsSafetyTest, SubdirModePrunesOnlyItsOwnDirectory)
{
    WriteFile(root_ / "addons/keep.txt", "keep");
    WriteFile(root_ / "addons/pack/victim.txt", "victim");
    config_.options.archive.into_subdir = true;
    AddArchiveEntry("addons", "packs/pack.tar.zst");
    WriteArchiveRecord("addons/pack", true, {"victim.txt"});
    WriteManifestRecord("addons/pack", "packs/pack.tar.zst", {"victim.txt"});

    std::string error;
    (void)PruneLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    EXPECT_FALSE(fs::exists(root_ / "addons/pack/victim.txt"));
    EXPECT_TRUE(fs::exists(root_ / "addons/pack"));
    EXPECT_TRUE(fs::exists(root_ / "addons/keep.txt"));
}

TEST_F(FsSafetyTest, TrailingSlashDestinationUsesRealDirectoryName)
{
    WriteFile(root_ / "addons/keep.txt", "keep");
    WriteFile(root_ / "addons/victim.txt", "victim");
    AddArchiveEntry("addons/", "packs/pack.tar.zst");
    WriteArchiveRecord("addons", true, {"victim.txt"});
    WriteManifestRecord("addons", "packs/pack.tar.zst", {"victim.txt"});

    std::string error;
    (void)PruneLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    EXPECT_FALSE(fs::exists(root_ / "addons/victim.txt"));
    EXPECT_TRUE(fs::exists(root_ / "addons/keep.txt"));
}

TEST_F(FsSafetyTest, DedicatedTargetPrunePreservesForeignVpk)
{
    WriteFile(root_ / "addons/pack/victim.txt", "victim");
    WriteFile(root_ / "addons/pack/foreign.vpk", "foreign");
    config_.options.archive.into_subdir = true;
    AddArchiveEntry("addons", "packs/pack.tar.zst");
    WriteArchiveRecord("addons/pack", true, {"victim.txt"});
    WriteManifestRecord("addons/pack", "packs/pack.tar.zst", {"victim.txt"});

    std::string error;
    (void)PruneLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    EXPECT_FALSE(fs::exists(root_ / "addons/pack/victim.txt"));
    EXPECT_TRUE(fs::exists(root_ / "addons/pack/foreign.vpk"));
}

TEST_F(FsSafetyTest, ArchiveManifestTempCommitAndScan)
{
    ArchiveManifestStore store(ArchiveManifestDirectory(root_ / "state.json"));
    StateStore::ArchiveEntries entries;
    StateStore::ArchiveEntry entry;
    entry.key = "packs/a.tar.zst";
    entry.size = 10;
    entry.identity = "etag:a";
    entry.managed_files = true;
    entry.files["file.txt"] = StateStore::ArchiveFile{4, std::string(64, 'a'), false};
    entry.files["dir"] = StateStore::ArchiveFile{0, std::string(), true};
    entries.emplace(entry.key, std::move(entry));

    std::filesystem::path temp;
    std::string error;
    ASSERT_TRUE(store.WriteTemp(root_ / "addons/shared", entries, temp, error))
        << error;
    EXPECT_TRUE(fs::exists(temp));

    StateStore::ArchiveEntries loaded;
    ASSERT_TRUE(store.Load(root_ / "addons/shared", loaded, error)) << error;
    EXPECT_TRUE(loaded.empty());

    ASSERT_TRUE(store.Commit(temp, root_ / "addons/shared", error)) << error;
    ASSERT_TRUE(store.Load(root_ / "addons/shared", loaded, error)) << error;
    ASSERT_EQ(loaded.size(), 1u);
    EXPECT_TRUE(loaded.at("packs/a.tar.zst").files.at("dir").directory);

    std::vector<ArchiveManifestStore::Record> records;
    ASSERT_TRUE(store.Scan(records, error)) << error;
    ASSERT_EQ(records.size(), 1u);
    EXPECT_EQ(records.front().target, root_ / "addons/shared");

    ASSERT_TRUE(store.Remove(root_ / "addons/shared",
                             bucket_sync::ArchiveKey("packs/a.tar.zst"),
                             error))
        << error;
    ASSERT_TRUE(store.Load(root_ / "addons/shared", loaded, error)) << error;
    EXPECT_TRUE(loaded.empty());
}

TEST_F(FsSafetyTest, PruneRefusesSymlinkEscape)
{
    WriteFile(root_ / "outside/victim.txt", "keep outside");
    std::error_code ec;
    fs::create_directories(root_ / "addons", ec);
    ASSERT_FALSE(ec);
    std::error_code link_ec;
    fs::create_directory_symlink(root_ / "outside", root_ / "addons/link",
                                 link_ec);
    ASSERT_FALSE(link_ec);

    AddArchiveEntry("addons", "packs/pack.tar.zst");
    WriteArchiveRecord("addons", true, {"link/victim.txt"});
    WriteManifestRecord("addons", "packs/pack.tar.zst", {"link/victim.txt"});

    std::string error;
    (void)PruneLegacyCompat(config_, error);

    EXPECT_TRUE(fs::exists(root_ / "outside/victim.txt"));
    EXPECT_NE(error.find("outside target"), std::string::npos) << error;
}

TEST_F(FsSafetyTest, CleanRecheckRetainsReaddedSource)
{
    WriteManifestRecord("addons/orphan", "packs/pack.tar.zst", {"victim.txt"});

    std::string error;
    const auto still_configured = [](std::string_view key) {
        return key == "packs/pack.tar.zst";
    };
    (void)CleanLegacyCompat(config_, error, still_configured);

    ArchiveManifestStore store(ArchiveManifestDirectory(config_.options.state_path));
    StateStore::ArchiveEntries entries;
    ASSERT_TRUE(store.Load(root_ / "addons/orphan", entries, error)) << error;
    EXPECT_EQ(entries.size(), 1u);
}

TEST_F(FsSafetyTest, PruneRefusesTargetGenerationMismatch)
{
    WriteFile(root_ / "addons/victim.txt", "victim");
    AddArchiveEntry("addons", "packs/pack.tar.zst");
    WriteManifestRecord("addons", "packs/pack.tar.zst", {"victim.txt"});
    WriteFile(root_ / "addons" / kArchiveGenerationFileName, "gen-other\n");

    std::string error;
    (void)PruneLegacyCompat(config_, error);

    EXPECT_NE(error.find("generation mismatch"), std::string::npos) << error;
    EXPECT_TRUE(fs::exists(root_ / "addons/victim.txt"));
}

TEST_F(FsSafetyTest, PruneRefusesManifestObjectChangedAfterPublish)
{
    WriteFile(root_ / "addons/victim.txt", "old content");
    AddArchiveEntry("addons", "packs/pack.tar.zst");
    WriteManifestRecord("addons", "packs/pack.tar.zst", {"victim.txt"});
    WriteFile(root_ / "addons/victim.txt", "new content");

    std::string error;
    (void)PruneLegacyCompat(config_, error);

    EXPECT_NE(error.find("object changed"), std::string::npos) << error;
    EXPECT_TRUE(fs::exists(root_ / "addons/victim.txt"));
}

TEST_F(FsSafetyTest, CleanPlanIsReadOnlyUntilExecute)
{
    WriteManifestRecord("addons/orphan", "packs/pack.tar.zst", {"victim.txt"});
    WriteFile(root_ / "addons/orphan.extract.tmp.part", "partial");
    WriteFile(root_ / "addons/orphan.extract.tmp.part.meta",
              "packs/pack.tar.zst\n1\netag:test\n");

    StateStore state(config_.options.state_path);
    std::string error;
    ASSERT_TRUE(state.Load(error)) << error;
    ArchiveManifestStore manifests(
        ArchiveManifestDirectory(config_.options.state_path));
    maintenance_internal::OrphanArchivePlan plan;
    ASSERT_TRUE(maintenance_internal::PlanOrphanArchives(
        config_, state, manifests, {}, plan, error))
        << error;
    ASSERT_EQ(plan.orphans.size(), 1u);
    EXPECT_TRUE(fs::exists(root_ / "addons/orphan.extract.tmp.part"));
    StateStore::ArchiveEntries entries;
    ASSERT_TRUE(manifests.Load(root_ / "addons/orphan", entries, error))
        << error;
    EXPECT_EQ(entries.size(), 1u);

    bool state_changed = false;
    (void)maintenance_internal::ExecuteOrphanArchivePlan(
        config_, state, manifests, plan, {}, {}, state_changed, error);
    EXPECT_TRUE(error.empty()) << error;
    EXPECT_FALSE(fs::exists(root_ / "addons/orphan.extract.tmp.part"));
    ASSERT_TRUE(manifests.Load(root_ / "addons/orphan", entries, error))
        << error;
    EXPECT_TRUE(entries.empty());
}

TEST_F(FsSafetyTest, CleanReclaimsOrphanAfterCacheFirst)
{
    WriteManifestRecord("addons/orphan", "packs/pack.tar.zst", {"victim.txt"});
    WriteFile(root_ / "addons/orphan.extract.tmp.part", "partial");
    WriteFile(root_ / "addons/orphan.extract.tmp.part.meta",
              "packs/pack.tar.zst\n1\netag:test\n");
    WriteFile(root_ / "addons/orphan.extract.tmp/junk.txt", "junk");

    std::string error;
    (void)CleanLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    EXPECT_FALSE(fs::exists(root_ / "addons/orphan.extract.tmp.part"));
    EXPECT_FALSE(fs::exists(root_ / "addons/orphan.extract.tmp.part.meta"));
    EXPECT_FALSE(fs::exists(root_ / "addons/orphan.extract.tmp"));

    ArchiveManifestStore store(ArchiveManifestDirectory(config_.options.state_path));
    StateStore::ArchiveEntries entries;
    ASSERT_TRUE(store.Load(root_ / "addons/orphan", entries, error)) << error;
    EXPECT_TRUE(entries.empty());
}

TEST_F(FsSafetyTest, CleanMatchesExplicitCacheStateKey)
{
    WriteManifestRecord("addons/remote", "steam:123", {"victim.txt"});
    WriteFile(root_ / "addons/remote.extract.tmp.part", "partial");
    WriteFile(root_ / "addons/remote.extract.tmp.part.meta",
              "https://example.invalid/archive.tar.zst\n1\netag:test\nsteam:123\n");

    std::string error;
    (void)CleanLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    ArchiveManifestStore store(ArchiveManifestDirectory(config_.options.state_path));
    StateStore::ArchiveEntries entries;
    ASSERT_TRUE(store.Load(root_ / "addons/remote", entries, error)) << error;
    EXPECT_TRUE(entries.empty());
    EXPECT_FALSE(fs::exists(root_ / "addons/remote.extract.tmp.part.meta"));
}

TEST_F(FsSafetyTest, CleanRetainsIndexOnCacheIdentityMismatch)
{
    WriteManifestRecord("addons/orphan", "packs/pack.tar.zst", {"victim.txt"});
    WriteFile(root_ / "addons/orphan.extract.tmp.part", "partial");
    WriteFile(root_ / "addons/orphan.extract.tmp.part.meta",
              "packs/pack.tar.zst\n2\netag:other\n");

    std::string error;
    (void)CleanLegacyCompat(config_, error);

    EXPECT_NE(error.find("mismatch"), std::string::npos) << error;
    ArchiveManifestStore store(ArchiveManifestDirectory(config_.options.state_path));
    StateStore::ArchiveEntries entries;
    ASSERT_TRUE(store.Load(root_ / "addons/orphan", entries, error)) << error;
    EXPECT_EQ(entries.size(), 1u);
    EXPECT_TRUE(fs::exists(root_ / "addons/orphan.extract.tmp.part"));
}

TEST_F(FsSafetyTest, CleanReclaimsGroupMemberCacheWithoutSibling)
{
    WriteManifestRecord("addons/group", "packs/pack.tar.zst", {"victim.txt"});
    fs::create_directories(root_ / "addons/group.group.tmp");
    WriteFile(root_ / "addons/group.group.tmp/0.part", "other");
    WriteFile(root_ / "addons/group.group.tmp/0.part.meta",
              "packs/other.tar.zst\n1\netag:other\npacks/other.tar.zst\n");
    WriteFile(root_ / "addons/group.group.tmp/1.part", "partial");
    WriteFile(root_ / "addons/group.group.tmp/1.part.meta",
              "packs/pack.tar.zst\n1\netag:test\npacks/pack.tar.zst\n");

    std::string error;
    (void)CleanLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    ArchiveManifestStore store(ArchiveManifestDirectory(config_.options.state_path));
    StateStore::ArchiveEntries entries;
    ASSERT_TRUE(store.Load(root_ / "addons/group", entries, error)) << error;
    EXPECT_TRUE(entries.empty());
    EXPECT_TRUE(fs::exists(root_ / "addons/group.group.tmp/0.part.meta"));
    EXPECT_FALSE(fs::exists(root_ / "addons/group.group.tmp/1.part.meta"));
    EXPECT_TRUE(fs::is_directory(root_ / "addons/group.group.tmp"));
}

TEST_F(FsSafetyTest, CleanReclaimsOrphanWithoutCache)
{
    WriteManifestRecord("addons/orphan", "packs/pack.tar.zst", {"victim.txt"});

    std::string error;
    (void)CleanLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    ArchiveManifestStore store(ArchiveManifestDirectory(config_.options.state_path));
    StateStore::ArchiveEntries entries;
    ASSERT_TRUE(store.Load(root_ / "addons/orphan", entries, error)) << error;
    EXPECT_TRUE(entries.empty());
}

TEST_F(FsSafetyTest, CleanRemovesOrphanArchiveRecord)
{
    AddArchiveEntry("addons/valid", "packs/valid.tar.zst");

    StateStore state(config_.options.state_path);
    StateStore::ArchiveEntry orphan;
    orphan.key = "packs/gone.tar.zst";
    orphan.size = 1;
    orphan.identity = "etag:old";
    orphan.managed_files = true;
    state.UpdateArchive("addons/gone", orphan.key, std::move(orphan));
    std::string save_error;
    ASSERT_TRUE(state.Save(save_error)) << save_error;

    std::string error;
    (void)CleanLegacyCompat(config_, error);

    StateStore after(config_.options.state_path);
    ASSERT_TRUE(after.Load(save_error)) << save_error;
    EXPECT_EQ(after.FindArchive("addons/gone", "packs/gone.tar.zst"), nullptr);
}

TEST_F(FsSafetyTest, CleanDoesNotDeleteAnotherEntryTarget)
{
    WriteFile(root_ / "addons/foo.extract.tmp/keep.txt", "keep");
    AddArchiveEntry("addons/foo", "packs/foo.tar.zst");
    AddArchiveEntry("addons/foo.extract.tmp", "packs/bar.tar.zst");

    std::string error;
    (void)CleanLegacyCompat(config_, error);

    EXPECT_TRUE(fs::exists(root_ / "addons/foo.extract.tmp/keep.txt"));
    EXPECT_NE(error.find("refusing"), std::string::npos) << error;}

TEST_F(FsSafetyTest, ArchiveNamedLikeSharedRootDoesNotWipeIt)
{
    WriteFile(root_ / "addons/keep.txt", "keep");
    AddArchiveEntry("addons", "packs/addons.tar.zst");

    std::string error;
    const std::size_t removed = PruneLegacyCompat(config_, error);

    EXPECT_EQ(removed, 0u);
    EXPECT_TRUE(fs::exists(root_ / "addons/keep.txt"));
    EXPECT_NE(error.find("refusing"), std::string::npos) << error;
}

TEST_F(FsSafetyTest, SharedTargetRootSurvivesEmptyPrune)
{
    WriteFile(root_ / "addons/victim.txt", "victim");
    AddArchiveEntry("addons", "packs/pack.tar.zst");
    WriteArchiveRecord("addons", true, {"victim.txt"});
    WriteManifestRecord("addons", "packs/pack.tar.zst", {"victim.txt"});

    std::string error;
    (void)PruneLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    EXPECT_FALSE(fs::exists(root_ / "addons/victim.txt"));
    EXPECT_TRUE(fs::exists(root_ / "addons"));
}

TEST_F(FsSafetyTest, FilePruneRemovesOnlyTheConfiguredFile)
{
    WriteFile(root_ / "addons/a.bin", "payload");
    WriteFile(root_ / "addons/b.bin", "other");
    SyncEntry entry;
    entry.source = ObjectKey{"packs/a.bin"};
    entry.destination.path = "addons/a.bin";
    entry.destination.kind = DestinationKind::File;
    config_.files.push_back(entry);

    std::string error;
    const std::size_t removed = PruneLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    EXPECT_EQ(removed, 1u);
    EXPECT_FALSE(fs::exists(root_ / "addons/a.bin"));
    EXPECT_TRUE(fs::exists(root_ / "addons/b.bin"));
}

TEST_F(FsSafetyTest, RemotePruneRemovesOnlyRecordedParts)
{
    WriteFile(root_ / "addons/shared/p1.bin", "one");
    WriteFile(root_ / "addons/shared/p2.bin", "two");
    WriteFile(root_ / "addons/shared/unrelated.txt", "keep me");

    SyncEntry entry;
    entry.source = RemoteUrl{"https://example.test/details/1",
                             RemoteKind::Gamemaps};
    entry.destination.path = "addons/shared";
    entry.destination.kind = DestinationKind::Directory;
    config_.files.push_back(entry);

    StateStore state(config_.options.state_path);
    state.Update("addons/shared/p1.bin", "https://cdn.test/p1.bin", 3,
                 std::string(64, '0'));
    state.Update("addons/shared/p2.bin", "https://cdn.test/p2.bin", 3,
                 std::string(64, '0'));
    std::string save_error;
    ASSERT_TRUE(state.Save(save_error)) << save_error;

    std::string error;
    const std::size_t removed = PruneLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    EXPECT_EQ(removed, 2u);
    EXPECT_FALSE(fs::exists(root_ / "addons/shared/p1.bin"));
    EXPECT_FALSE(fs::exists(root_ / "addons/shared/p2.bin"));
    EXPECT_TRUE(fs::exists(root_ / "addons/shared/unrelated.txt"));
}

TEST_F(FsSafetyTest, CleanDoesNotFollowStagingSymlink)
{
    WriteFile(root_ / "addons/keep.txt", "keep");
    std::error_code ec;
    fs::create_directory_symlink(root_ / "addons",
                                 root_ / "addons.extract.tmp", ec);
    ASSERT_FALSE(ec);
    AddArchiveEntry("addons", "packs/pack.tar.zst");

    std::string error;
    (void)CleanLegacyCompat(config_, error);

    EXPECT_TRUE(error.empty()) << error;
    EXPECT_TRUE(fs::exists(root_ / "addons/keep.txt"));
    EXPECT_FALSE(fs::exists(root_ / "addons.extract.tmp"));
}


TEST_F(FsSafetyTest, TargetPolicyNormalizesTrailingSlash)
{
    SyncEntry entry;
    entry.source = ObjectKey{"packs/foo.tar.zst"};
    entry.destination.path = "addons/";
    entry.destination.kind = DestinationKind::Directory;
    entry.extract = ExtractMode::Stream;

    config_.options.archive.into_subdir = false;
    TargetPolicy policy(config_);
    EXPECT_EQ(policy.target(entry), root_ / "addons");
    EXPECT_EQ(policy.staging(entry), root_ / "addons.extract.tmp");
    EXPECT_EQ(policy.merge(entry), root_ / "addons.merge.tmp");
}

TEST_F(FsSafetyTest, TargetPolicyArchiveSubdir)
{
    SyncEntry entry;
    entry.source = ObjectKey{"packs/foo.tar.zst"};
    entry.destination.path = "addons";
    entry.destination.kind = DestinationKind::Directory;
    entry.extract = ExtractMode::Stream;

    config_.options.archive.into_subdir = true;
    TargetPolicy policy(config_);
    EXPECT_EQ(policy.target(entry), root_ / "addons/foo");
    EXPECT_EQ(policy.staging(entry), root_ / "addons/foo.extract.tmp");
    EXPECT_EQ(policy.archive_stem(entry), "foo");
}

TEST_F(FsSafetyTest, FileSinkWritesAndHashes)
{
    const std::string payload = "abcdefghij";
    ProgressTracker progress;
    progress.FileStarted(0, payload.size());
    const auto sink = FileSink::Open(root_ / "sink.bin", 0, payload.size(),
                                     progress, 4);
    ASSERT_TRUE(sink) << sink.error().message;
    const auto payload_bytes = std::as_bytes(std::span(payload));
    ASSERT_TRUE((*sink)->Consume(payload_bytes.first(4)));
    ASSERT_TRUE((*sink)->Consume(payload_bytes.subspan(4, 6)));
    ASSERT_TRUE((*sink)->Finish()) << (*sink)->Finish().error().message;
    Sha256 expected;
    expected.Update(std::as_bytes(std::span(payload)));
    EXPECT_EQ((*sink)->DigestHex(), Sha256::Hex(expected.Final()));
    EXPECT_EQ(ReadFile(root_ / "sink.bin"), payload);
}

TEST_F(FsSafetyTest, FileSinkResumesAndHashesPrefix)
{
    WriteFile(root_ / "resume.bin", "abc");
    ProgressTracker progress;
    progress.FileStarted(0, 6);
    const auto sink =
        FileSink::Open(root_ / "resume.bin", 3, 6, progress, 2);
    ASSERT_TRUE(sink) << sink.error().message;
    ASSERT_TRUE((*sink)->Consume(
        std::as_bytes(std::span(std::string_view("def")))));
    ASSERT_TRUE((*sink)->Finish());
    EXPECT_EQ(ReadFile(root_ / "resume.bin"), "abcdef");
    EXPECT_EQ(progress.Snapshot().bytes_done, 6u);
}

TEST_F(FsSafetyTest, FileSinkRejectsOverflowAndShortWrite)
{
    ProgressTracker progress;
    progress.FileStarted(0, 4);
    const auto sink = FileSink::Open(root_ / "short.bin", 0, 4, progress, 4);
    ASSERT_TRUE(sink) << sink.error().message;
    EXPECT_FALSE((*sink)->Consume(
        std::as_bytes(std::span(std::string_view("toolong")))));
    EXPECT_FALSE((*sink)->Finish());
}

TEST_F(FsSafetyTest, DigestStoreRoundTrip)
{
    const fs::path path = root_ / "digest.bin";
    std::vector<ChunkDigest> slots;
    bool fresh = false;
    std::string error;
    DigestStore store;
    ASSERT_TRUE(store.Open(path.string(), 4, 2, slots, error, fresh))
        << error;
    EXPECT_TRUE(fresh);
    ChunkDigest digest{};
    digest[0] = std::byte{7};
    ASSERT_TRUE(store.Write(1, digest, error)) << error;
    ASSERT_TRUE(store.Sync(error)) << error;

    std::vector<ChunkDigest> reopened;
    DigestStore second;
    ASSERT_TRUE(second.Open(path.string(), 4, 2, reopened, error, fresh))
        << error;
    EXPECT_FALSE(fresh);
    EXPECT_EQ(reopened[1], digest);
}

TEST_F(FsSafetyTest, DurableStoreMarksAndClears)
{
    const fs::path path = root_ / "durable.bin";
    std::string error;
    DurableStore store;
    ASSERT_TRUE(store.Open(path.string(), 4, error)) << error;
    EXPECT_FALSE(store.IsDurable(2));
    ASSERT_TRUE(store.Mark({2, 3}, error)) << error;
    EXPECT_TRUE(store.IsDurable(2));
    EXPECT_TRUE(store.IsDurable(3));
    ASSERT_TRUE(store.Clear({2}, error)) << error;
    EXPECT_FALSE(store.IsDurable(2));
    ASSERT_TRUE(store.Reset(error)) << error;
    EXPECT_FALSE(store.IsDurable(3));
}

TEST_F(FsSafetyTest, DigestQueueClosesAndDrains)
{
    DigestQueue queue(2);
    DigestRecord first;
    first.chunk = 1;
    DigestRecord second;
    second.chunk = 2;
    EXPECT_TRUE(queue.Push(first));
    EXPECT_TRUE(queue.Push(second));
    queue.Close();
    DigestRecord out;
    EXPECT_TRUE(queue.Pop(out));
    EXPECT_EQ(out.chunk, 1u);
    EXPECT_TRUE(queue.Pop(out));
    EXPECT_EQ(out.chunk, 2u);
    EXPECT_FALSE(queue.Pop(out));
}

TEST_F(FsSafetyTest, PublisherMergesExistingTarget)
{
    const fs::path staging = root_ / "publish.stage";
    const fs::path target = root_ / "publish.target";
    WriteFile(staging / "new.txt", "new");
    WriteFile(target / "keep.txt", "keep");

    std::string error;
    ASSERT_TRUE(PublishExtracted(staging, target, error)) << error;
    EXPECT_EQ(ReadFile(target / "new.txt"), "new");
    EXPECT_EQ(ReadFile(target / "keep.txt"), "keep");
    EXPECT_FALSE(fs::exists(staging));
    EXPECT_FALSE(fs::exists(root_ / "publish.target.merge.tmp"));
}

TEST_F(FsSafetyTest, PublisherRejectsSymlinkTarget)
{
    const fs::path staging = root_ / "publish2.stage";
    WriteFile(staging / "new.txt", "new");
    fs::create_directory(root_ / "outside");
    std::error_code ec;
    fs::create_directory_symlink(root_ / "outside", root_ / "publish2.target",
                                 ec);
    ASSERT_FALSE(ec);

    std::string error;
    EXPECT_FALSE(PublishExtracted(staging, root_ / "publish2.target", error));
    EXPECT_NE(error.find("symlink"), std::string::npos) << error;
}

} // namespace
