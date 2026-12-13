#include "template_ext/distance.h"

#include <cstdlib>
#include <cstring>

#if defined(__x86_64__) || defined(__i386__)
#include <cpuid.h>
#endif

namespace template_ext
{
namespace
{
#if defined(__x86_64__) || defined(__i386__)
std::uint64_t ReadXcr0()
{
    std::uint32_t low = 0;
    std::uint32_t high = 0;
    __asm__ volatile("xgetbv" : "=a"(low), "=d"(high) : "c"(0));
    return (static_cast<std::uint64_t>(high) << 32) | low;
}
#endif
} // namespace

CpuFeatures DetectCpuFeatures()
{
    CpuFeatures features;
#if defined(__x86_64__) || defined(__i386__)
    unsigned int eax = 0, ebx = 0, ecx = 0, edx = 0;
    if (!__get_cpuid(1, &eax, &ebx, &ecx, &edx))
        return features;

    features.sse42 = (ecx & (1u << 20)) != 0;
    const bool osxsave = (ecx & (1u << 27)) != 0;
    const bool avx = (ecx & (1u << 28)) != 0;

    // OSXSAVE alone is not enough: the OS must also enable XMM+YMM state in
    // XCR0, otherwise AVX2 instructions fault with #UD.
    bool ymm_enabled = false;
    if (osxsave && avx)
    {
        const std::uint64_t xcr0 = ReadXcr0();
        ymm_enabled = (xcr0 & 0x6) == 0x6;
    }
    features.osxsave = ymm_enabled;

    if (__get_cpuid_max(0, nullptr) >= 7)
    {
        __cpuid_count(7, 0, eax, ebx, ecx, edx);
        features.avx2 = ((ebx & (1u << 5)) != 0) && ymm_enabled;
    }
#endif
    return features;
}

DistanceBatchFn DefaultDistanceBatchFn()
{
    static const DistanceBatchFn selected = [] {
        return SelectDistanceBatchFn(DetectCpuFeatures());
    }();
    return selected;
}

DistanceBatchFn SelectDistanceBatchFn(const CpuFeatures &features,
                                      bool forceScalar)
{
    if (forceScalar)
        return &DistanceBatchScalar;
    if (features.avx2 && features.osxsave)
        return &DistanceBatchAVX2;
    return &DistanceBatchScalar;
}
} // namespace template_ext
