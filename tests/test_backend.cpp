#include "bucket_sync/backend.h"

#include <iostream>
#include <string>

int main()
{
    bucket_sync::StorageConfig unsupported;
    unsupported.type = "ftp";
    auto backend = bucket_sync::CreateBackend(unsupported);
    if (backend || backend.error().message.find("unsupported") ==
                       std::string::npos ||
        backend.error().kind != bucket_sync::ErrorKind::InvalidArgument)
    {
        std::cerr << "FAIL: unsupported backend accepted\n";
        return 1;
    }

    std::cout << "backend tests passed\n";
    return 0;
}
