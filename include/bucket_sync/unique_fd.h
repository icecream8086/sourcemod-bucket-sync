#pragma once

#include "bucket_sync/platform/file_io.h"

namespace bucket_sync
{

// Compatibility name for platform::FileHandle. The old POSIX fd ownership
// implementation has moved behind the platform FileIo port.
using UniqueFd = platform::FileHandle;

} // namespace bucket_sync
