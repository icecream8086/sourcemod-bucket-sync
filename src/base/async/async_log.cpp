#include "template_ext/async_log.h"

#include <memory>
#include <string>

#include <spdlog/async_logger.h>
#include <spdlog/common.h>
#include <spdlog/details/thread_pool.h>
#include <spdlog/sinks/basic_file_sink.h>

namespace template_ext
{
namespace
{
spdlog::level::level_enum ToSpdlog(LogLevel level)
{
    switch (level)
    {
    case LogLevel::Trace:
        return spdlog::level::trace;
    case LogLevel::Debug:
        return spdlog::level::debug;
    case LogLevel::Info:
        return spdlog::level::info;
    case LogLevel::Warn:
        return spdlog::level::warn;
    case LogLevel::Error:
        return spdlog::level::err;
    case LogLevel::Critical:
        return spdlog::level::critical;
    }
    return spdlog::level::info;
}
}

struct AsyncLog::Impl
{
    // Destruction order matters: logger first, then the pool. The pool's
    // destructor drains the queue and joins its worker.
    std::shared_ptr<spdlog::details::thread_pool> pool;
    std::shared_ptr<spdlog::async_logger> logger;
};

AsyncLog::AsyncLog() noexcept = default;

AsyncLog::~AsyncLog()
{
    Stop();
}

bool AsyncLog::Start(const AsyncLogConfig &config)
{
    if (impl_ || config.path.empty())
        return false;

    try
    {
        const std::size_t queueSize = config.queue_size == 0 ? 1 : config.queue_size;

        auto pool = std::make_shared<spdlog::details::thread_pool>(queueSize, 1);
        auto sink = std::make_shared<spdlog::sinks::basic_file_sink_mt>(
            config.path, config.truncate);
        auto logger = std::make_shared<spdlog::async_logger>(
            "template_async_log", sink, pool,
            spdlog::async_overflow_policy::discard_new);
        logger->set_level(ToSpdlog(config.level));
        logger->set_pattern("[%Y-%m-%d %H:%M:%S.%e] [%l] %v");

        auto impl = std::make_unique<Impl>();
        impl->pool = std::move(pool);
        impl->logger = std::move(logger);
        impl_ = std::move(impl);
        return true;
    }
    catch (...)
    {
        return false;
    }
}

void AsyncLog::Stop() noexcept
{
    if (!impl_)
        return;
    impl_->logger.reset();
    impl_->pool.reset();
    impl_.reset();
}

bool AsyncLog::Ready() const noexcept
{
    return impl_ && impl_->logger != nullptr;
}

std::size_t AsyncLog::Dropped() const noexcept
{
    return impl_ && impl_->pool ? impl_->pool->discard_counter() : 0;
}

void AsyncLog::Log(LogLevel level, std::string_view message) noexcept
{
    if (!impl_ || !impl_->logger)
        return;
    try
    {
        impl_->logger->log(ToSpdlog(level),
                           spdlog::string_view_t(message.data(), message.size()));
    }
    catch (...)
    {
        // Logging must never unwind through an engine callback.
        return;
    }
}

void AsyncLog::Flush() noexcept
{
    if (!impl_ || !impl_->logger)
        return;
    try
    {
        impl_->logger->flush();
    }
    catch (...)
    {
        return;
    }
}
}
