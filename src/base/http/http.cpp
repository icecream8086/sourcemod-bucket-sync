#include "bucket_sync/http.h"

#include <cctype>

namespace bucket_sync
{

std::string FormUrlEncode(std::string_view value)
{
    static constexpr std::string_view kHex = "0123456789ABCDEF";
    std::string out;
    out.reserve(value.size());
    for (const char c : value)
    {
        const unsigned char uc = static_cast<unsigned char>(c);
        if ((uc >= 'a' && uc <= 'z') || (uc >= 'A' && uc <= 'Z') ||
            (uc >= '0' && uc <= '9') || c == '-' || c == '_' || c == '.' ||
            c == '~')
        {
            out.push_back(c);
        }
        else if (c == ' ')
        {
            out.push_back('+');
        }
        else
        {
            out.push_back('%');
            out.push_back(kHex[static_cast<unsigned int>(uc) >> 4u]);
            out.push_back(kHex[static_cast<unsigned int>(uc) & 0x0fu]);
        }
    }
    return out;
}

} // namespace bucket_sync
