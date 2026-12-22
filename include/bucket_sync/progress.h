#pragma once

#include "bucket_sync/clock.h"

#include <atomic>
#include <chrono>
#include <cstdint>
#include <limits>
#include <memory>
#include <string>
#include <string_view>

namespace bucket_sync
{

enum class SyncState : std::uint8_t
{
    Idle = 0,
    Running,
    Cancelling,
    Paused,
    Completed,
    Failed,
};

[[nodiscard]] inline std::string_view ToString(SyncState state) noexcept
{
    switch (state)
    {
    case SyncState::Idle: return "idle";
    case SyncState::Running: return "running";
    case SyncState::Cancelling: return "cancelling";
    case SyncState::Paused: return "paused";
    case SyncState::Completed: return "completed";
    case SyncState::Failed: return "failed";
    }
    return "unknown";
}

struct ProgressSnapshot
{
    SyncState state = SyncState::Idle;
    std::uint64_t bytes_total = 0;
    std::uint64_t bytes_done = 0;
    std::uint64_t files_total = 0;
    std::uint64_t files_done = 0;
    std::uint64_t current_file = 0; // 0-based
    // Stable display key captured when the job starts. It must not be resolved
    // later through a mutable config index.
    std::shared_ptr<const std::string> current_key;
    std::uint64_t current_file_bytes_total = 0;
    std::uint64_t current_file_bytes_done = 0;
    std::uint64_t speed_bytes_per_second = 0;

    [[nodiscard]] double Percent() const noexcept
    {
        if (bytes_total == 0)
            return 0.0;
        const double percent = static_cast<double>(bytes_done) * 100.0 /
                               static_cast<double>(bytes_total);
        return percent > 100.0 ? 100.0 : percent;
    }

    [[nodiscard]] double CurrentFilePercent() const noexcept
    {
        if (current_file_bytes_total == 0)
            return 0.0;
        const double percent =
            static_cast<double>(current_file_bytes_done) * 100.0 /
            static_cast<double>(current_file_bytes_total);
        return percent > 100.0 ? 100.0 : percent;
    }
};

// Lock-free progress view: workers update counters, the game thread only reads
// a snapshot. No allocation, no locks, safe from any thread.
class ProgressTracker
{
public:
    explicit ProgressTracker(const Clock &clock = SystemClockRef()) noexcept
        : clock_(clock), started_(clock.Now())
    {
    }

    void Reset() noexcept
    {
        state_.store(static_cast<std::uint8_t>(SyncState::Idle), std::memory_order_relaxed);
        bytes_total_.store(0, std::memory_order_relaxed);
        bytes_done_.store(0, std::memory_order_relaxed);
        files_total_.store(0, std::memory_order_relaxed);
        files_done_.store(0, std::memory_order_relaxed);
        current_file_.store(0, std::memory_order_relaxed);
        current_key_.store(nullptr, std::memory_order_release);
        current_file_bytes_total_.store(0, std::memory_order_relaxed);
        current_file_bytes_done_.store(0, std::memory_order_relaxed);
        started_ = clock_.Now();
    }

    void Begin(std::uint64_t bytes_total, std::uint64_t files_total) noexcept
    {
        bytes_total_.store(bytes_total, std::memory_order_relaxed);
        files_total_.store(files_total, std::memory_order_relaxed);
        bytes_done_.store(0, std::memory_order_relaxed);
        files_done_.store(0, std::memory_order_relaxed);
        current_file_.store(0, std::memory_order_relaxed);
        current_key_.store(nullptr, std::memory_order_release);
        current_file_bytes_total_.store(0, std::memory_order_relaxed);
        current_file_bytes_done_.store(0, std::memory_order_relaxed);
        started_ = clock_.Now();
        SetState(SyncState::Running);
    }

    void SetState(SyncState state) noexcept
    {
        state_.store(static_cast<std::uint8_t>(state), std::memory_order_relaxed);
    }

    void AddBytes(std::uint64_t bytes) noexcept
    {
        bytes_done_.fetch_add(bytes, std::memory_order_relaxed);
        current_file_bytes_done_.fetch_add(bytes, std::memory_order_relaxed);
    }

    void FileStarted(std::uint64_t index, std::uint64_t bytes,
                     std::string_view key = {})
    {
        current_file_bytes_done_.store(0, std::memory_order_relaxed);
        current_file_bytes_total_.store(bytes, std::memory_order_relaxed);
        if (key.empty())
            current_key_.store(nullptr, std::memory_order_release);
        else
            current_key_.store(std::make_shared<const std::string>(key),
                               std::memory_order_release);
        current_file_.store(index, std::memory_order_release);
    }

    // Sequential archive downloads call this: if the planning-time size was
    // stale/unknown, grow the denominator before resetting the per-file view.
    void FileStartedAdjustTotal(std::uint64_t index,
                                std::uint64_t bytes,
                                std::string_view key = {})
    {
        const std::uint64_t done =
            bytes_done_.load(std::memory_order_relaxed);
        const std::uint64_t total =
            bytes_total_.load(std::memory_order_relaxed);
        if (done <= std::numeric_limits<std::uint64_t>::max() - bytes &&
            done + bytes > total)
            bytes_total_.store(done + bytes, std::memory_order_relaxed);
        FileStarted(index, bytes, key);
    }

    void FileFinished() noexcept
    {
        files_done_.fetch_add(1, std::memory_order_relaxed);
    }

    [[nodiscard]] ProgressSnapshot Snapshot() const noexcept
    {
        ProgressSnapshot snapshot;
        snapshot.state = static_cast<SyncState>(state_.load(std::memory_order_relaxed));
        snapshot.bytes_total = bytes_total_.load(std::memory_order_relaxed);
        snapshot.bytes_done = bytes_done_.load(std::memory_order_relaxed);
        snapshot.files_total = files_total_.load(std::memory_order_relaxed);
        snapshot.files_done = files_done_.load(std::memory_order_relaxed);
        snapshot.current_file = current_file_.load(std::memory_order_acquire);
        snapshot.current_key = current_key_.load(std::memory_order_acquire);
        snapshot.current_file_bytes_total =
            current_file_bytes_total_.load(std::memory_order_relaxed);
        snapshot.current_file_bytes_done =
            current_file_bytes_done_.load(std::memory_order_relaxed);

        const auto elapsed = clock_.Now() - started_;
        const auto seconds =
            std::chrono::duration_cast<std::chrono::milliseconds>(elapsed).count();
        if (seconds > 0)
        {
            snapshot.speed_bytes_per_second =
                snapshot.bytes_done * 1000u /
                static_cast<std::uint64_t>(seconds);
        }
        return snapshot;
    }

private:
    std::atomic<std::uint8_t> state_{static_cast<std::uint8_t>(SyncState::Idle)};
    std::atomic<std::uint64_t> bytes_total_{0};
    std::atomic<std::uint64_t> bytes_done_{0};
    std::atomic<std::uint64_t> files_total_{0};
    std::atomic<std::uint64_t> files_done_{0};
    std::atomic<std::uint64_t> current_file_{0};
    std::atomic<std::shared_ptr<const std::string>> current_key_;
    std::atomic<std::uint64_t> current_file_bytes_total_{0};
    std::atomic<std::uint64_t> current_file_bytes_done_{0};
    const Clock &clock_;
    std::chrono::steady_clock::time_point started_;
};

} // namespace bucket_sync
