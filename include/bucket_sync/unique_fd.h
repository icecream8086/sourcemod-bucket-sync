#pragma once

#include <unistd.h>

#include <utility>

namespace bucket_sync
{

// Move-only ownership wrapper for a POSIX file descriptor. Use this instead of
// matching open()/close() pairs.
class UniqueFd
{
public:
    constexpr UniqueFd() noexcept = default;
    explicit constexpr UniqueFd(int fd) noexcept : fd_(fd) {}

    ~UniqueFd() { Reset(); }

    UniqueFd(const UniqueFd &) = delete;
    UniqueFd &operator=(const UniqueFd &) = delete;

    constexpr UniqueFd(UniqueFd &&other) noexcept : fd_(other.Release()) {}

    constexpr UniqueFd &operator=(UniqueFd &&other) noexcept
    {
        if (this != &other)
            Reset(other.Release());
        return *this;
    }

    [[nodiscard]] constexpr int Get() const noexcept { return fd_; }
    [[nodiscard]] constexpr bool Valid() const noexcept { return fd_ >= 0; }
    [[nodiscard]] explicit constexpr operator bool() const noexcept
    {
        return Valid();
    }

    [[nodiscard]] constexpr int Release() noexcept
    {
        const int fd = fd_;
        fd_ = -1;
        return fd;
    }

    void Reset(int fd = -1) noexcept
    {
        if (fd_ >= 0)
            ::close(fd_);
        fd_ = fd;
    }

private:
    int fd_ = -1;
};

} // namespace bucket_sync
