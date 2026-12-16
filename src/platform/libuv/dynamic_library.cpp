#include "bucket_sync/platform/dynamic_library.h"

#include <uv.h>

#include <string>

#if defined(_WIN32)
#include <windows.h>
#else
#include <dlfcn.h>
#endif

namespace bucket_sync::platform
{
namespace
{

std::string Utf8Path(const std::filesystem::path &path)
{
#if defined(_WIN32)
    const std::u8string text = path.u8string();
    return std::string(reinterpret_cast<const char *>(text.data()), text.size());
#else
    return path.string();
#endif
}

} // namespace

struct DynamicLibrary::Impl
{
    uv_lib_t library{};
    bool opened = false;

    ~Impl()
    {
        if (opened)
            uv_dlclose(&library);
    }
};

DynamicLibrary::DynamicLibrary() = default;
DynamicLibrary::DynamicLibrary(std::unique_ptr<Impl> impl)
    : impl_(std::move(impl))
{
}
DynamicLibrary::~DynamicLibrary() = default;
DynamicLibrary::DynamicLibrary(DynamicLibrary &&) noexcept = default;
DynamicLibrary &DynamicLibrary::operator=(DynamicLibrary &&) noexcept = default;

Result<DynamicLibrary> DynamicLibrary::Open(const std::filesystem::path &path)
{
    auto impl = std::make_unique<Impl>();
    const std::string name = Utf8Path(path);
    const int result = uv_dlopen(name.c_str(), &impl->library);
    if (result < 0)
    {
        const char *message = uv_dlerror(&impl->library);
        return Fail(ErrorKind::Io,
                    "cannot load " + path.string() + ": " +
                        (message ? message : "unknown error"));
    }
    impl->opened = true;
    return DynamicLibrary(std::move(impl));
}

Result<void *> DynamicLibrary::Symbol(std::string_view name) const
{
    if (!impl_ || !impl_->opened)
        return Fail(ErrorKind::InvalidArgument, "dynamic library is not open");
    const std::string key(name);
    void *symbol = nullptr;
    const int result = uv_dlsym(&impl_->library, key.c_str(), &symbol);
    if (result < 0 || symbol == nullptr)
    {
        const char *message = uv_dlerror(&impl_->library);
        return Fail(ErrorKind::NotFound,
                    "missing symbol " + key + ": " +
                        (message ? message : "not found"));
    }
    return symbol;
}

bool DynamicLibrary::Valid() const noexcept
{
    return impl_ && impl_->opened;
}

Result<std::filesystem::path> CurrentModulePath(const void *address)
{
#if defined(_WIN32)
    (void)address;
    return Fail(ErrorKind::NotFound,
                "current module path is not implemented on Windows yet");
#else
    Dl_info info{};
    if (dladdr(address, &info) == 0 || info.dli_fname == nullptr)
        return Fail(ErrorKind::NotFound,
                    "cannot resolve current shared module path");
    return std::filesystem::path(info.dli_fname);
#endif
}

} // namespace bucket_sync::platform
