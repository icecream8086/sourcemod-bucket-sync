#pragma once

#include <array>
#include <cstddef>
#include <memory>
#include <span>
#include <string>

namespace bucket_sync
{

class Sha256
{
public:
    Sha256();
    ~Sha256();
    Sha256(const Sha256 &other);
    Sha256 &operator=(const Sha256 &other);
    Sha256(Sha256 &&other) noexcept;
    Sha256 &operator=(Sha256 &&other) noexcept;

    void Update(std::span<const std::byte> data);
    [[nodiscard]] std::array<std::byte, 32> Final();

    [[nodiscard]] static std::array<std::byte, 32> Hash(std::span<const std::byte> data);
    [[nodiscard]] static std::string Hex(std::span<const std::byte> digest);
    [[nodiscard]] static std::string FileHex(const std::string &path, std::string &error);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

} // namespace bucket_sync
