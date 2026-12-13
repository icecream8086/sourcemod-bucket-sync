#include "template_ext/async_log.h"

#include <cstdint>
#include <cstdio>
#include <iostream>
#include <filesystem>
#include <fstream>
#include <string>

namespace
{
int g_Failures = 0;

void Check(bool condition, const char *what)
{
    if (!condition)
    {
        std::cerr << "FAIL: " << what << '\n';
        ++g_Failures;
    }
}
}

int main()
{
    const std::filesystem::path base = std::filesystem::temp_directory_path();
    const std::filesystem::path path =
        base / ("template_async_log_" +
                std::to_string(reinterpret_cast<std::uintptr_t>(&base)) + ".log");
    std::filesystem::remove(path);

    {
        template_ext::AsyncLog log;
        Check(!log.Ready(), "logger starts stopped");
        log.Info("before-start");
        log.Flush();

        template_ext::AsyncLogConfig config;
        config.path = path.string();
        config.queue_size = 64;
        config.level = template_ext::LogLevel::Info;
        Check(log.Start(config), "start succeeds");
        Check(log.Ready(), "logger is ready");

        log.Info("hello async");
        log.Warn("warn async");
        log.Error("error async");
        log.Flush();
        log.Stop();
        Check(!log.Ready(), "logger stops");
    }

    {
        std::ifstream file(path, std::ios::binary);
        Check(static_cast<bool>(file), "log file exists");
        const std::string contents((std::istreambuf_iterator<char>(file)),
                                   std::istreambuf_iterator<char>());
        Check(contents.find("hello async") != std::string::npos,
              "info message written");
        Check(contents.find("warn async") != std::string::npos,
              "warn message written");
        Check(contents.find("before-start") == std::string::npos,
              "message before Start is ignored");
    }
    std::filesystem::remove(path);

    {
        template_ext::AsyncLog log;
        const std::filesystem::path blocker =
            base / "template_async_log_blocker";
        {
            std::ofstream file(blocker, std::ios::binary);
            file << "not a directory";
        }
        template_ext::AsyncLogConfig bad;
        bad.path = (blocker / "x.log").string();
        Check(!log.Start(bad), "invalid path fails without throwing");
        Check(!log.Ready(), "failed start leaves logger stopped");
        std::filesystem::remove(blocker);
    }

    if (g_Failures != 0)
    {
        std::printf("%d failure(s)\n", g_Failures);
        return 1;
    }
    std::printf("async log tests passed\n");
    return 0;
}
