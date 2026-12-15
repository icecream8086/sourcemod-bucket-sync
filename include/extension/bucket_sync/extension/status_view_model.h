#pragma once

#include "bucket_sync/progress.h"

#include <cstdint>
#include <string>

namespace bucket_sync
{

// Read-only data consumed by formatting code. Views must not reach into
// ConfigStore, ProgressTracker or the filesystem directly.
struct StatusViewModel
{
    ProgressSnapshot progress;
    std::string current_key;
};

struct FileStatusViewModel
{
    int index = 0;
    bool available = false;
    std::string source;
    std::string destination;
    bool local_exists = false;
    std::uint64_t local_size = 0;
    bool partial_exists = false;
    std::uint64_t partial_size = 0;
    bool renamed = false;
    bool sync_enabled = false;
};

} // namespace bucket_sync
