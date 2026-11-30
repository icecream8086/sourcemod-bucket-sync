#pragma once

#include <cstdint>

namespace template_ext
{
// Stable cross-frame entity identity for SourceMod extensions.
// Never store CBaseEntity* or edict_t* across callbacks; store (index, serial)
// and revalidate before use.
struct EntityRef
{
    std::uint32_t index = 0;
    std::uint32_t serial = 0;

    bool operator==(const EntityRef &other) const
    {
        return index == other.index && serial == other.serial;
    }
    bool operator!=(const EntityRef &other) const { return !(*this == other); }
};
}
