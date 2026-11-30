#include "bucket_sync/url_codec.h"

#include "ada.h"

#include <cctype>

namespace bucket_sync
{
namespace
{

int HexValue(char c)
{
    if (c >= '0' && c <= '9')
        return c - '0';
    if (c >= 'a' && c <= 'f')
        return c - 'a' + 10;
    if (c >= 'A' && c <= 'F')
        return c - 'A' + 10;
    return -1;
}

} // namespace

bool DecodeUrlKey(std::string_view input, std::string &output, std::string &error)
{
    const auto percent = input.find('%');
    if (percent == std::string_view::npos)
    {
        output.assign(input);
        return true;
    }

    for (std::size_t i = percent; i < input.size(); ++i)
    {
        if (input[i] != '%')
            continue;
        if (i + 2 >= input.size() || HexValue(input[i + 1]) < 0 ||
            HexValue(input[i + 2]) < 0)
        {
            error = "invalid URL escape at byte " + std::to_string(i);
            return false;
        }
    }

    output = ada::unicode::percent_decode(input, percent);
    return true;
}

std::string EncodeUrlPathSegment(std::string_view input)
{
    return ada::unicode::percent_encode(input, ada::character_sets::PATH_PERCENT_ENCODE);
}

} // namespace bucket_sync
