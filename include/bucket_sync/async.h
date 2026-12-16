#pragma once

#include <atomic>
#include "bucket_sync/guarded_task.h"
#include <condition_variable>
#include <cstddef>
#include <deque>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <span>
#include <thread>
#include <utility>
#include <vector>


namespace bucket_sync
{

// Cooperative cancellation for one sync run. RequestCancel() is callable from
// the game thread and never blocks; workers poll it between chunks.
class CancellationToken
{
public:
    void RequestCancel() noexcept { cancelled_.store(true, std::memory_order_relaxed); }
    [[nodiscard]] bool IsCancelled() const noexcept
    {
        return cancelled_.load(std::memory_order_relaxed);
    }

private:
    std::atomic<bool> cancelled_{false};
};

// Fixed-size chunk buffers allocated up front. 32-bit address space is the
// constraint: the pool is the only owner of download buffers and its total
// size is a configuration-time decision.
class ChunkPool
{
public:
    struct ChunkBuffer
    {
        std::span<std::byte> bytes;
        std::size_t slot = static_cast<std::size_t>(-1);

        explicit operator bool() const noexcept { return !bytes.empty(); }
    };

    ChunkPool(std::size_t chunk_size, std::size_t chunk_count);

    ChunkPool(const ChunkPool &) = delete;
    ChunkPool &operator=(const ChunkPool &) = delete;

    // Returns an empty view when the pool is exhausted; never allocates.
    [[nodiscard]] ChunkBuffer TryAcquire();
    void Release(ChunkBuffer buffer) noexcept;

    [[nodiscard]] std::size_t ChunkSize() const noexcept { return chunk_size_; }
    [[nodiscard]] std::size_t Capacity() const noexcept { return chunk_count_; }
    [[nodiscard]] std::size_t Available();

private:
    std::size_t chunk_size_;
    std::size_t chunk_count_;
    mutable std::mutex mutex_;
    std::vector<std::unique_ptr<std::byte[]>> all_;
    std::vector<std::size_t> free_;
};

// Minimal execution port used by application services. Submit must not block
// the game thread; shutdown is two-phase so callers never destroy resources
// that a worker can still reference.
class TaskExecutor
{
public:
    using Task = std::function<void(CancellationToken &)>;
    virtual ~TaskExecutor() = default;

    [[nodiscard]] virtual bool Submit(Task task) = 0;
    virtual void RequestStop() = 0;
    virtual void Join() = 0;
};

// Bounded worker pool. TrySubmit() is non-blocking and safe from the game
// thread; tasks run only on workers and never touch SourceMod/engine APIs.
class WorkerPool final : public TaskExecutor
{
public:

    WorkerPool(unsigned threads, std::size_t queue_capacity,
               ExceptionHandler exception_handler = {});
    ~WorkerPool();

    WorkerPool(const WorkerPool &) = delete;
    WorkerPool &operator=(const WorkerPool &) = delete;

    [[nodiscard]] bool TrySubmit(Task task);
    [[nodiscard]] bool Submit(Task task) override
    {
        return TrySubmit(std::move(task));
    }

    // Cancels all current and queued work. Does not join; call Join() from a
    // non-game thread (e.g. extension unload) before destruction.
    void RequestStop() override;
    void Join() override;

    [[nodiscard]] std::size_t QueueSize() const;
    [[nodiscard]] std::size_t ThreadCount() const noexcept { return workers_.size(); }
    [[nodiscard]] CancellationToken &Token() noexcept { return token_; }

private:
    void Run();

    CancellationToken token_;
    std::atomic<bool> stop_{false};
    // One mutex + condition variable owns queue/stop; no separate permit
    // counter that can drift and make idle workers spin.
    mutable std::mutex mutex_;
    std::condition_variable wake_;
    std::deque<Task> queue_;
    std::size_t capacity_;
    ExceptionHandler exception_handler_;
    std::vector<std::jthread> workers_;
};

} // namespace bucket_sync
