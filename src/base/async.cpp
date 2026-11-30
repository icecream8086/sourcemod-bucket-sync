#include "bucket_sync/async.h"

#include <chrono>
#include <utility>

namespace bucket_sync
{

ChunkPool::ChunkPool(std::size_t chunk_size, std::size_t chunk_count)
    : chunk_size_(chunk_size), chunk_count_(chunk_count)
{
    free_.reserve(chunk_count_);
    for (std::size_t i = 0; i < chunk_count_; ++i)
        free_.emplace_back(std::make_unique<std::byte[]>(chunk_size_));
}

std::unique_ptr<std::byte[]> ChunkPool::TryAcquire()
{
    std::lock_guard lock(mutex_);
    if (free_.empty())
        return nullptr;
    auto buffer = std::move(free_.back());
    free_.pop_back();
    return buffer;
}

void ChunkPool::Release(std::unique_ptr<std::byte[]> buffer) noexcept
{
    if (!buffer)
        return;
    std::lock_guard lock(mutex_);
    free_.push_back(std::move(buffer));
}

std::size_t ChunkPool::Available()
{
    std::lock_guard lock(mutex_);
    return free_.size();
}

WorkerPool::WorkerPool(unsigned threads, std::size_t queue_capacity)
    : queue_(queue_capacity == 0 ? 1 : queue_capacity),
      available_(static_cast<std::ptrdiff_t>(queue_capacity == 0 ? 1 : queue_capacity))
{
    const unsigned count = threads == 0 ? 1 : threads;
    workers_.reserve(count);
    for (unsigned i = 0; i < count; ++i)
        workers_.emplace_back([this] { Run(); });
}

WorkerPool::~WorkerPool()
{
    RequestStop();
    Join();
}

bool WorkerPool::TrySubmit(Task task)
{
    if (!task || stop_.load(std::memory_order_relaxed))
        return false;
    if (!queue_.try_enqueue(std::move(task)))
        return false;
    available_.release();
    return true;
}

void WorkerPool::RequestStop()
{
    stop_.store(true, std::memory_order_relaxed);
    token_.RequestCancel();
}

void WorkerPool::Join()
{
    for (auto &worker : workers_)
    {
        if (worker.joinable())
            worker.join();
    }
}

std::size_t WorkerPool::QueueSize() const
{
    return queue_.size_approx();
}

void WorkerPool::Run()
{
    while (!stop_.load(std::memory_order_relaxed))
    {
        if (!available_.try_acquire_for(std::chrono::milliseconds(100)))
            continue;

        Task task;
        if (!queue_.try_dequeue(task))
        {
            available_.release();
            continue;
        }

        if (stop_.load(std::memory_order_relaxed) || token_.IsCancelled())
        {
            available_.release();
            continue;
        }

        task(token_);
    }
}

} // namespace bucket_sync
