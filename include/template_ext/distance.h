#pragma once

#include <cstddef>
#include <cstdint>
#include <span>

namespace template_ext
{
// Compile-time sanity checks: catch type/ABI drift early.
static_assert(sizeof(float) == 4, "float must be IEEE-754 single precision");
static_assert(sizeof(std::size_t) >= 4, "size_t too small");
#if defined(TEMPLATE_EXPECT_POINTER_BITS)
static_assert(sizeof(void *) * 8 == TEMPLATE_EXPECT_POINTER_BITS,
              "pointer width does not match TEMPLATE_ARCH");
#endif

// Contract (SoA layout: one array per component, `count` elements each):
//   for i in [0, count):
//     out[i] = sqrt((ax[i]-bx[i])^2 + (ay[i]-by[i])^2 + (az[i]-bz[i])^2)
//   valid inputs only; count == 0 is a no-op.
using DistanceBatchFn = bool (*)(std::span<const float> ax,
                                 std::span<const float> ay,
                                 std::span<const float> az,
                                 std::span<const float> bx,
                                 std::span<const float> by,
                                 std::span<const float> bz,
                                 std::span<float> out, std::size_t count);

constexpr std::size_t MaxDistanceBatch()
{
    return static_cast<std::size_t>(-1) / 3;
}

// Fool-proof boundary: rejects null pointers for non-empty batches and
// `count * 3` overflow before any dereference.
inline bool ValidDistanceBatch(std::span<const float> ax,
                               std::span<const float> ay,
                               std::span<const float> az,
                               std::span<const float> bx,
                               std::span<const float> by,
                               std::span<const float> bz,
                               std::span<float> out, std::size_t count)
{
    if (count > MaxDistanceBatch())
        return false;
    if (count == 0)
        return true;
    return ax.size() >= count && ay.size() >= count && az.size() >= count &&
           bx.size() >= count && by.size() >= count && bz.size() >= count &&
           out.size() >= count;
}

bool DistanceBatchScalar(std::span<const float> ax, std::span<const float> ay,
                         std::span<const float> az,
                         std::span<const float> bx,
                         std::span<const float> by,
                         std::span<const float> bz,
                         std::span<float> out, std::size_t count);

bool DistanceBatchAVX2(std::span<const float> ax, std::span<const float> ay,
                       std::span<const float> az,
                       std::span<const float> bx,
                       std::span<const float> by,
                       std::span<const float> bz,
                       std::span<float> out, std::size_t count);

struct CpuFeatures
{
    bool sse42 = false;
    bool avx2 = false;
    bool osxsave = false;
};

CpuFeatures DetectCpuFeatures();

// One-time cached selection for hot paths: no CPUID per call, and the
// function pointer is initialized before worker threads start.
DistanceBatchFn DefaultDistanceBatchFn();

// Selection rule (mirrored in verify/verify_dispatch.py):
//   forceScalar              -> scalar
//   features.avx2 && osxsave -> avx2
//   otherwise                -> scalar
DistanceBatchFn SelectDistanceBatchFn(const CpuFeatures &features,
                                      bool forceScalar = false);
}
