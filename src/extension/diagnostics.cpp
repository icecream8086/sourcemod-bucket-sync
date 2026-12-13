#include "bucket_sync/extension/diagnostics.h"

#include <cstdio>

namespace bucket_sync
{

bool Diagnostics::Start(const char *path, unsigned queue_size)
{
    template_ext::AsyncLogConfig config;
    config.path = path;
    config.queue_size = queue_size;
    config.level = template_ext::LogLevel::Info;
    return log_.Start(config);
}

void Diagnostics::Stop()
{
    log_.Stop();
}

void Diagnostics::Info(std::string_view message)
{
    log_.Info(message);
}

void Diagnostics::Error(std::string_view message)
{
    {
        std::lock_guard lock(mutex_);
        last_error_ = std::string(message);
    }
    log_.Error(message);
}

void Diagnostics::LastError(char *buffer, std::size_t maxlen) const
{
    std::lock_guard lock(mutex_);
    std::snprintf(buffer, maxlen, "%s", last_error_.c_str());
}

} // namespace bucket_sync
