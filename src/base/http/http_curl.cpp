#include "bucket_sync/http.h"

#ifdef BUCKET_HTTP_ENABLED

#include <curl/curl.h>

#include <algorithm>
#include <array>
#include <cctype>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <memory>
#include <mutex>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace bucket_sync
{
namespace
{

constexpr const char *kDefaultUserAgent = "bucket-sync/1.0";

struct WriteContext
{
    std::string *body = nullptr;
    std::vector<HttpHeader> *headers = nullptr;
};

std::size_t WriteBody(char *data, std::size_t size, std::size_t count,
                      void *userdata)
{
    auto *context = static_cast<WriteContext *>(userdata);
    context->body->append(data, size * count);
    return size * count;
}

std::size_t WriteHeader(char *data, std::size_t size, std::size_t count,
                        void *userdata)
{
    auto *context = static_cast<WriteContext *>(userdata);
    const std::string_view line(data, size * count);
    // A status line starts a new header block: with redirects enabled libcurl
    // reports every hop, and callers want the headers of the final response.
    if (line.starts_with("HTTP/"))
    {
        context->headers->clear();
        return size * count;
    }
    const std::size_t colon = line.find(':');
    if (colon != std::string_view::npos)
    {
        std::string name(line.substr(0, colon));
        std::string value(line.substr(colon + 1));
        while (!value.empty() && (value.front() == ' ' || value.front() == '\t'))
            value.erase(value.begin());
        while (!value.empty() &&
               (value.back() == '\r' || value.back() == '\n' ||
                value.back() == ' '))
            value.pop_back();
        context->headers->push_back(
            HttpHeader{std::move(name), std::move(value)});
    }
    return size * count;
}

ErrorKind CurlErrorKind(CURLcode code)
{
    switch (code)
    {
    case CURLE_URL_MALFORMAT:
    case CURLE_UNSUPPORTED_PROTOCOL:
        return ErrorKind::InvalidArgument;
    case CURLE_OPERATION_TIMEDOUT:
        return ErrorKind::Timeout;
    case CURLE_ABORTED_BY_CALLBACK:
        return ErrorKind::Cancelled;
    case CURLE_OUT_OF_MEMORY:
        return ErrorKind::Internal;
    case CURLE_COULDNT_RESOLVE_PROXY:
    case CURLE_COULDNT_RESOLVE_HOST:
    case CURLE_COULDNT_CONNECT:
    case CURLE_PARTIAL_FILE:
    case CURLE_WRITE_ERROR:
    case CURLE_SEND_ERROR:
    case CURLE_RECV_ERROR:
    case CURLE_SSL_CONNECT_ERROR:
    case CURLE_GOT_NOTHING:
        return ErrorKind::Io;
    default:
        return ErrorKind::Other;
    }
}

Error CurlError(CURLcode code)
{
    return Error{std::string("curl: ") + curl_easy_strerror(code), 0, 0,
                 CurlErrorKind(code)};
}

bool EqualsIgnoreCase(std::string_view a, std::string_view b)
{
    if (a.size() != b.size())
        return false;
    for (std::size_t i = 0; i < a.size(); ++i)
    {
        const unsigned char left = static_cast<unsigned char>(a[i]);
        const unsigned char right = static_cast<unsigned char>(b[i]);
        if (std::tolower(left) != std::tolower(right))
            return false;
    }
    return true;
}

struct CurlSlistDeleter
{
    void operator()(curl_slist *list) const noexcept
    {
        if (list != nullptr)
            curl_slist_free_all(list);
    }
};

using CurlSlist = std::unique_ptr<curl_slist, CurlSlistDeleter>;

struct CurlHandleDeleter
{
    void operator()(CURL *handle) const noexcept
    {
        if (handle != nullptr)
            curl_easy_cleanup(handle);
    }
};

using CurlHandle = std::unique_ptr<CURL, CurlHandleDeleter>;

// curl_global_init() is not safe to race; run it once for the process.
std::once_flag g_curl_init_once;
CURLcode g_curl_init_code = CURLE_FAILED_INIT;

void InitCurlOnce() { g_curl_init_code = curl_global_init(CURL_GLOBAL_DEFAULT); }

} // namespace

// Threading model: one easy handle per Perform(), so downloader workers can
// read different ranges of the same part concurrently without sharing a CURL*.
// The cookie jar (gamemaps login fallback), DNS cache, TLS session cache and
// connection cache are shared through a CURLSH with per-data-type locks.
class CurlHttpTransport final : public HttpTransport
{
public:
    CurlHttpTransport() : share_(curl_share_init())
    {
        if (share_ == nullptr)
            return;
        curl_share_setopt(share_, CURLSHOPT_SHARE, CURL_LOCK_DATA_COOKIE);
        curl_share_setopt(share_, CURLSHOPT_SHARE, CURL_LOCK_DATA_DNS);
        curl_share_setopt(share_, CURLSHOPT_SHARE, CURL_LOCK_DATA_SSL_SESSION);
        // Deliberately no CURL_LOCK_DATA_CONNECT: sharing the connection cache
        // between threads is documented as unsafe in libcurl.
        curl_share_setopt(share_, CURLSHOPT_LOCKFUNC, LockShare);
        curl_share_setopt(share_, CURLSHOPT_UNLOCKFUNC, UnlockShare);
        curl_share_setopt(share_, CURLSHOPT_USERDATA, this);
    }

    ~CurlHttpTransport() override
    {
        if (share_ != nullptr)
            curl_share_cleanup(share_);
    }

    CurlHttpTransport(const CurlHttpTransport &) = delete;
    CurlHttpTransport &operator=(const CurlHttpTransport &) = delete;

    [[nodiscard]] bool Valid() const noexcept { return share_ != nullptr; }

    // Note: intentionally no CURLOPT_FAILONERROR. The resolver needs the
    // status line and the body snippet to build its own errors (and to keep
    // 429/5xx retryable), and HttpByteSource inspects 206/416/405 itself.
    [[nodiscard]] Result<HttpResponse>
    Perform(const HttpRequest &request) override
    {
        if (share_ == nullptr)
            return Fail(ErrorKind::Internal,
                        "curl share handle is not initialized");

        CurlHandle handle(curl_easy_init());
        if (!handle)
            return Fail(ErrorKind::Internal,
                        "cannot create curl easy handle");
        CURL *easy = handle.get();

        curl_easy_setopt(easy, CURLOPT_SHARE, share_);
        curl_easy_setopt(easy, CURLOPT_COOKIEFILE, "");
        curl_easy_setopt(easy, CURLOPT_NOSIGNAL, 1L);
        curl_easy_setopt(easy, CURLOPT_TCP_KEEPALIVE, 1L);
        curl_easy_setopt(easy, CURLOPT_URL, request.url.c_str());
        // Deployments with a private CA (or a test harness) can point at a
        // bundle; verification stays enabled either way.
        if (const char *ca_bundle = std::getenv("BUCKET_TLS_CA_BUNDLE");
            ca_bundle != nullptr && ca_bundle[0] != '\0')
            curl_easy_setopt(easy, CURLOPT_CAINFO, ca_bundle);
        curl_easy_setopt(easy, CURLOPT_FOLLOWLOCATION,
                         request.follow_redirects ? 1L : 0L);
        curl_easy_setopt(easy, CURLOPT_MAXREDIRS, 5L);
        curl_easy_setopt(easy, CURLOPT_CONNECTTIMEOUT_MS,
                         static_cast<long>(std::min<std::uint64_t>(
                             request.connect_timeout_ms, 600000)));
        curl_easy_setopt(easy, CURLOPT_TIMEOUT_MS,
                         static_cast<long>(std::min<std::uint64_t>(
                             request.timeout_ms, 3600000)));
#if LIBCURL_VERSION_NUM >= 0x075500 /* 7.85.0 */
        // Never follow a redirect into file:// or similar schemes.
        curl_easy_setopt(easy, CURLOPT_PROTOCOLS_STR, "http,https");
        curl_easy_setopt(easy, CURLOPT_REDIR_PROTOCOLS_STR, "http,https");
#endif

        CurlSlist headers;
        bool custom_user_agent = false;
        bool custom_accept_encoding = false;
        for (const HttpHeader &header : request.headers)
        {
            if (EqualsIgnoreCase(header.name, "User-Agent"))
                custom_user_agent = true;
            if (EqualsIgnoreCase(header.name, "Accept-Encoding"))
                custom_accept_encoding = true;
            const std::string line = header.name + ": " + header.value;
            headers.reset(curl_slist_append(headers.release(), line.c_str()));
        }
        if (headers)
            curl_easy_setopt(easy, CURLOPT_HTTPHEADER, headers.get());

        // A caller-supplied User-Agent must win; injecting the default too
        // would put two User-Agent headers on the wire.
        if (!custom_user_agent)
            curl_easy_setopt(easy, CURLOPT_USERAGENT, kDefaultUserAgent);
        // HttpByteSource sends Accept-Encoding: identity for range requests;
        // keep libcurl from adding its own Accept-Encoding next to it.
        if (!custom_accept_encoding)
            curl_easy_setopt(easy, CURLOPT_ACCEPT_ENCODING, "");

        HttpResponse response;
        WriteContext context{&response.body, &response.headers};
        curl_easy_setopt(easy, CURLOPT_WRITEFUNCTION, WriteBody);
        curl_easy_setopt(easy, CURLOPT_WRITEDATA, &context);
        curl_easy_setopt(easy, CURLOPT_HEADERFUNCTION, WriteHeader);
        curl_easy_setopt(easy, CURLOPT_HEADERDATA, &context);

        const bool has_body = !request.body.empty();
        if (request.method == "HEAD")
        {
            // HEAD is GET without the response body, never a POST.
            curl_easy_setopt(easy, CURLOPT_NOBODY, 1L);
            curl_easy_setopt(easy, CURLOPT_HTTPGET, 1L);
        }
        else if (request.method == "POST")
        {
            // Use CURLOPT_POST (not CUSTOMREQUEST) so libcurl follows
            // 301/302/303 with standard GET semantics instead of replaying
            // the POST verb at the redirect target.
            curl_easy_setopt(easy, CURLOPT_POST, 1L);
        }
        else if (request.method != "GET" || has_body)
        {
            // Other verbs (and the unusual GET-with-body) keep their verb.
            curl_easy_setopt(easy, CURLOPT_CUSTOMREQUEST,
                             request.method.c_str());
        }
        if (has_body)
        {
            // Size before copy: COPYPOSTFIELDS duplicates the buffer, so the
            // HttpRequest can be released as soon as Perform() returns.
            curl_easy_setopt(easy, CURLOPT_POSTFIELDSIZE_LARGE,
                             static_cast<curl_off_t>(request.body.size()));
            curl_easy_setopt(easy, CURLOPT_COPYPOSTFIELDS,
                             request.body.c_str());
        }

        const CURLcode code = curl_easy_perform(easy);
        if (code != CURLE_OK)
            return Fail(CurlError(code));

        long status = 0;
        curl_easy_getinfo(easy, CURLINFO_RESPONSE_CODE, &status);
        response.status = status;
        char *effective = nullptr;
        curl_easy_getinfo(easy, CURLINFO_EFFECTIVE_URL, &effective);
        if (effective != nullptr)
            response.effective_url = effective;
        return response;
    }

private:
    static void LockShare(CURL *handle, curl_lock_data data,
                          curl_lock_access access, void *userptr)
    {
        (void)handle;
        (void)access;
        static_cast<CurlHttpTransport *>(userptr)->Lock(data);
    }

    static void UnlockShare(CURL *handle, curl_lock_data data, void *userptr)
    {
        (void)handle;
        static_cast<CurlHttpTransport *>(userptr)->Unlock(data);
    }

    [[nodiscard]] static std::size_t LockIndex(curl_lock_data data) noexcept
    {
        switch (data)
        {
        case CURL_LOCK_DATA_COOKIE:
            return 0;
        case CURL_LOCK_DATA_DNS:
            return 1;
        case CURL_LOCK_DATA_SSL_SESSION:
            return 2;
        default:
            return 3;
        }
    }

    void Lock(curl_lock_data data) { locks_[LockIndex(data)].lock(); }
    void Unlock(curl_lock_data data) { locks_[LockIndex(data)].unlock(); }

    CURLSH *share_ = nullptr;
    // One mutex per shared data type; libcurl pairs Lock/Unlock callbacks.
    std::array<std::mutex, 4> locks_;
};

Result<std::unique_ptr<HttpTransport>> MakeCurlHttpTransport()
{
    std::call_once(g_curl_init_once, InitCurlOnce);
    if (g_curl_init_code != CURLE_OK)
        return Fail(ErrorKind::Internal, "curl_global_init failed");
    auto transport = std::make_unique<CurlHttpTransport>();
    if (!transport->Valid())
        return Fail(ErrorKind::Internal, "curl_share_init failed");
    return transport;
}

bool HttpTransportAvailable() noexcept { return true; }

} // namespace bucket_sync

#endif // BUCKET_HTTP_ENABLED
