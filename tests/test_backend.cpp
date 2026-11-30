#include "bucket_sync/backend.h"

#include <iostream>
#include <string>

int main()
{
    bucket_sync::StorageConfig unsupported;
    unsupported.type = "ftp";
    std::string error;
    auto backend = bucket_sync::CreateBackend(unsupported, error);
    if (backend != nullptr || error.empty())
    {
        std::cerr << "FAIL: unsupported backend accepted\n";
        return 1;
    }

    std::cout << "backend tests passed\n";
    return 0;
}
