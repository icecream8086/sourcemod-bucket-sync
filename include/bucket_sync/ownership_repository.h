#pragma once

#include "bucket_sync/archive_manifest.h"
#include "bucket_sync/result.h"
#include "bucket_sync/state_store.h"

#include <filesystem>
#include <utility>

namespace bucket_sync
{

// Single application-facing boundary for the two ownership stores. StateStore
// remains the idempotency/cache index; ArchiveManifestStore remains the proof
// of archive ownership. Callers no longer derive either path by hand.
class OwnershipRepository
{
public:
    OwnershipRepository() = default;
    explicit OwnershipRepository(std::filesystem::path state_path)
        : state_path_(std::move(state_path))
    {
    }

    [[nodiscard]] bool HasPath() const noexcept
    {
        return !state_path_.empty();
    }

    [[nodiscard]] const std::filesystem::path &StatePath() const noexcept
    {
        return state_path_;
    }

    [[nodiscard]] ArchiveManifestStore Manifests() const
    {
        return ArchiveManifestStore(
            ArchiveManifestDirectory(state_path_));
    }

    [[nodiscard]] Result<StateStore> LoadState() const;
    [[nodiscard]] Result<void> SaveState(const StateStore &state) const;

    [[nodiscard]] Result<StateStore::ArchiveEntries>
    LoadArchiveManifest(const std::filesystem::path &target) const;

private:
    std::filesystem::path state_path_;
};

// Staging boundary for one maintenance/application operation. Mutations stay
// in memory until Commit(); a failed operation can simply be discarded.
class OwnershipUnitOfWork
{
public:
    explicit OwnershipUnitOfWork(OwnershipRepository repository)
        : repository_(std::move(repository)),
          manifests_(repository_.Manifests())
    {
    }

    [[nodiscard]] Result<void> Open();
    [[nodiscard]] bool HasPath() const noexcept
    {
        return repository_.HasPath();
    }
    [[nodiscard]] StateStore &State() noexcept { return state_; }
    [[nodiscard]] const ArchiveManifestStore &Manifests() const noexcept
    {
        return manifests_;
    }
    [[nodiscard]] Result<StateStore::ArchiveEntries>
    LoadArchiveManifest(const std::filesystem::path &target) const
    {
        return repository_.LoadArchiveManifest(target);
    }
    [[nodiscard]] Result<void> Commit();

private:
    OwnershipRepository repository_;
    StateStore state_;
    ArchiveManifestStore manifests_;
    bool opened_ = false;
};

} // namespace bucket_sync
