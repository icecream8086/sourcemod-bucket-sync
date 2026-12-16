#include "bucket_sync/backend.h"
#include "bucket_sync/platform/dynamic_library.h"

#include <opendal.h>

#include <cstring>
#include <utility>

// The 0.47.8 C header omits the declaration even though the symbol is exported.
extern "C" struct opendal_operator_options *opendal_operator_options_new(void);

namespace bucket_sync
{
namespace
{

struct Api
{
    platform::DynamicLibrary library;

    opendal_operator_options *(*options_new)() = nullptr;
    void (*options_set)(opendal_operator_options *, const char *, const char *) = nullptr;
    void (*options_free)(opendal_operator_options *) = nullptr;

    opendal_result_operator_new (*operator_new)(const char *,
                                                const opendal_operator_options *) = nullptr;

    // Optional timeout+retry layers (OpenDAL >= 0.47 C binding).
    opendal_operator_layers *(*layers_new)() = nullptr;
    void (*layers_add_retry)(opendal_operator_layers *, bool, float, std::uint64_t,
                             std::uint64_t, std::uint64_t) = nullptr;
    void (*layers_add_timeout)(opendal_operator_layers *, std::uint64_t,
                               std::uint64_t) = nullptr;
    void (*layers_free)(opendal_operator_layers *) = nullptr;
    opendal_result_operator_new (*operator_new_with_layers)(
        const char *, const opendal_operator_options *,
        const opendal_operator_layers *) = nullptr;
    void (*operator_free)(const opendal_operator *) = nullptr;

    opendal_result_stat (*operator_stat)(const opendal_operator *,
                                         const char *) = nullptr;
    std::uint64_t (*metadata_length)(const opendal_metadata *) = nullptr;
    char *(*metadata_etag)(const opendal_metadata *) = nullptr;
    std::int64_t (*metadata_last_modified_ms)(const opendal_metadata *) = nullptr;
    void (*string_free)(char *) = nullptr;
    void (*metadata_free)(opendal_metadata *) = nullptr;

    opendal_read_options *(*read_options_new)() = nullptr;
    void (*read_options_set_range)(opendal_read_options *, std::uint64_t,
                                   std::uint64_t) = nullptr;
    void (*read_options_free)(opendal_read_options *) = nullptr;
    opendal_result_read (*operator_read_with)(const opendal_operator *, const char *,
                                              const opendal_read_options *) = nullptr;

    // Sequential reader API (OpenDAL >= 0.47 C binding). Optional: older
    // libopendal_c.so falls back to the ranged downloader.
    opendal_reader_options *(*reader_options_new)() = nullptr;
    void (*reader_options_set_concurrent)(opendal_reader_options *,
                                          std::uintptr_t) = nullptr;
    void (*reader_options_set_chunk)(opendal_reader_options *,
                                     std::uintptr_t) = nullptr;
    void (*reader_options_set_prefetch)(opendal_reader_options *,
                                        std::uintptr_t) = nullptr;
    void (*reader_options_free)(opendal_reader_options *) = nullptr;
    opendal_result_operator_reader (*operator_reader_with)(
        const opendal_operator *, const char *,
        const opendal_reader_options *) = nullptr;
    opendal_result_reader_read (*reader_read)(opendal_reader *, std::uint8_t *,
                                              std::uintptr_t) = nullptr;
    void (*reader_free)(opendal_reader *) = nullptr;

    void (*bytes_free)(opendal_bytes *) = nullptr;
    void (*error_free)(opendal_error *) = nullptr;

    bool Load(const char *path, std::string &error)
    {
        Result<platform::DynamicLibrary> opened =
            platform::DynamicLibrary::Open(path);
        if (!opened)
        {
            error = "cannot load libopendal_c.so: " +
                    opened.error().Format();
            return false;
        }
        library = std::move(*opened);

        auto load = [&](auto &slot, const char *name) {
            Result<void *> symbol = library.Symbol(name);
            if (!symbol)
            {
                error = "missing OpenDAL symbol: " + std::string(name) +
                        " (" + symbol.error().Format() + ")";
                return false;
            }
            slot = reinterpret_cast<std::decay_t<decltype(slot)>>(*symbol);
            return true;
        };

        const bool ok =
            load(options_new, "opendal_operator_options_new") &&
            load(options_set, "opendal_operator_options_set") &&
            load(options_free, "opendal_operator_options_free") &&
            load(operator_new, "opendal_operator_new") &&
            load(operator_free, "opendal_operator_free") &&
            load(operator_stat, "opendal_operator_stat") &&
            load(metadata_length, "opendal_metadata_content_length") &&
            load(metadata_free, "opendal_metadata_free") &&
            load(read_options_new, "opendal_read_options_new") &&
            load(read_options_set_range, "opendal_read_options_set_range") &&
            load(read_options_free, "opendal_read_options_free") &&
            load(operator_read_with, "opendal_operator_read_with") &&
            load(bytes_free, "opendal_bytes_free") &&
            load(error_free, "opendal_error_free");

        if (!ok)
        {
            library = {};
            return false;
        }

        // Layers are optional: older bindings may not export them.
        auto optional = [&](auto &slot, const char *name) {
            Result<void *> symbol = library.Symbol(name);
            slot = symbol
                       ? reinterpret_cast<std::decay_t<decltype(slot)>>(*symbol)
                       : nullptr;
        };
        optional(layers_new, "opendal_operator_layers_new");
        optional(layers_add_retry, "opendal_operator_layers_add_retry");
        optional(layers_add_timeout, "opendal_operator_layers_add_timeout");
        optional(layers_free, "opendal_operator_layers_free");
        optional(operator_new_with_layers, "opendal_operator_new_with_layers");
        // Identity metadata is optional; older bindings simply yield no resume
        // identity and the downloader restarts after-mode archives safely.
        optional(metadata_etag, "opendal_metadata_etag");
        optional(metadata_last_modified_ms,
                 "opendal_metadata_last_modified_ms");
        optional(string_free, "opendal_string_free");
        if (metadata_etag == nullptr || string_free == nullptr)
            metadata_etag = nullptr;

        optional(reader_options_new, "opendal_reader_options_new");
        optional(reader_options_set_concurrent,
                 "opendal_reader_options_set_concurrent");
        optional(reader_options_set_chunk,
                 "opendal_reader_options_set_chunk");
        optional(reader_options_set_prefetch,
                 "opendal_reader_options_set_prefetch");
        optional(reader_options_free, "opendal_reader_options_free");
        optional(operator_reader_with, "opendal_operator_reader_with");
        optional(reader_read, "opendal_reader_read");
        optional(reader_free, "opendal_reader_free");
        if (reader_options_new == nullptr ||
            reader_options_set_concurrent == nullptr ||
            reader_options_set_chunk == nullptr ||
            reader_options_set_prefetch == nullptr ||
            reader_options_free == nullptr ||
            operator_reader_with == nullptr || reader_read == nullptr ||
            reader_free == nullptr)
        {
            reader_options_new = nullptr;
            reader_options_set_concurrent = nullptr;
            reader_options_set_chunk = nullptr;
            reader_options_set_prefetch = nullptr;
            reader_options_free = nullptr;
            operator_reader_with = nullptr;
            reader_read = nullptr;
            reader_free = nullptr;
        }
        return true;
    }
};

std::string TakeError(Api &api, opendal_error *error)
{
    if (error == nullptr)
        return {};
    std::string message(reinterpret_cast<const char *>(error->message.data),
                        error->message.len);
    api.error_free(error);
    return message;
}

void SetOption(Api &api, opendal_operator_options *options, const char *key,
               const std::string &value)
{
    if (!value.empty())
        api.options_set(options, key, value.c_str());
}

class OpenDalByteStream final : public ByteStream
{
public:
    OpenDalByteStream(std::shared_ptr<Api> api, opendal_reader *reader)
        : api_(std::move(api)), reader_(reader)
    {
    }

    ~OpenDalByteStream() override
    {
        if (reader_ != nullptr)
            api_->reader_free(reader_);
    }

    [[nodiscard]] Result<std::size_t>
    Read(std::span<std::byte> out) override
    {
        if (reader_ == nullptr)
            return Fail("OpenDAL reader is null");
        if (out.empty())
            return 0;
        opendal_result_reader_read result = api_->reader_read(
            reader_, reinterpret_cast<std::uint8_t *>(out.data()), out.size());
        if (result.error != nullptr)
            return Fail(TakeError(*api_, result.error));
        return static_cast<std::size_t>(result.size);
    }

private:
    std::shared_ptr<Api> api_;
    opendal_reader *reader_ = nullptr;
};

class OpenDalBackend final : public StorageBackend
{
public:
    OpenDalBackend(std::shared_ptr<Api> api, opendal_operator *op, std::string bucket)
        : api_(std::move(api)), operator_(op), bucket_(std::move(bucket))
    {
    }

    ~OpenDalBackend() override
    {
        if (operator_ != nullptr)
            api_->operator_free(operator_);
    }

    bool Stat(std::string_view key, ObjectInfo &info, std::string &error) override
    {
        opendal_result_stat result = api_->operator_stat(operator_, std::string(key).c_str());
        if (result.error != nullptr)
        {
            error = "stat failed: " + TakeError(*api_, result.error);
            return false;
        }
        if (result.meta == nullptr)
        {
            error = "stat returned no metadata";
            return false;
        }
        info.size = api_->metadata_length(result.meta);
        if (api_->metadata_etag != nullptr)
        {
            char *etag = api_->metadata_etag(result.meta);
            if (etag != nullptr)
            {
                info.etag = etag;
                api_->string_free(etag);
            }
        }
        if (api_->metadata_last_modified_ms != nullptr)
            info.last_modified_ms = api_->metadata_last_modified_ms(result.meta);
        api_->metadata_free(result.meta);
        return true;
    }

    bool ReadRange(std::string_view key, std::uint64_t offset,
                   std::span<std::byte> out, std::string &error) override
    {
        opendal_read_options *options = api_->read_options_new();
        if (options == nullptr)
        {
            error = "cannot allocate OpenDAL read options";
            return false;
        }
        api_->read_options_set_range(options, offset, out.size());

        opendal_result_read result =
            api_->operator_read_with(operator_, std::string(key).c_str(), options);
        api_->read_options_free(options);

        if (result.error != nullptr)
        {
            error = "read failed: " + TakeError(*api_, result.error);
            return false;
        }
        if (result.data.data == nullptr || result.data.len != out.size())
        {
            const std::uint64_t got = result.data.len;
            if (result.data.data != nullptr)
                api_->bytes_free(&result.data);
            error = "short read: expected " + std::to_string(out.size()) + ", got " +
                    std::to_string(got);
            return false;
        }

        std::memcpy(out.data(), result.data.data, out.size());
        api_->bytes_free(&result.data);
        return true;
    }

    std::unique_ptr<ByteStream> OpenReader(std::string_view key,
                                           const ReaderTuning &tuning,
                                           std::string &error) override
    {
        if (api_->reader_options_new == nullptr ||
            api_->operator_reader_with == nullptr || api_->reader_read == nullptr ||
            api_->reader_free == nullptr)
        {
            error = "loaded libopendal_c.so has no streaming reader API";
            return nullptr;
        }

        opendal_reader_options *options = api_->reader_options_new();
        if (options == nullptr)
        {
            error = "cannot allocate OpenDAL reader options";
            return nullptr;
        }
        api_->reader_options_set_concurrent(
            options, static_cast<std::uintptr_t>(tuning.concurrent));
        api_->reader_options_set_chunk(
            options, static_cast<std::uintptr_t>(tuning.chunk));
        api_->reader_options_set_prefetch(
            options, static_cast<std::uintptr_t>(tuning.prefetch));

        opendal_result_operator_reader result = api_->operator_reader_with(
            operator_, std::string(key).c_str(), options);
        api_->reader_options_free(options);
        if (result.error != nullptr)
        {
            error = "reader open failed: " + TakeError(*api_, result.error);
            return nullptr;
        }
        if (result.reader == nullptr)
        {
            error = "reader open returned null";
            return nullptr;
        }
        return std::make_unique<OpenDalByteStream>(api_, result.reader);
    }

private:
    std::shared_ptr<Api> api_;
    opendal_operator *operator_ = nullptr;
    std::string bucket_;
};

} // namespace

std::unique_ptr<StorageBackend> CreateBackend(const StorageConfig &config,
                                              std::string &error)
{
    if (config.type != "s3" && config.type != "webdav")
    {
        error = "unsupported storage type: " + config.type;
        return nullptr;
    }
    if (config.endpoint.empty())
    {
        error = "[storage].endpoint is required";
        return nullptr;
    }

    auto api = std::make_shared<Api>();
    // Prefer libopendal_c.so next to the extension .so; fall back to the
    // dynamic loader search path for development.
    std::string library_path = "libopendal_c.so";
    Result<std::filesystem::path> self_path =
        platform::CurrentModulePath(
            reinterpret_cast<const void *>(&CreateBackend));
    if (self_path && !self_path->parent_path().empty())
    {
        library_path =
            (self_path->parent_path() / "libopendal_c.so").string();
    }

    std::string first_error;
    if (!api->Load(library_path.c_str(), first_error))
    {
        if (library_path == "libopendal_c.so")
        {
            error = std::move(first_error);
            return nullptr;
        }
        if (!api->Load("libopendal_c.so", error))
            return nullptr;
    }
    else if (!api->library.Valid())
    {
        return nullptr;
    }

    opendal_operator_options *options = api->options_new();
    if (options == nullptr)
    {
        error = "cannot allocate OpenDAL options";
        return nullptr;
    }

    SetOption(*api, options, "endpoint", config.endpoint);
    if (config.type == "s3")
    {
        SetOption(*api, options, "region", config.region);
        SetOption(*api, options, "bucket", config.bucket);
        SetOption(*api, options, "access_key_id",
                  config.access_key.value_or(std::string{}));
        SetOption(*api, options, "secret_access_key",
                  config.secret_key.value_or(std::string{}));
        SetOption(*api, options, "enable_virtual_host_style",
                  config.path_style ? "false" : "true");
    }
    else
    {
        SetOption(*api, options, "root", config.bucket);
        SetOption(*api, options, "username", config.access_key.value_or(std::string{}));
        SetOption(*api, options, "password", config.secret_key.value_or(std::string{}));
    }

    opendal_result_operator_new result{};
    const bool has_layers = api->layers_new && api->layers_add_retry &&
                            api->layers_add_timeout && api->layers_free &&
                            api->operator_new_with_layers;
    if (has_layers && config.timeout_seconds > 0)
    {
        opendal_operator_layers *layers = api->layers_new();
        if (layers != nullptr)
        {
            api->layers_add_retry(layers, true, 2.0f, 1'000'000'000ULL,
                                  30'000'000'000ULL, 3);
            api->layers_add_timeout(
                layers, config.timeout_seconds * 1'000'000'000ULL,
                config.io_timeout_seconds * 1'000'000'000ULL);
            result = api->operator_new_with_layers(config.type.c_str(), options, layers);
            api->layers_free(layers);
        }
        else
        {
            result = api->operator_new(config.type.c_str(), options);
        }
    }
    else
    {
        result = api->operator_new(config.type.c_str(), options);
    }
    api->options_free(options);

    if (result.error != nullptr)
    {
        error = "operator init failed: " + TakeError(*api, result.error);
        return nullptr;
    }
    if (result.op == nullptr)
    {
        error = "operator init returned null";
        return nullptr;
    }

    return std::make_unique<OpenDalBackend>(std::move(api), result.op, config.bucket);
}

} // namespace bucket_sync
