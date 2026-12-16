#pragma once

#include <cstddef>
#include <mutex>
#include <string>
#include <string_view>

#include "template_ext/async_log.h"

namespace bucket_sync
{

// Extension diagnostics: async file log plus the last-error string exposed to
// SourcePawn. Kept out of the SDK lifecycle/controller class.
class Diagnostics
{
public:
    bool Start(const char *path, unsigned queue_size = 4096);
    void Stop();

    void Info(std::string_view message);
    void Error(std::string_view message);

    void LastError(char *buffer, std::size_t maxlen) const;

private:
    mutable std::mutex mutex_;
    std::string last_error_;
    template_ext::AsyncLog log_;
};

} // namespace bucket_sync
