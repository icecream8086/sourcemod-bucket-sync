#include "bucket_sync/extension/composition_root.h"

#include "bucket_sync/backend.h"
#include "bucket_sync/http.h"
#include "bucket_sync/remote.h"

#include <utility>

namespace bucket_sync
{

SyncDependencies MakeDefaultSyncDependencies()
{
    return SyncDependencies{
        [](const StorageConfig &config, std::string &error) {
            return CreateBackend(config, error);
        },
        [](std::string &error) { return MakeCurlHttpTransport(error); },
        [](HttpTransport &http, RemoteConfig config,
           std::function<void(std::string_view)> logger) {
            return MakeRemoteResolver(http, std::move(config),
                                      std::move(logger));
        },
        [](std::filesystem::path state_path) {
            return OwnershipRepository(std::move(state_path));
        }};
}

} // namespace bucket_sync
