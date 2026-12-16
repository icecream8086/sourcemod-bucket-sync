#include "bucket_sync/result.h"

#include <iostream>
#include <string>

namespace
{
bucket_sync::Result<int> Parse(bool ok)
{
    if (!ok)
        return bucket_sync::Fail("bad input", 3, 4);
    return 42;
}
} // namespace

int main()
{
    const auto good = Parse(true);
    if (!good || *good != 42)
        return 1;

    const auto bad = Parse(false);
    if (bad || bad.error().Format() != "bad input (line 3, column 4)")
        return 1;
    const auto timeout =
        bucket_sync::Result<int>(bucket_sync::Fail(bucket_sync::ErrorKind::Timeout, "timed out"));
    if (timeout || timeout.error().kind != bucket_sync::ErrorKind::Timeout)
        return 1;

    std::cout << "result tests passed\n";
    return 0;
}
