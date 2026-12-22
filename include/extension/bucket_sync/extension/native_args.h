#pragma once

#include <sp_vm_api.h>

namespace bucket_sync
{

// Native char[] arguments are SourcePawn local addresses. Casting
// params[N] directly to char* is wrong and can SIGSEGV inside libc.
[[nodiscard]] inline char *NativeString(IPluginContext *context, cell_t local)
{
    cell_t *address = nullptr;
    if (context == nullptr ||
        context->LocalToPhysAddr(local, &address) != SP_ERROR_NONE ||
        address == nullptr)
        return nullptr;
    return reinterpret_cast<char *>(address);
}

} // namespace bucket_sync
