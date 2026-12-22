#include "bucket_sync/sha256.h"

#include <openssl/evp.h>

#include <fstream>
#include <memory>
#include <string_view>
#include <utility>

namespace bucket_sync
{
namespace
{

using MdContext = std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)>;

MdContext NewContext()
{
    MdContext context(EVP_MD_CTX_new(), &EVP_MD_CTX_free);
    if (context && EVP_DigestInit_ex(context.get(), EVP_sha256(), nullptr) != 1)
        context.reset();
    return context;
}

} // namespace

struct Sha256::Impl
{
    MdContext context = NewContext();
};

Sha256::Sha256() : impl_(std::make_unique<Impl>()) {}
Sha256::~Sha256() = default;
Sha256::Sha256(Sha256 &&other) noexcept = default;
Sha256 &Sha256::operator=(Sha256 &&other) noexcept = default;

Sha256::Sha256(const Sha256 &other) : impl_(std::make_unique<Impl>())
{
    impl_->context.reset(EVP_MD_CTX_new());
    if (impl_->context && other.impl_ && other.impl_->context)
    {
        if (EVP_MD_CTX_copy_ex(impl_->context.get(),
                               other.impl_->context.get()) != 1)
            impl_->context.reset();
    }
}

Sha256 &Sha256::operator=(const Sha256 &other)
{
    if (this != &other)
    {
        Sha256 copy(other);
        *this = std::move(copy);
    }
    return *this;
}

void Sha256::Update(std::span<const std::byte> data)
{
    if (!impl_ || !impl_->context || data.empty())
        return;
    (void)EVP_DigestUpdate(impl_->context.get(), data.data(), data.size());
}

std::array<std::byte, 32> Sha256::Final()
{
    std::array<std::byte, 32> digest{};
    if (!impl_ || !impl_->context)
        return digest;
    unsigned int length = 0;
    if (EVP_DigestFinal_ex(impl_->context.get(),
                           reinterpret_cast<unsigned char *>(digest.data()),
                           &length) != 1 ||
        length != digest.size())
        return std::array<std::byte, 32>{};
    return digest;
}

std::array<std::byte, 32> Sha256::Hash(std::span<const std::byte> data)
{
    Sha256 hasher;
    hasher.Update(data);
    return hasher.Final();
}

std::string Sha256::Hex(std::span<const std::byte> digest)
{
    static constexpr std::string_view kHex = "0123456789abcdef";
    std::string out;
    out.reserve(digest.size() * 2);
    for (const std::byte value : digest)
    {
        const unsigned int byte =
            static_cast<unsigned int>(std::to_integer<unsigned>(value));
        out.push_back(kHex[byte >> 4u]);
        out.push_back(kHex[byte & 0x0fu]);
    }
    return out;
}

std::string Sha256::FileHex(const std::string &path, std::string &error)
{
    std::ifstream in(path, std::ios::binary);
    if (!in)
    {
        error = "cannot open for sha256: " + path;
        return {};
    }

    Sha256 hasher;
    std::array<char, std::size_t{64} * 1024u> buffer{};
    while (in)
    {
        in.read(buffer.data(), buffer.size());
        const std::streamsize got = in.gcount();
        if (got > 0)
            hasher.Update(std::as_bytes(std::span(buffer)).first(
                static_cast<std::size_t>(got)));
    }
    if (in.bad())
    {
        error = "read error while hashing: " + path;
        return {};
    }
    return Hex(hasher.Final());
}

} // namespace bucket_sync
