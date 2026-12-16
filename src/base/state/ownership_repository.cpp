#include "bucket_sync/ownership_repository.h"

#include <string>
#include <utility>

namespace bucket_sync
{

Result<StateStore> OwnershipRepository::LoadState() const
{
    if (!HasPath())
        return Fail(ErrorKind::InvalidArgument,
                    "ownership state path is empty");
    StateStore state(state_path_);
    std::string error;
    if (!state.Load(error))
        return Fail(ErrorKind::Io, "cannot read state manifest: " + error);
    return state;
}

Result<void> OwnershipRepository::SaveState(const StateStore &state) const
{
    if (!HasPath())
        return Fail(ErrorKind::InvalidArgument,
                    "ownership state path is empty");
    std::string error;
    if (!state.Save(error))
        return Fail(ErrorKind::Io, "cannot write state manifest: " + error);
    return {};
}

Result<StateStore::ArchiveEntries>
OwnershipRepository::LoadArchiveManifest(
    const std::filesystem::path &target) const
{
    if (!HasPath())
        return Fail(ErrorKind::InvalidArgument,
                    "ownership state path is empty");
    StateStore::ArchiveEntries entries;
    std::string error;
    if (!Manifests().Load(target, entries, error))
    {
        return Fail(ErrorKind::Io,
                    "cannot read archive manifest for " + target.string() +
                        ": " + error);
    }
    return entries;
}

Result<void> OwnershipUnitOfWork::Open()
{
    if (opened_)
        return {};
    if (!repository_.HasPath())
    {
        state_ = StateStore{};
        opened_ = true;
        return {};
    }
    Result<StateStore> loaded = repository_.LoadState();
    if (!loaded)
        return tl::make_unexpected(loaded.error());
    state_ = std::move(*loaded);
    opened_ = true;
    return {};
}

Result<void> OwnershipUnitOfWork::Commit()
{
    if (!opened_)
        return Fail(ErrorKind::Internal,
                    "ownership unit of work is not open");
    if (!repository_.HasPath())
        return {};
    return repository_.SaveState(state_);
}

} // namespace bucket_sync
