#pragma once

#include "bucket_sync/result.h"

#include <filesystem>
#include <memory>
#include <string_view>

namespace bucket_sync::platform
{

// Thin RAII port over uv_dlopen/uv_dlsym. Implementations are the only code
// that knows whether the host OS uses dlopen or LoadLibrary.
class DynamicLibrary
{
public:
    DynamicLibrary();
    ~DynamicLibrary();
    DynamicLibrary(const DynamicLibrary &) = delete;
    DynamicLibrary &operator=(const DynamicLibrary &) = delete;
    DynamicLibrary(DynamicLibrary &&) noexcept;
    DynamicLibrary &operator=(DynamicLibrary &&) noexcept;

    [[nodiscard]] static Result<DynamicLibrary>
    Open(const std::filesystem::path &path);
[[nodiscard]] Result<void *> Symbol(std::string_view name) const;
[[nodiscard]] bool Valid() const noexcept;

private:
    struct Impl;
    explicit DynamicLibrary(std::unique_ptr<Impl> impl);
    std::unique_ptr<Impl> impl_;
};

// Best-effort path of the shared module containing `address` (used to find a
// co-located native library next to the extension). The Windows adapter can
// implement this with GetModuleHandleExW/GetModuleFileNameW later.
[[nodiscard]] Result<std::filesystem::path>
CurrentModulePath(const void *address);

} // namespace bucket_sync::platform
