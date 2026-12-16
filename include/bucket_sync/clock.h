#pragma once

#include <chrono>
#include <thread>

namespace bucket_sync
{

// Monotonic time port. Business/application code reads time through this;
// production composes SystemClock, deterministic tests inject a fake.
class Clock
{
public:
    using TimePoint = std::chrono::steady_clock::time_point;

    virtual ~Clock() = default;
    [[nodiscard]] virtual TimePoint Now() const noexcept = 0;
    virtual void SleepFor(std::chrono::milliseconds duration) const noexcept = 0;
};

class SystemClock final : public Clock
{
public:
    [[nodiscard]] TimePoint Now() const noexcept override
    {
        return std::chrono::steady_clock::now();
    }

    void SleepFor(std::chrono::milliseconds duration) const noexcept override
    {
        std::this_thread::sleep_for(duration);
    }
};

[[nodiscard]] inline const Clock &SystemClockRef() noexcept
{
    static const SystemClock clock;
    return clock;
}

} // namespace bucket_sync
