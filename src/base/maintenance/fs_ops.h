#pragma once

#include <array>
#include <cstddef>
#include <filesystem>
#include <string>
#include <string_view>

namespace bucket_sync::maintenance_internal
{

std::array<std::filesystem::path, 4>
PartialSidecars(const std::filesystem::path &target);

bool IsRemotePartKey(std::string_view key);

std::size_t RemoveSidecar(const std::filesystem::path &path,
                          std::string &error);

std::size_t RemoveExtractionStaging(const std::filesystem::path &staging,
                                    std::string &error);

bool IsUnderRoot(const std::filesystem::path &root,
                 const std::filesystem::path &path);

bool IsSafeRemovePath(const std::filesystem::path &target,
                      const std::filesystem::path &path);

} // namespace bucket_sync::maintenance_internal
