#include "bucket_sync/http.h"

namespace bucket_sync
{

Result<std::unique_ptr<HttpTransport>> MakeCurlHttpTransport()
{
    return Fail("libcurl support is not built into this binary");
}

bool HttpTransportAvailable() noexcept { return false; }

} // namespace bucket_sync
