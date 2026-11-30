#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
#include <string>
#include <string_view>

namespace template_ext
{
enum class LogLevel : std::uint8_t
{
    Trace = 0,
    Debug,
    Info,
    Warn,
    Error,
    Critical,
};

struct AsyncLogConfig
{
    // Create the file during Start(). Call Start() from SDK_OnLoad /
    // SDK_OnAllLoaded, never from an entity callback.
    std::string path;
    std::size_t queue_size = 8192;
    LogLevel level = LogLevel::Info;
    bool truncate = false;
};

// Bounded, single-worker asynchronous file logger.
//
// The caller thread only checks the level and copies the message into spdlog's
// queue. File open/format/write happen on the worker thread. The queue uses
// `discard_new`, so the game thread never blocks when the queue is full;
// Dropped() exposes the loss instead of hiding it.
//
// Formatting of `message` is still done by the caller (it receives a
// string_view). Keep messages short and do not log per entity/per tick.
class AsyncLog final
{
public:
    AsyncLog() noexcept;
    ~AsyncLog();

    AsyncLog(const AsyncLog &) = delete;
    AsyncLog &operator=(const AsyncLog &) = delete;

    bool Start(const AsyncLogConfig &config);
    void Stop() noexcept;

    bool Ready() const noexcept;
    std::size_t Dropped() const noexcept;

    void Log(LogLevel level, std::string_view message) noexcept;
    void Info(std::string_view message) noexcept { Log(LogLevel::Info, message); }
    void Warn(std::string_view message) noexcept { Log(LogLevel::Warn, message); }
    void Error(std::string_view message) noexcept { Log(LogLevel::Error, message); }
    void Flush() noexcept;

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
}
