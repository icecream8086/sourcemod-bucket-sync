#include "json_support.h"

#include <cstddef>
#include <cstdint>
#include <string_view>

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t *data,
                                      std::size_t size)
{
    bucket_sync::HttpResponse response;
    response.body.assign(reinterpret_cast<const char *>(data), size);
    const bucket_sync::Result<bucket_sync::Json> parsed =
        bucket_sync::ParseJsonBody(response, "fuzz");
    if (!parsed)
        return 0;

    static constexpr std::string_view names[] = {
        "response", "publishedfiledetails", "result", "file_url",
        "publishedfileid", "sortorder", "children", "title", "file_size",
        "filename", "file_type", "collectiondetails",
    };
    const bucket_sync::Json &root = *parsed;
    for (const std::string_view name : names)
    {
        const bucket_sync::Json *field = bucket_sync::JsonField(root, name);
        if (field == nullptr)
            continue;
        (void)bucket_sync::JsonString(*field);
        (void)bucket_sync::JsonUint(*field);
        if (field->is_array())
        {
            for (const bucket_sync::Json &candidate : *field)
            {
                for (const std::string_view child : names)
                {
                    const bucket_sync::Json *nested =
                        bucket_sync::JsonField(candidate, child);
                    if (nested == nullptr)
                        continue;
                    (void)bucket_sync::JsonString(*nested);
                    (void)bucket_sync::JsonUint(*nested);
                }
            }
        }
    }
    return 0;
}
