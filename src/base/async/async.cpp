#include "bucket_sync/async.h"

#include <chrono>
#include <utility>

namespace bucket_sync
{

ChunkPool::ChunkPool(std::size_t chunk_size, std::size_t chunk_count)
    : chunk_size_(chunk_size), chunk_count_(chunk_count)
{
    all_.reserve(chunk_count_);
    free_.reserve(chunk_count_);
    for (std::size_t i = 0; i < chunk_count_; ++i)
    {
        all_.emplace_back(std::make_unique<std::byte[]>(chunk_size_));
        free_.push_back(i);
    }
}

ChunkPool::ChunkBuffer ChunkPool::TryAcquire()
{
    std::lock_guard lock(mutex_);
    if (free_.empty())
        return {};
    const std::size_t slot = free_.back();
    free_.pop_back();
    return ChunkBuffer{std::span(all_[slot].get(), chunk_size_), slot};
}

void ChunkPool::Release(ChunkBuffer buffer) noexcept
{
    if (buffer.slot >= all_.size())
        return;
    std::lock_guard lock(mutex_);
    free_.push_back(buffer.slot);
}

std::size_t ChunkPool::Available()
{
    std::lock_guard lock(mutex_);
    return free_.size();
}

WorkerPool::WorkerPool(unsigned threads, std::size_t queue_capacity,
                       ExceptionHandler exception_handler)
    : capacity_(queue_capacity == 0 ? 1 : queue_capacity),
      exception_handler_(std::move(exception_handler))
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
    if (!task)
        return false;
    std::lock_guard lock(mutex_);
    if (stop_.load(std::memory_order_relaxed) || queue_.size() >= capacity_)
        return false;
    queue_.push_back(std::move(task));
    wake_.notify_one();
    return true;
}

void WorkerPool::RequestStop()
{
    {
        std::lock_guard lock(mutex_);
        stop_.store(true, std::memory_order_relaxed);
    }
    token_.RequestCancel();
    wake_.notify_all();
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
    std::lock_guard lock(mutex_);
    return queue_.size();
}

void WorkerPool::Run()
{
    while (true)
    {
        Task task;
        {
            std::unique_lock lock(mutex_);
            wake_.wait_for(lock, std::chrono::milliseconds(100), [this] {
                return stop_.load(std::memory_order_relaxed) || !queue_.empty();
            });
            if (stop_.load(std::memory_order_relaxed))
                return;
            if (queue_.empty())
                continue;
            task = std::move(queue_.front());
            queue_.pop_front();
        }
        if (token_.IsCancelled())
            continue;
        RunGuarded("worker task", [&] { task(token_); },
                   [this](std::string_view message) {
                       token_.RequestCancel();
                       if (exception_handler_)
                           exception_handler_(message);
                       else
                           std::fprintf(stderr,
                                        "bucket_sync: uncaught %.*s\n",
                                        static_cast<int>(message.size()),
                                        message.data());
                   });
    }
}

} // namespace bucket_sync
