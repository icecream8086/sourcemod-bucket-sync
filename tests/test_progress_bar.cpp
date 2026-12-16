#include "bucket_sync/extension/progress_bar.h"

#include <iostream>
#include <string>

int main()
{
    if (bucket_sync::FormatProgressBar(0.0, 10) != "[>---------]")
        return 1;
    if (bucket_sync::FormatProgressBar(50.0, 10) != "[#####>----]")
        return 1;
    if (bucket_sync::FormatProgressBar(100.0, 10) != "[##########]")
        return 1;
    if (bucket_sync::FormatProgressBar(-5.0, 10) != "[>---------]")
        return 1;
    if (bucket_sync::FormatProgressBar(200.0, 10) != "[##########]")
        return 1;
    if (bucket_sync::FormatProgressBar(42.0, 4).size() != 6)
        return 1;

    std::cout << "progress bar tests passed\n";
    return 0;
}
