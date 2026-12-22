#pragma once

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <string>

namespace bucket_sync
{

// Small, dependency-free progress bar. Terminal progress libraries (indicators,
// rang, ...) write ANSI to stdout, which SourceMod's console/log does not use;
// this returns a plain string the plugin can print with ReplyToCommand.
[[nodiscard]] inline std::string FormatProgressBar(double percent,
                                                   std::size_t width = 24,
                                                   char fill = '#',
                                                   char empty = '-')
{
    if (!std::isfinite(percent))
        percent = 0.0;
    percent = std::clamp(percent, 0.0, 100.0);
    if (width < 4)
        width = 4;

    const std::size_t filled = static_cast<std::size_t>(
        std::lround((percent / 100.0) * static_cast<double>(width)));
    const std::size_t body = std::min(filled, width);

    std::string bar = "[";
    bar.reserve(width + 3);
    for (std::size_t i = 0; i < width; ++i)
    {
        if (i < body)
            bar.push_back(fill);
        else if (i == body && body < width)
            bar.push_back('>');
        else
            bar.push_back(empty);
    }
    bar.push_back(']');
    return bar;
}

} // namespace bucket_sync
