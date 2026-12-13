#pragma once

#include <filesystem>

namespace bucket_sync
{

enum class DestinationKind
{
    File,
    Directory,
};

struct Destination
{
    std::filesystem::path path; // relative to SyncOptions::root
    DestinationKind kind = DestinationKind::File;
    bool renamed = false; // file basename differs from the source basename
};

} // namespace bucket_sync
