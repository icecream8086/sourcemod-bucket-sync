#include "bucket_sync/extension/status_view.h"

#include <iostream>
#include <string_view>

namespace
{

int g_failures = 0;

void Check(bool condition, std::string_view what)
{
    if (!condition)
    {
        std::cerr << "FAIL: " << what << '\n';
        ++g_failures;
    }
}

} // namespace

int main()
{
    bucket_sync::StatusViewModel view;
    view.progress.state = bucket_sync::SyncState::Running;
    view.progress.bytes_total = 2048;
    view.progress.bytes_done = 1024;
    view.progress.files_total = 2;
    view.progress.files_done = 1;
    view.progress.current_file = 1;
    view.progress.current_file_bytes_total = 1024;
    view.progress.current_file_bytes_done = 512;
    view.current_key = "maps/test.vpk";

    char status[512]{};
    bucket_sync::StatusView::RenderStatus(view, status, sizeof(status));
    Check(std::string_view(status).find("overall") != std::string_view::npos,
          "status view renders overall progress");
    Check(std::string_view(status).find("running") != std::string_view::npos,
          "status view renders state");

    char current[512]{};
    bucket_sync::StatusView::RenderCurrentStatus(view, current, sizeof(current));
    Check(std::string_view(current).find("maps/test.vpk") !=
              std::string_view::npos,
          "current status renders current key");

    bucket_sync::FileStatusViewModel file;
    file.index = 1;
    file.available = true;
    file.source = "maps/test.vpk";
    file.destination = "addons/test.vpk";
    file.local_exists = true;
    file.local_size = 2048;
    file.renamed = true;
    file.sync_enabled = true;
    char file_status[512]{};
    Check(bucket_sync::StatusView::RenderFileStatus(file, file_status,
                                                    sizeof(file_status)) == 1,
          "file status renderer accepts view model");
    Check(std::string_view(file_status).find("addons/test.vpk") !=
              std::string_view::npos,
          "file status renders destination");

    bucket_sync::FileStatusViewModel missing;
    missing.index = 9;
    char missing_status[64]{};
    Check(bucket_sync::StatusView::RenderFileStatus(
              missing, missing_status, sizeof(missing_status)) == 0,
          "missing file status returns unavailable");

    if (g_failures != 0)
    {
        std::cerr << g_failures << " test(s) failed\n";
        return 1;
    }
    std::cout << "status view tests passed\n";
    return 0;
}
