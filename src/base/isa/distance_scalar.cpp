#include "template_ext/distance.h"

#include <cmath>

namespace template_ext
{
bool DistanceBatchScalar(std::span<const float> ax, std::span<const float> ay,
                         std::span<const float> az,
                         std::span<const float> bx,
                         std::span<const float> by,
                         std::span<const float> bz,
                         std::span<float> out, std::size_t count)
{
    if (!ValidDistanceBatch(ax, ay, az, bx, by, bz, out, count))
        return false;
    for (std::size_t i = 0; i < count; ++i)
    {
        const float dx = ax[i] - bx[i];
        const float dy = ay[i] - by[i];
        const float dz = az[i] - bz[i];
        out[i] = std::sqrt(dx * dx + dy * dy + dz * dz);
    }
    return true;
}
} // namespace template_ext
