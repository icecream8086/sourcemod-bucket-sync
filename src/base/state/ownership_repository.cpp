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
    Result<void> loaded = state.Load();
    if (!loaded)
    {
        Error error = loaded.error();
        error.message = "cannot read state manifest: " + error.message;
        return Fail(std::move(error));
    }
    return state;
}

Result<void> OwnershipRepository::SaveState(const StateStore &state) const
{
    if (!HasPath())
        return Fail(ErrorKind::InvalidArgument,
                    "ownership state path is empty");
    Result<void> saved = state.Save();
    if (!saved)
    {
        Error error = saved.error();
        error.message = "cannot write state manifest: " + error.message;
        return Fail(std::move(error));
    }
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
