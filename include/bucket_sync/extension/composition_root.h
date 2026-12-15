#pragma once

#include "bucket_sync/extension/sync_dependencies.h"

namespace bucket_sync
{

// The only place that knows concrete OpenDAL/libcurl/resolver implementations.
[[nodiscard]] SyncDependencies MakeDefaultSyncDependencies();

} // namespace bucket_sync
