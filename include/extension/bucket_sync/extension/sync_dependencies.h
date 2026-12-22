#pragma once

#include "bucket_sync/ownership_repository.h"

#include <filesystem>
#include <functional>
#include <memory>
#include <string>
#include <string_view>

namespace bucket_sync
{

class StorageBackend;
class HttpTransport;
class RemoteResolver;
struct StorageConfig;
struct RemoteConfig;

// Ports supplied by the composition root. Application code never constructs
// OpenDAL, libcurl or the Steam resolver directly.
struct SyncDependencies
{
    using BackendFactory =
        std::function<Result<std::unique_ptr<StorageBackend>>(
            const StorageConfig &)>;
    using HttpFactory =
        std::function<Result<std::unique_ptr<HttpTransport>>()>;
    using ResolverFactory = std::function<std::unique_ptr<RemoteResolver>(
        HttpTransport &, RemoteConfig, std::function<void(std::string_view)>)>;
    using OwnershipFactory =
        std::function<OwnershipRepository(std::filesystem::path)>;

    BackendFactory make_backend;
    HttpFactory make_http;
    ResolverFactory make_resolver;
    OwnershipFactory make_ownership;
};

} // namespace bucket_sync
