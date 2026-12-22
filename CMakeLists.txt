cmake_minimum_required(VERSION 3.16)

# L4D2 default profile: clang++-strict + C++20. An explicit
# -DCMAKE_TOOLCHAIN_FILE still wins; if the wrapper is absent, fall back to the
# host compiler with a visible status line instead of failing configure.
if(NOT CMAKE_TOOLCHAIN_FILE AND NOT CMAKE_CXX_COMPILER)
    find_program(BUCKET_DEFAULT_STRICT_CXX NAMES clang++-strict)
    if(BUCKET_DEFAULT_STRICT_CXX)
        set(CMAKE_TOOLCHAIN_FILE
            "${CMAKE_CURRENT_SOURCE_DIR}/cmake/toolchains/clang-strict.cmake"
            CACHE FILEPATH "Default L4D2 strict toolchain" FORCE)
    else()
        message(WARNING
            "clang++-strict not found: falling back to the host compiler. "
            "The L4D2 strict profile (lifetime annotations, ABI/GLIBC checks, "
            "-Werror set) is NOT active. Install scripts/clang-strict.sh as "
            "clang++-strict in PATH, or pass -DCMAKE_TOOLCHAIN_FILE explicitly.")
    endif()
endif()

project(sourcemod_cpp_ext_template LANGUAGES CXX)

# The extension uses AsyncLog for worker-thread diagnostics.
set(TEMPLATE_EXT_ASYNC_LOG ON CACHE BOOL "Compile AsyncLog into the extension target" FORCE)

set(TEMPLATE_CXX_STANDARD "20" CACHE STRING
    "C++ standard for host code and the extension (17 | 20; 20 works with clang)")
if(NOT CMAKE_CXX_STANDARD)
    set(CMAKE_CXX_STANDARD "${TEMPLATE_CXX_STANDARD}")
endif()
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

option(TEMPLATE_BUILD_EXTENSION "Build the SourceMod extension target (needs SM/HL2 SDK)" ON)
option(TEMPLATE_BUILD_TESTS "Build host-side tests" ON)
option(TEMPLATE_BUILD_BENCH "Build host-side benchmark" ON)
option(TEMPLATE_BUILD_FUZZERS "Build libFuzzer fuzz targets (Clang only)" OFF)
option(TEMPLATE_COVERAGE "Enable GCC gcov coverage for host tests (GCC only)" OFF)
option(TEMPLATE_ENABLE_CFI "Enable Clang LTO CFI (experimental, off by default)" OFF)
option(TEMPLATE_EXT_ASYNC_LOG "Compile AsyncLog into the extension target" OFF)
option(TEMPLATE_DISABLE_AVX2 "Compile the AVX2 variant as scalar fallback" OFF)
option(TEMPLATE_ALLOW_UNSAFE_ISA_FLAGS "Allow -march=native/-mavx* in global flags" OFF)
option(TEMPLATE_WERROR "Treat host-side warnings as errors" ON)
set(TEMPLATE_SANITIZE "" CACHE STRING "Host-side sanitizers, e.g. address,undefined")
set(TEMPLATE_ARCH "native" CACHE STRING "Target arch: native | 32 | 64")
set(TEMPLATE_GLIBC_MAX "2.31" CACHE STRING "Maximum allowed GLIBC symbol version")
option(TEMPLATE_STATIC_LIBSTDCXX "Link libstdc++ statically (recommended for game extensions)" ON)
option(TEMPLATE_EXT_NEEDS_METAMOD
    "Extension defines SMEXT_CONF_METAMOD and therefore needs metamod-source headers" OFF)
set(TEMPLATE_ABI_UND_SYMBOL_PATTERN "" CACHE STRING
    "Regex of project-internal symbols that must be resolved in the extension (empty = off)")
set(TEMPLATE_SM_API_MAX "0" CACHE STRING
    "Reject SM headers whose extension API exceeds this (0 = disabled; L4D2/SM1.12 = 8)")

set(SM_SDK_DIR "" CACHE PATH "SourceMod source tree (contains public/ and sourcepawn/)")
set(HL2SDK_DIR "" CACHE PATH "hl2sdk-l4d2 source tree")
set(MMSOURCE_DIR "" CACHE PATH "metamod-source source tree")

if(WIN32)
    message(STATUS
        "Windows scaffold: platform ports are fail-closed stubs; "
        "production Windows extension support is not implemented yet "
        "(see docs/WINDOWS-PORT.md)")
    if(TEMPLATE_BUILD_EXTENSION)
        message(FATAL_ERROR
            "Windows extension build is not supported yet; configure with "
            "-DTEMPLATE_BUILD_EXTENSION=OFF to build the scaffold/tests.")
    endif()
endif()

# Static 32-bit archive stack built by containers/build/Containerfile.
set(BUCKET_ARCHIVE_ROOT "/opt/archive-deps" CACHE PATH
    "Prefix with static libarchive/zstd/zlib (built by containers/build/Containerfile)")
option(BUCKET_ENABLE_ARCHIVE "Link the static archive stack into the extension" ON)
option(BUCKET_ALLOW_HOST_ARCH_ARCHIVE
    "Allow non-32 hosts to discover archive libraries under BUCKET_ARCHIVE_ROOT" OFF)

# --------------------------------------------------------------- arch/ABI
set(TEMPLATE_TARGET_FLAGS "")
if(TEMPLATE_ARCH STREQUAL "32")
    set(TEMPLATE_TARGET_FLAGS "-m32")
    add_compile_definitions(TEMPLATE_EXPECT_POINTER_BITS=32)
elseif(TEMPLATE_ARCH STREQUAL "64")
    add_compile_definitions(TEMPLATE_EXPECT_POINTER_BITS=64)
elseif(NOT TEMPLATE_ARCH STREQUAL "native")
    message(FATAL_ERROR "TEMPLATE_ARCH must be native, 32 or 64 (got '${TEMPLATE_ARCH}')")
endif()
if(NOT "${TEMPLATE_TARGET_FLAGS}" STREQUAL "")
    add_compile_options(${TEMPLATE_TARGET_FLAGS})
    add_link_options(${TEMPLATE_TARGET_FLAGS})
endif()

# Baseline ISA: distro compilers may default to x86-64-v3 (AVX2). Force the
# baseline path to stay VEX-free; per-function target attributes still enable
# AVX2 inside the annotated function.
if(CMAKE_SYSTEM_PROCESSOR MATCHES "x86_64|AMD64|i.86")
    add_compile_options(-mno-avx -mno-avx2 -mno-avx512f)
endif()

# Safety: global ISA flags make every function AVX2-only and crash old CPUs.
if(NOT TEMPLATE_ALLOW_UNSAFE_ISA_FLAGS)
    foreach(_flags_var CMAKE_CXX_FLAGS CMAKE_CXX_FLAGS_RELEASE
                       CMAKE_CXX_FLAGS_DEBUG CMAKE_CXX_FLAGS_RELWITHDEBINFO)
        if("${${_flags_var}}" MATCHES "-march=native|-mtune=native|-mavx|-msse4")
            message(FATAL_ERROR
                "Unsafe global ISA flag in ${_flags_var}: '${${_flags_var}}'.\n"
                "Use per-function target attributes (docs/ISA.md); set "
                "TEMPLATE_ALLOW_UNSAFE_ISA_FLAGS=ON only if you really mean it.")
        endif()
    endforeach()
endif()

if(NOT "${TEMPLATE_SANITIZE}" STREQUAL "")
    message(STATUS "Host sanitizers enabled: ${TEMPLATE_SANITIZE}")
    if(TEMPLATE_STATIC_LIBSTDCXX)
        message(STATUS "Sanitizers require shared libstdc++; forcing TEMPLATE_STATIC_LIBSTDCXX=OFF")
        set(TEMPLATE_STATIC_LIBSTDCXX OFF CACHE BOOL
            "Link libstdc++ statically (recommended for game extensions)" FORCE)
    endif()
    add_compile_options(-fsanitize=${TEMPLATE_SANITIZE} -fno-omit-frame-pointer
                        -fno-sanitize-recover=all)
    add_link_options(-fsanitize=${TEMPLATE_SANITIZE})
endif()

if(TEMPLATE_COVERAGE)
    if(NOT CMAKE_CXX_COMPILER_ID STREQUAL "GNU")
        message(FATAL_ERROR "TEMPLATE_COVERAGE uses GCC gcov; set CMAKE_CXX_COMPILER=g++")
    endif()
    add_compile_options(--coverage -O0 -g)
    add_link_options(--coverage)
endif()

if(TEMPLATE_ENABLE_CFI)
    if(NOT CMAKE_CXX_COMPILER_ID MATCHES "Clang")
        message(FATAL_ERROR "TEMPLATE_ENABLE_CFI requires Clang with LTO and CFI")
    endif()
    if(NOT TEMPLATE_SANITIZE STREQUAL "")
        message(FATAL_ERROR "TEMPLATE_ENABLE_CFI cannot be combined with TEMPLATE_SANITIZE")
    endif()
    add_compile_options(-fvisibility=hidden -flto
                        -fsanitize=cfi -fno-sanitize-trap=cfi)
    add_link_options(-flto -fsanitize=cfi)
endif()

# Fortified libc calls are only meaningful in optimized builds. Apply to all
# Linux clang/GCC targets (including the extension); Debug and sanitizer builds
# stay unfortified so runtime diagnostics are not redirected through wrappers.
if(UNIX AND NOT APPLE AND CMAKE_CXX_COMPILER_ID MATCHES "Clang|GNU"
   AND "${TEMPLATE_SANITIZE}" STREQUAL ""
   AND CMAKE_BUILD_TYPE MATCHES "^(Release|RelWithDebInfo|MinSizeRel)$")
    add_compile_definitions(_FORTIFY_SOURCE=3)
endif()

function(template_warnings target)
    if(TEMPLATE_WERROR)
        target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Werror)
    endif()
endfunction()

# ---------------------------------------------------------------- host code
# Stable cross-module vocabulary: errors, keys and value types. Concrete
# adapters may depend on this target; this target never depends on an adapter.
add_library(bucket_sync_contracts INTERFACE)
target_include_directories(bucket_sync_contracts INTERFACE
    "${CMAKE_CURRENT_SOURCE_DIR}/include")
target_include_directories(bucket_sync_contracts SYSTEM INTERFACE
    third_party/tl_expected/include)
target_compile_definitions(bucket_sync_contracts INTERFACE
    _FILE_OFFSET_BITS=64)
target_compile_features(bucket_sync_contracts INTERFACE cxx_std_20)

add_library(template_base STATIC
    src/dispatch.cpp
    src/base/isa/distance_scalar.cpp
    src/isa/avx2/distance_avx2.cpp)
target_include_directories(template_base PUBLIC include)
template_warnings(template_base)

# Reusable asynchronous file logger. It is a separate target so an extension
# that does not log does not pull in std::thread/spdlog/ABI requirements.
add_library(bucket_sync_async STATIC src/base/async/async.cpp)
target_include_directories(bucket_sync_async SYSTEM PUBLIC
    third_party/readerwriterqueue
    third_party/concurrentqueue)
target_compile_features(bucket_sync_async PRIVATE cxx_std_20)
find_package(Threads REQUIRED)
target_link_libraries(bucket_sync_async PUBLIC
    bucket_sync_contracts Threads::Threads)
template_warnings(bucket_sync_async)

add_library(bucket_sync_platform INTERFACE)
target_link_libraries(bucket_sync_platform INTERFACE bucket_sync_contracts)

add_library(bucket_sync_platform_libuv STATIC)
if(WIN32)
    target_sources(bucket_sync_platform_libuv PRIVATE
        src/platform/win32/stub.cpp)
else()
    find_path(BUCKET_LIBUV_INCLUDE_DIR uv.h
        HINTS /opt/platform-deps/include)
    find_library(BUCKET_LIBUV_LIBRARY NAMES uv libuv.a
        HINTS /opt/platform-deps/lib)
    if(BUCKET_LIBUV_INCLUDE_DIR AND BUCKET_LIBUV_LIBRARY)
        add_library(bucket_libuv INTERFACE)
        target_include_directories(bucket_libuv INTERFACE
            "${BUCKET_LIBUV_INCLUDE_DIR}")
        target_link_libraries(bucket_libuv INTERFACE
            "${BUCKET_LIBUV_LIBRARY}" Threads::Threads)
        set(BUCKET_LIBUV_TARGET bucket_libuv)
    else()
        include(FetchContent)
        set(LIBUV_BUILD_SHARED OFF CACHE BOOL "" FORCE)
        set(LIBUV_BUILD_TESTS OFF CACHE BOOL "" FORCE)
        set(LIBUV_BUILD_BENCH OFF CACHE BOOL "" FORCE)
        FetchContent_Declare(libuv
            GIT_REPOSITORY https://github.com/libuv/libuv.git
            GIT_TAG v1.49.2
            GIT_SHALLOW TRUE)
        FetchContent_MakeAvailable(libuv)
        set(BUCKET_LIBUV_TARGET uv_a)
    endif()
    target_sources(bucket_sync_platform_libuv PRIVATE
        src/platform/libuv/file_io.cpp
        src/platform/libuv/dynamic_library.cpp
        src/platform/libuv/memory_stats.cpp)
    target_link_libraries(bucket_sync_platform_libuv PUBLIC
        ${BUCKET_LIBUV_TARGET} Threads::Threads)
endif()
target_link_libraries(bucket_sync_platform_libuv PUBLIC
    bucket_sync_platform)
target_compile_features(bucket_sync_platform_libuv PRIVATE cxx_std_20)
template_warnings(bucket_sync_platform_libuv)

add_library(bucket_sync_config STATIC
    src/base/config/config.cpp
    src/base/codec/url_codec.cpp
    third_party/ada/ada.cpp)
    target_include_directories(bucket_sync_config SYSTEM PRIVATE
        third_party/tomlplusplus/include
        third_party/ada)
    target_include_directories(bucket_sync_config PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/codec")
set_source_files_properties(third_party/ada/ada.cpp
    PROPERTIES COMPILE_OPTIONS "-Wno-error")
target_compile_definitions(bucket_sync_config PRIVATE TOML_EXCEPTIONS=0)
target_compile_features(bucket_sync_config PRIVATE cxx_std_20)
target_link_libraries(bucket_sync_config PUBLIC bucket_sync_contracts)
template_warnings(bucket_sync_config)

if(TEMPLATE_ARCH STREQUAL "32")
    find_path(BUCKET_OPENSSL_INCLUDE_DIR openssl/evp.h
        HINTS /opt/http-deps/include NO_DEFAULT_PATH)
    find_library(BUCKET_OPENSSL_CRYPTO_LIBRARY NAMES crypto
        HINTS /opt/http-deps/lib NO_DEFAULT_PATH)
    if(NOT BUCKET_OPENSSL_INCLUDE_DIR OR NOT BUCKET_OPENSSL_CRYPTO_LIBRARY)
        message(FATAL_ERROR
            "32-bit OpenSSL headers/libcrypto not found under /opt/http-deps")
    endif()
    add_library(bucket_openssl_crypto INTERFACE)
    target_include_directories(bucket_openssl_crypto INTERFACE
        "${BUCKET_OPENSSL_INCLUDE_DIR}")
    target_link_libraries(bucket_openssl_crypto INTERFACE
        "${BUCKET_OPENSSL_CRYPTO_LIBRARY}" Threads::Threads dl)
    set(BUCKET_CRYPTO_OPENSSL_TARGET bucket_openssl_crypto)
else()
    find_package(OpenSSL REQUIRED)
    set(BUCKET_CRYPTO_OPENSSL_TARGET OpenSSL::Crypto)
endif()

add_library(bucket_sync_crypto STATIC
    src/base/crypto/sha256.cpp)
target_compile_features(bucket_sync_crypto PRIVATE cxx_std_20)
target_link_libraries(bucket_sync_crypto PUBLIC
    bucket_sync_contracts)
target_link_libraries(bucket_sync_crypto PRIVATE
    ${BUCKET_CRYPTO_OPENSSL_TARGET})
template_warnings(bucket_sync_crypto)

add_library(bucket_sync_state STATIC
    src/base/state/state_store.cpp
    src/base/state/archive_manifest.cpp
    src/base/state/ownership_repository.cpp
    src/base/util/fsync.cpp)
    target_include_directories(bucket_sync_state SYSTEM PRIVATE
        third_party/nlohmann_json/include)
    target_include_directories(bucket_sync_state PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/util")
target_compile_features(bucket_sync_state PRIVATE cxx_std_20)
target_link_libraries(bucket_sync_state PUBLIC bucket_sync_contracts
    bucket_sync_crypto bucket_sync_platform)
template_warnings(bucket_sync_state)

add_library(bucket_sync_util STATIC
    src/base/util/memory.cpp
    src/base/vpk/vpk.cpp)
target_compile_features(bucket_sync_util PRIVATE cxx_std_20)
target_link_libraries(bucket_sync_util PUBLIC bucket_sync_contracts
    bucket_sync_platform)
template_warnings(bucket_sync_util)

add_library(bucket_sync_download STATIC
    src/base/download/target_policy.cpp
    src/base/download/downloader.cpp
    src/base/download/archive_sink.cpp
    src/base/download/archive_downloader.cpp
    src/base/download/file_sink.cpp
    src/base/download/file_downloader.cpp
    src/base/download/job_builder.cpp
    src/base/download/publisher.cpp
    src/base/download/resume_store.cpp
    src/base/download/retry.cpp
    src/base/download/sequential.cpp)
    target_include_directories(bucket_sync_download SYSTEM PRIVATE
        third_party/nlohmann_json/include)
    target_include_directories(bucket_sync_download PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/util"
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/vpk")
target_compile_features(bucket_sync_download PRIVATE cxx_std_20)
target_link_libraries(bucket_sync_download PUBLIC
    bucket_sync_contracts
    bucket_sync_config
    bucket_sync_crypto
    bucket_sync_state
    bucket_sync_util
    bucket_sync_platform
    bucket_sync_async)
template_warnings(bucket_sync_download)

add_library(bucket_sync_maintenance STATIC
    src/base/maintenance/maintenance.cpp
    src/base/maintenance/fs_ops.cpp
    src/base/maintenance/archive_gc.cpp)
target_compile_features(bucket_sync_maintenance PRIVATE cxx_std_20)
target_link_libraries(bucket_sync_maintenance PUBLIC
    bucket_sync_contracts
    bucket_sync_config
    bucket_sync_crypto
    bucket_sync_state
    bucket_sync_download)
template_warnings(bucket_sync_maintenance)

# OpenDAL is an outbound adapter. Domain targets depend on StorageBackend's
# header contract only; the executable/composition links this adapter.
add_library(bucket_sync_storage_opendal STATIC
    src/base/storage/backend.cpp)
target_include_directories(bucket_sync_storage_opendal SYSTEM PRIVATE
    third_party/opendal/include)
target_compile_features(bucket_sync_storage_opendal PRIVATE cxx_std_20)
target_link_libraries(bucket_sync_storage_opendal PUBLIC
    bucket_sync_contracts bucket_sync_config bucket_sync_platform)
target_link_libraries(bucket_sync_storage_opendal PRIVATE
    bucket_sync_platform_libuv)
template_warnings(bucket_sync_storage_opendal)

if(CMAKE_CXX_COMPILER_ID MATCHES "Clang")
file(GLOB_RECURSE BUCKET_SRC_SOURCES CONFIGURE_DEPENDS
     "${CMAKE_CURRENT_SOURCE_DIR}/src/*.cpp")
# slf4j/spdlog's fmt implementation intentionally uses raw buffers; it is a
# system-header dependency, and this translation unit stays outside the
# project-owned unsafe-buffer gate.
list(REMOVE_ITEM BUCKET_SRC_SOURCES
     "${CMAKE_CURRENT_SOURCE_DIR}/src/base/async/async_log.cpp"
     "${CMAKE_CURRENT_SOURCE_DIR}/src/extension/diagnostics.cpp"
     "${CMAKE_CURRENT_SOURCE_DIR}/src/extension/extension.cpp"
     "${CMAKE_CURRENT_SOURCE_DIR}/src/extension/status_view.cpp")
set_source_files_properties(${BUCKET_SRC_SOURCES}
    PROPERTIES COMPILE_OPTIONS "-Wunsafe-buffer-usage")

# Tests are project code too: keep their span/buffer hygiene enforced. Vendored
# gtest/headers stay system includes.
file(GLOB BUCKET_TEST_SOURCES CONFIGURE_DEPENDS
     "${CMAKE_CURRENT_SOURCE_DIR}/tests/*.cpp")
set_source_files_properties(${BUCKET_TEST_SOURCES}
    PROPERTIES COMPILE_OPTIONS "-Wunsafe-buffer-usage")
endif()
add_library(template_async_log STATIC src/base/async/async_log.cpp)
target_include_directories(template_async_log
    PUBLIC include
    SYSTEM PRIVATE third_party/spdlog/include)
target_link_libraries(template_async_log PUBLIC pthread)
target_compile_options(template_async_log PRIVATE -pthread)
template_warnings(template_async_log)
if(TEMPLATE_DISABLE_AVX2)
    target_compile_definitions(template_base PRIVATE TEMPLATE_DISABLE_AVX2=1)
endif()

# ------------------------------------------------------- archive stack
set(BUCKET_ARCHIVE_TARGET "")
if(BUCKET_ENABLE_ARCHIVE AND NOT TEMPLATE_ARCH STREQUAL "32"
   AND NOT BUCKET_ALLOW_HOST_ARCH_ARCHIVE)
    if(TEMPLATE_BUILD_EXTENSION)
        message(FATAL_ERROR
            "The vendored archive stack is 32-bit; build the extension with "
            "-DTEMPLATE_ARCH=32")
    endif()
    message(STATUS "archive stack is 32-bit; skipped for TEMPLATE_ARCH=${TEMPLATE_ARCH}")
elseif(BUCKET_ENABLE_ARCHIVE)
    if(TEMPLATE_BUILD_EXTENSION AND NOT TEMPLATE_ARCH STREQUAL "32")
        message(FATAL_ERROR "The SourceMod extension archive stack must be 32-bit")
    endif()
    find_path(BUCKET_ARCHIVE_INCLUDE_DIR archive.h
        HINTS "${BUCKET_ARCHIVE_ROOT}/include" NO_DEFAULT_PATH)
    find_library(BUCKET_LIBARCHIVE_LIBRARY NAMES archive
        HINTS "${BUCKET_ARCHIVE_ROOT}/lib" NO_DEFAULT_PATH)
    find_library(BUCKET_LIBZSTD_LIBRARY NAMES zstd
        HINTS "${BUCKET_ARCHIVE_ROOT}/lib" NO_DEFAULT_PATH)
    find_library(BUCKET_LIBZ_LIBRARY NAMES z
        HINTS "${BUCKET_ARCHIVE_ROOT}/lib" NO_DEFAULT_PATH)

    if(BUCKET_ARCHIVE_INCLUDE_DIR AND BUCKET_LIBARCHIVE_LIBRARY AND
       BUCKET_LIBZSTD_LIBRARY AND BUCKET_LIBZ_LIBRARY)
        add_library(bucket_archive INTERFACE)
        target_include_directories(bucket_archive SYSTEM INTERFACE
            "${BUCKET_ARCHIVE_INCLUDE_DIR}")
        target_link_libraries(bucket_archive INTERFACE
            "${BUCKET_LIBARCHIVE_LIBRARY}"
            "${BUCKET_LIBZSTD_LIBRARY}"
            "${BUCKET_LIBZ_LIBRARY}"
            Threads::Threads dl m)
        set(BUCKET_ARCHIVE_TARGET bucket_archive)
        message(STATUS "archive stack: ${BUCKET_ARCHIVE_ROOT} "
                       "(libarchive/zstd/zlib static)")
    elseif(TEMPLATE_BUILD_EXTENSION)
        message(FATAL_ERROR
            "Static archive stack not found under ${BUCKET_ARCHIVE_ROOT}.\n"
            "Build it with containers/build/Containerfile (image "
            "bucket-build:local) or set BUCKET_ARCHIVE_ROOT.\n"
            "Set -DBUCKET_ENABLE_ARCHIVE=OFF only to build without archive support.")
    else()
        message(STATUS "archive stack not found under ${BUCKET_ARCHIVE_ROOT}; "
                       "archive reader target disabled")
    endif()
endif()

if(BUCKET_ARCHIVE_TARGET)
    if(TEMPLATE_BUILD_EXTENSION AND NOT TEMPLATE_ARCH STREQUAL "32")
        message(FATAL_ERROR
            "The vendored archive stack is 32-bit; build the extension with "
            "-DTEMPLATE_ARCH=32")
    endif()
    # The port carries only the compile-time capability flag. The concrete
    # libarchive/zstd adapter is linked by the runtime/composition root.
    add_library(bucket_sync_archive_port INTERFACE)
    target_link_libraries(bucket_sync_archive_port INTERFACE
        bucket_sync_contracts)
    target_compile_definitions(bucket_sync_archive_port INTERFACE
        BUCKET_ARCHIVE_ENABLED=1)

    add_library(bucket_sync_archive_libarchive STATIC
        src/base/archive/archive.cpp)
    target_link_libraries(bucket_sync_archive_libarchive PUBLIC
        bucket_sync_archive_port)
    target_link_libraries(bucket_sync_archive_libarchive PRIVATE
        ${BUCKET_ARCHIVE_TARGET})
    target_compile_features(bucket_sync_archive_libarchive PRIVATE cxx_std_20)
    template_warnings(bucket_sync_archive_libarchive)

    target_link_libraries(bucket_sync_download PUBLIC bucket_sync_archive_port)
endif()

# ------------------------------------------------------------ HTTP/remote
# Static 32-bit libcurl/OpenSSL built by containers/build/Containerfile. The
# HTTP target itself always exists; the curl implementation is compiled in only
# when the static stack is present, so host tests without it still link.
set(BUCKET_HTTP_ROOT "/opt/http-deps" CACHE PATH
    "Prefix with static libcurl/OpenSSL (built by containers/build/Containerfile)")
option(BUCKET_ENABLE_HTTP "Link the static libcurl stack into the extension" ON)
option(BUCKET_ALLOW_HOST_ARCH_HTTP
    "Allow non-32 hosts to discover curl libraries under BUCKET_HTTP_ROOT" OFF)

set(BUCKET_HTTP_TARGET "")
if(BUCKET_ENABLE_HTTP AND (TEMPLATE_ARCH STREQUAL "32"
                           OR BUCKET_ALLOW_HOST_ARCH_HTTP))
    if(TEMPLATE_BUILD_EXTENSION AND NOT TEMPLATE_ARCH STREQUAL "32")
        message(FATAL_ERROR "The SourceMod extension HTTP stack must be 32-bit")
    endif()
    find_path(BUCKET_CURL_INCLUDE_DIR curl/curl.h
        HINTS "${BUCKET_HTTP_ROOT}/include" NO_DEFAULT_PATH)
    find_library(BUCKET_CURL_LIBRARY NAMES curl
        HINTS "${BUCKET_HTTP_ROOT}/lib" NO_DEFAULT_PATH)
    find_library(BUCKET_OPENSSL_SSL_LIBRARY NAMES ssl
        HINTS "${BUCKET_HTTP_ROOT}/lib" NO_DEFAULT_PATH)
    find_library(BUCKET_OPENSSL_CRYPTO_LIBRARY NAMES crypto
        HINTS "${BUCKET_HTTP_ROOT}/lib" NO_DEFAULT_PATH)
    if(BUCKET_CURL_INCLUDE_DIR AND BUCKET_CURL_LIBRARY AND
       BUCKET_OPENSSL_SSL_LIBRARY AND BUCKET_OPENSSL_CRYPTO_LIBRARY)
        if(BUCKET_LIBZ_LIBRARY)
            set(BUCKET_CURL_ZLIB "${BUCKET_LIBZ_LIBRARY}")
        else()
            find_library(BUCKET_CURL_ZLIB NAMES z)
        endif()
        add_library(bucket_http INTERFACE)
        target_include_directories(bucket_http SYSTEM INTERFACE
            "${BUCKET_CURL_INCLUDE_DIR}")
        target_link_libraries(bucket_http INTERFACE
            "${BUCKET_CURL_LIBRARY}"
            "${BUCKET_OPENSSL_SSL_LIBRARY}"
            "${BUCKET_OPENSSL_CRYPTO_LIBRARY}"
            "${BUCKET_CURL_ZLIB}"
            Threads::Threads dl m)
        set(BUCKET_HTTP_TARGET bucket_http)
        message(STATUS "http stack: ${BUCKET_HTTP_ROOT} (libcurl/OpenSSL static)")
    elseif(TEMPLATE_BUILD_EXTENSION)
        message(FATAL_ERROR
            "Static libcurl/OpenSSL not found under ${BUCKET_HTTP_ROOT}.\n"
            "Build it with containers/build/Containerfile (image "
            "bucket-build:local) or set BUCKET_HTTP_ROOT.\n"
            "Set -DBUCKET_ENABLE_HTTP=OFF only to build without remote sources.")
    else()
        message(STATUS "http stack not found under ${BUCKET_HTTP_ROOT}; "
                       "remote URL support disabled")
    endif()
endif()

add_library(bucket_sync_http STATIC src/base/http/http.cpp)
if(NOT BUCKET_HTTP_TARGET)
    target_sources(bucket_sync_http PRIVATE
        src/base/http/http_unavailable.cpp)
endif()
target_link_libraries(bucket_sync_http PUBLIC bucket_sync_contracts)
target_compile_features(bucket_sync_http PRIVATE cxx_std_20)
template_warnings(bucket_sync_http)
set(BUCKET_HTTP_ADAPTER_TARGET "")
if(BUCKET_HTTP_TARGET)
    add_library(bucket_sync_http_curl STATIC src/base/http/http_curl.cpp)
    target_link_libraries(bucket_sync_http_curl PUBLIC bucket_sync_http)
    target_link_libraries(bucket_sync_http_curl PRIVATE ${BUCKET_HTTP_TARGET})
    target_compile_definitions(bucket_sync_http_curl PRIVATE
        BUCKET_HTTP_ENABLED=1)
    target_compile_features(bucket_sync_http_curl PRIVATE cxx_std_20)
    template_warnings(bucket_sync_http_curl)
    set(BUCKET_HTTP_ADAPTER_TARGET bucket_sync_http_curl)
endif()

add_library(bucket_sync_remote STATIC src/base/remote/remote.cpp
    src/remote/http_gateway.cpp
    src/remote/steam_details.cpp
    src/remote/steam_graph.cpp)
target_include_directories(bucket_sync_remote PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}/src/remote")
target_include_directories(bucket_sync_remote SYSTEM PRIVATE
    third_party/nlohmann_json/include)
target_link_libraries(bucket_sync_remote PUBLIC
    bucket_sync_contracts bucket_sync_http)
target_compile_features(bucket_sync_remote PRIVATE cxx_std_20)
template_warnings(bucket_sync_remote)

# Test/extension convenience: all domain modules plus the selected concrete
# adapters. Domain targets above never link this aggregate.
add_library(bucket_sync_runtime INTERFACE)
target_link_libraries(bucket_sync_runtime INTERFACE
    bucket_sync_async
    bucket_sync_config
    bucket_sync_crypto
    bucket_sync_state
    bucket_sync_util
    bucket_sync_download
    bucket_sync_maintenance
    bucket_sync_remote
    bucket_sync_platform_libuv
    bucket_sync_storage_opendal)
if(BUCKET_ARCHIVE_TARGET)
    target_link_libraries(bucket_sync_runtime INTERFACE
        bucket_sync_archive_libarchive)
endif()
if(BUCKET_HTTP_TARGET)
    target_link_libraries(bucket_sync_runtime INTERFACE
        ${BUCKET_HTTP_ADAPTER_TARGET})
endif()

if(TEMPLATE_BUILD_TESTS)
    enable_testing()
    find_package(Python3 COMPONENTS Interpreter REQUIRED)
    set(BUILD_GMOCK OFF CACHE BOOL "" FORCE)
    set(INSTALL_GTEST OFF CACHE BOOL "" FORCE)
    set(gtest_force_shared_crt ON CACHE BOOL "" FORCE)
    add_subdirectory(third_party/googletest EXCLUDE_FROM_ALL)
    foreach(gtest_target gtest gtest_main)
        if(TARGET ${gtest_target})
            target_compile_options(${gtest_target} PRIVATE -Wno-error)
        endif()
    endforeach()

    add_executable(template_tests tests/test_distance.cpp)
    target_link_libraries(template_tests PRIVATE template_base)
    template_warnings(template_tests)
    add_test(NAME distance COMMAND template_tests)

    add_test(NAME bucket_sync_module_boundaries
             COMMAND Python3::Interpreter
                     ${CMAKE_CURRENT_SOURCE_DIR}/scripts/check_module_boundaries.py)
    add_test(NAME bucket_sync_architecture_self_test
             COMMAND Python3::Interpreter
                     ${CMAKE_CURRENT_SOURCE_DIR}/scripts/check_module_boundaries.py
                     --self-test)

    add_executable(smoke_dispatch tests/smoke_dispatch.cpp)
    target_link_libraries(smoke_dispatch PRIVATE template_base)
    template_warnings(smoke_dispatch)
    add_test(NAME smoke_dispatch COMMAND smoke_dispatch)
    set_tests_properties(smoke_dispatch PROPERTIES LABELS "smoke;isa")

    add_executable(smoke_edge tests/smoke_edge.cpp)
    target_link_libraries(smoke_edge PRIVATE template_base)
    template_warnings(smoke_edge)
    add_test(NAME smoke_edge COMMAND smoke_edge)
    set_tests_properties(smoke_edge PROPERTIES LABELS "smoke;isa")

    add_executable(bucket_sync_vpk_tests tests/test_vpk.cpp)
    target_include_directories(bucket_sync_vpk_tests PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/vpk")
    target_link_libraries(bucket_sync_vpk_tests PRIVATE bucket_sync_runtime)
    template_warnings(bucket_sync_vpk_tests)
    add_test(NAME bucket_sync_vpk COMMAND bucket_sync_vpk_tests)

    add_executable(bucket_sync_state_tests tests/test_state_store.cpp)
    target_link_libraries(bucket_sync_state_tests PRIVATE bucket_sync_runtime)
    template_warnings(bucket_sync_state_tests)
    add_test(NAME bucket_sync_state COMMAND bucket_sync_state_tests)

    add_executable(bucket_sync_malformed_inputs_tests
        tests/test_malformed_inputs.cpp)
    target_include_directories(bucket_sync_malformed_inputs_tests PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/codec"
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/vpk"
        "${CMAKE_CURRENT_SOURCE_DIR}/src/remote")
    target_include_directories(bucket_sync_malformed_inputs_tests SYSTEM PRIVATE
        third_party/nlohmann_json/include)
    target_link_libraries(bucket_sync_malformed_inputs_tests PRIVATE
        bucket_sync_runtime)
    template_warnings(bucket_sync_malformed_inputs_tests)
    add_test(NAME bucket_sync_malformed_inputs
             COMMAND bucket_sync_malformed_inputs_tests)
    set_tests_properties(bucket_sync_malformed_inputs PROPERTIES TIMEOUT 60)

    add_executable(bucket_sync_result_tests tests/test_result.cpp)
    target_link_libraries(bucket_sync_result_tests PRIVATE bucket_sync_runtime)
    target_include_directories(bucket_sync_result_tests SYSTEM PRIVATE
        third_party/tl_expected/include)
    template_warnings(bucket_sync_result_tests)
    add_test(NAME bucket_sync_result COMMAND bucket_sync_result_tests)

    add_executable(bucket_sync_progress_bar_tests tests/test_progress_bar.cpp)
    target_include_directories(bucket_sync_progress_bar_tests PRIVATE
        include/extension)
    target_link_libraries(bucket_sync_progress_bar_tests PRIVATE bucket_sync_async)
    template_warnings(bucket_sync_progress_bar_tests)
    add_test(NAME bucket_sync_progress_bar COMMAND bucket_sync_progress_bar_tests)

    add_executable(bucket_sync_downloader_tests tests/test_downloader.cpp)
    target_include_directories(bucket_sync_downloader_tests PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/download")
    target_link_libraries(bucket_sync_downloader_tests PRIVATE bucket_sync_runtime)
    template_warnings(bucket_sync_downloader_tests)
    add_test(NAME bucket_sync_downloader COMMAND bucket_sync_downloader_tests)

    add_executable(bucket_sync_backend_tests tests/test_backend.cpp)
    target_link_libraries(bucket_sync_backend_tests PRIVATE bucket_sync_runtime)
    template_warnings(bucket_sync_backend_tests)
    add_test(NAME bucket_sync_backend COMMAND bucket_sync_backend_tests)

    add_executable(bucket_sync_progress_tests tests/test_progress.cpp)
    target_link_libraries(bucket_sync_progress_tests PRIVATE bucket_sync_async)
    template_warnings(bucket_sync_progress_tests)
    add_test(NAME bucket_sync_progress COMMAND bucket_sync_progress_tests)


    add_executable(bucket_sync_event_sink_tests tests/test_event_sink.cpp)
    target_link_libraries(bucket_sync_event_sink_tests PRIVATE bucket_sync_runtime)
    template_warnings(bucket_sync_event_sink_tests)
    add_test(NAME bucket_sync_event_sink COMMAND bucket_sync_event_sink_tests)
    add_executable(bucket_sync_async_tests tests/test_async.cpp)
    target_include_directories(bucket_sync_async_tests PRIVATE
        include/extension)
    target_link_libraries(bucket_sync_async_tests PRIVATE bucket_sync_async)
    template_warnings(bucket_sync_async_tests)
    add_test(NAME bucket_sync_async COMMAND bucket_sync_async_tests)

    add_executable(bucket_sync_config_tests tests/test_config.cpp)
    target_link_libraries(bucket_sync_config_tests PRIVATE bucket_sync_runtime)
    template_warnings(bucket_sync_config_tests)
    add_test(NAME bucket_sync_config COMMAND bucket_sync_config_tests)

    add_executable(bucket_sync_config_store_tests
        tests/test_config_store.cpp
        src/extension/config_store.cpp)
    target_include_directories(bucket_sync_config_store_tests PRIVATE
        include/extension)
    target_link_libraries(bucket_sync_config_store_tests PRIVATE bucket_sync_runtime)
    template_warnings(bucket_sync_config_store_tests)
    add_test(NAME bucket_sync_config_store COMMAND bucket_sync_config_store_tests)

    add_executable(bucket_sync_maintenance_report_tests
        tests/test_maintenance_report.cpp)
    target_link_libraries(bucket_sync_maintenance_report_tests PRIVATE
        bucket_sync_runtime)
    template_warnings(bucket_sync_maintenance_report_tests)
    add_test(NAME bucket_sync_maintenance_report
             COMMAND bucket_sync_maintenance_report_tests)

    add_executable(bucket_sync_ownership_tests
        tests/test_ownership_repository.cpp)
    target_link_libraries(bucket_sync_ownership_tests PRIVATE bucket_sync_runtime)
    template_warnings(bucket_sync_ownership_tests)
    add_test(NAME bucket_sync_ownership COMMAND bucket_sync_ownership_tests)

    add_executable(bucket_sync_platform_tests
        tests/test_platform_file.cpp)
    target_link_libraries(bucket_sync_platform_tests PRIVATE
        bucket_sync_platform_libuv)
    template_warnings(bucket_sync_platform_tests)
    add_test(NAME bucket_sync_platform COMMAND bucket_sync_platform_tests)

    add_executable(bucket_sync_status_view_tests
        tests/test_status_view.cpp
        src/extension/status_view.cpp)
    target_include_directories(bucket_sync_status_view_tests PRIVATE
        include/extension)
    target_link_libraries(bucket_sync_status_view_tests PRIVATE bucket_sync_async)
    template_warnings(bucket_sync_status_view_tests)
    add_test(NAME bucket_sync_status_view COMMAND bucket_sync_status_view_tests)

    add_executable(bucket_sync_status_query_tests
        tests/test_status_query_service.cpp
        src/extension/config_store.cpp
        src/extension/status_query_service.cpp)
    target_include_directories(bucket_sync_status_query_tests PRIVATE
        include/extension)
    target_link_libraries(bucket_sync_status_query_tests PRIVATE
        bucket_sync_runtime)
    template_warnings(bucket_sync_status_query_tests)
    add_test(NAME bucket_sync_status_query
             COMMAND bucket_sync_status_query_tests)

    add_executable(bucket_sync_run_controller_tests
        tests/test_run_controller.cpp
        src/extension/run_controller.cpp)
    target_include_directories(bucket_sync_run_controller_tests PRIVATE
        include/extension)
    target_link_libraries(bucket_sync_run_controller_tests PRIVATE bucket_sync_async)
    template_warnings(bucket_sync_run_controller_tests)
    add_test(NAME bucket_sync_run_controller
             COMMAND bucket_sync_run_controller_tests)

    add_executable(bucket_sync_remote_tests tests/test_remote.cpp)
    target_link_libraries(bucket_sync_remote_tests PRIVATE bucket_sync_remote)
    template_warnings(bucket_sync_remote_tests)
    add_test(NAME bucket_sync_remote COMMAND bucket_sync_remote_tests)

    if(BUCKET_ARCHIVE_TARGET AND (TEMPLATE_ARCH STREQUAL "32"
                                  OR BUCKET_ALLOW_HOST_ARCH_ARCHIVE))
        add_executable(bucket_sync_archive_tests tests/test_archive.cpp)
        target_link_libraries(bucket_sync_archive_tests PRIVATE
            bucket_sync_runtime)
        target_link_libraries(bucket_sync_archive_tests PRIVATE
            ${BUCKET_ARCHIVE_TARGET})
        target_compile_definitions(bucket_sync_archive_tests PRIVATE
            BUCKET_TEST_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/tests/data")
        template_warnings(bucket_sync_archive_tests)
        add_test(NAME bucket_sync_archive COMMAND bucket_sync_archive_tests)
    endif()

    add_executable(bucket_sync_fault_injection_tests
        tests/test_fault_injection.cpp)
    target_link_libraries(bucket_sync_fault_injection_tests PRIVATE
        bucket_sync_runtime)
    if(BUCKET_ARCHIVE_TARGET)
        target_link_libraries(bucket_sync_fault_injection_tests PRIVATE
            ${BUCKET_ARCHIVE_TARGET})
    endif()
    template_warnings(bucket_sync_fault_injection_tests)
    add_test(NAME bucket_sync_fault_injection
             COMMAND bucket_sync_fault_injection_tests)
    set_tests_properties(bucket_sync_fault_injection PROPERTIES TIMEOUT 180)

    add_executable(bucket_sync_fs_safety_gtest
        tests/test_fs_safety_gtest.cpp)
    target_link_libraries(bucket_sync_fs_safety_gtest PRIVATE
        bucket_sync_runtime GTest::gtest_main)
    target_include_directories(bucket_sync_fs_safety_gtest SYSTEM PRIVATE
        third_party/googletest/googletest/include)
    target_include_directories(bucket_sync_fs_safety_gtest PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/download"
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/maintenance")
    template_warnings(bucket_sync_fs_safety_gtest)
    add_test(NAME bucket_sync_fs_safety
             COMMAND bucket_sync_fs_safety_gtest)

    add_executable(third_party_tests tests/test_third_party.cpp)
    target_include_directories(third_party_tests SYSTEM PRIVATE
        third_party/readerwriterqueue
        third_party/spscqueue
        third_party/tinyfsm
        third_party/spdlog/include)
    target_compile_features(third_party_tests PRIVATE cxx_std_20)
    target_link_libraries(third_party_tests PRIVATE pthread)
    template_warnings(third_party_tests)
    add_test(NAME third_party COMMAND third_party_tests)

    add_executable(async_log_tests tests/test_async_log.cpp)
    target_link_libraries(async_log_tests PRIVATE template_async_log)
    template_warnings(async_log_tests)
    add_test(NAME async_log COMMAND async_log_tests)

    add_custom_target(check_isa
        COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/scripts/audit_isa.sh
                $<TARGET_FILE:template_tests>
        DEPENDS template_tests
        COMMENT "Auditing baseline functions for ISA instructions")
endif()

if(TEMPLATE_BUILD_FUZZERS)
    if(NOT CMAKE_CXX_COMPILER_ID MATCHES "Clang")
        message(FATAL_ERROR "TEMPLATE_BUILD_FUZZERS requires Clang (libFuzzer)")
    endif()
    set(BUCKET_FUZZ_FLAGS -fsanitize=fuzzer,address,undefined
        -fno-sanitize-recover=all -fno-omit-frame-pointer)

    add_executable(bucket_sync_fuzz_json fuzz/fuzz_json.cpp)
    target_include_directories(bucket_sync_fuzz_json PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}/src/remote")
    target_include_directories(bucket_sync_fuzz_json SYSTEM PRIVATE
        third_party/nlohmann_json/include)
    target_link_libraries(bucket_sync_fuzz_json PRIVATE bucket_sync_contracts)
    target_compile_options(bucket_sync_fuzz_json PRIVATE ${BUCKET_FUZZ_FLAGS})
    target_link_options(bucket_sync_fuzz_json PRIVATE
        -fsanitize=fuzzer,address,undefined)
    template_warnings(bucket_sync_fuzz_json)

    add_executable(bucket_sync_fuzz_url_codec
        fuzz/fuzz_url_codec.cpp
        src/base/codec/url_codec.cpp
        third_party/ada/ada.cpp)
    target_include_directories(bucket_sync_fuzz_url_codec PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/codec")
    target_include_directories(bucket_sync_fuzz_url_codec SYSTEM PRIVATE
        third_party/ada)
    target_link_libraries(bucket_sync_fuzz_url_codec PRIVATE bucket_sync_contracts)
    target_compile_options(bucket_sync_fuzz_url_codec PRIVATE ${BUCKET_FUZZ_FLAGS})
    target_link_options(bucket_sync_fuzz_url_codec PRIVATE
        -fsanitize=fuzzer,address,undefined)
    template_warnings(bucket_sync_fuzz_url_codec)

    add_executable(bucket_sync_fuzz_vpk
        fuzz/fuzz_vpk.cpp
        src/base/vpk/vpk.cpp)
    target_include_directories(bucket_sync_fuzz_vpk PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/vpk")
    target_link_libraries(bucket_sync_fuzz_vpk PRIVATE bucket_sync_contracts)
    target_compile_options(bucket_sync_fuzz_vpk PRIVATE ${BUCKET_FUZZ_FLAGS})
    target_link_options(bucket_sync_fuzz_vpk PRIVATE
        -fsanitize=fuzzer,address,undefined)
    template_warnings(bucket_sync_fuzz_vpk)

    add_executable(bucket_sync_fuzz_toml
        fuzz/fuzz_toml.cpp
        src/base/config/config.cpp
        src/base/codec/url_codec.cpp
        third_party/ada/ada.cpp)
    target_include_directories(bucket_sync_fuzz_toml PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}/src/base/codec")
    target_include_directories(bucket_sync_fuzz_toml SYSTEM PRIVATE
        third_party/tomlplusplus/include
        third_party/ada)
    target_link_libraries(bucket_sync_fuzz_toml PRIVATE bucket_sync_contracts)
    target_compile_definitions(bucket_sync_fuzz_toml PRIVATE TOML_EXCEPTIONS=0)
    target_compile_options(bucket_sync_fuzz_toml PRIVATE ${BUCKET_FUZZ_FLAGS})
    target_link_options(bucket_sync_fuzz_toml PRIVATE
        -fsanitize=fuzzer,address,undefined)
    template_warnings(bucket_sync_fuzz_toml)
endif()

if(TEMPLATE_BUILD_BENCH)
    add_executable(template_bench bench/bench_distance.cpp)
    target_include_directories(template_bench PRIVATE third_party/nanobench)
    target_link_libraries(template_bench PRIVATE template_base)
    # nanobench is vendored third-party code; keep project warnings strict.
    target_compile_options(template_bench PRIVATE -Wno-error)

endif()


# ------------------------------------------------------------- SM extension
if(TEMPLATE_BUILD_EXTENSION)
    find_path(SM_SDK_HEADER smsdk_ext.h
        PATHS "${SM_SDK_DIR}/public" "${SM_SDK_DIR}/public/sourcepawn"
        NO_DEFAULT_PATH)
    find_path(HL2SDK_HEADER tier1.h
        PATHS "${HL2SDK_DIR}/public/tier1" "${HL2SDK_DIR}/public"
        NO_DEFAULT_PATH)
    if(TEMPLATE_EXT_NEEDS_METAMOD)
        find_path(MMSOURCE_HEADER ISmmPlugin.h
            PATHS "${MMSOURCE_DIR}/core" "${MMSOURCE_DIR}/core/sourcehook"
            NO_DEFAULT_PATH)
    endif()

    if(SM_SDK_HEADER AND HL2SDK_HEADER AND
       (NOT TEMPLATE_EXT_NEEDS_METAMOD OR MMSOURCE_HEADER))
        if(TEMPLATE_SM_API_MAX GREATER 0 AND EXISTS "${SM_SDK_DIR}/public/IExtensionSys.h")
            file(STRINGS "${SM_SDK_DIR}/public/IExtensionSys.h" _sm_api_lines
                REGEX "^#define[ \t]+SMINTERFACE_EXTENSIONAPI_VERSION[ \t]+[0-9]+")
            if(_sm_api_lines)
                list(GET _sm_api_lines 0 _sm_api_line)
                string(REGEX MATCH "[0-9]+" _sm_api_version "${_sm_api_line}")
                if(_sm_api_version GREATER TEMPLATE_SM_API_MAX)
                    message(FATAL_ERROR
                        "SourceMod SDK extension API ${_sm_api_version} exceeds "
                        "TEMPLATE_SM_API_MAX=${TEMPLATE_SM_API_MAX}.\n"
                        "Use headers matching the target server (L4D2/SM1.12 needs 1.12 headers), "
                        "or raise TEMPLATE_SM_API_MAX only if you know the server supports it.")
                endif()
            else()
                message(WARNING "Could not parse SMINTERFACE_EXTENSIONAPI_VERSION from "
                                "${SM_SDK_DIR}/public/IExtensionSys.h")
            endif()
        endif()

        set(TEMPLATE_STDCXX_FLAG "")
        if(TEMPLATE_STATIC_LIBSTDCXX)
            set(_template_stdcxx_arch_flag "")
            if(TEMPLATE_ARCH STREQUAL "32")
                set(_template_stdcxx_arch_flag "-m32")
            elseif(TEMPLATE_ARCH STREQUAL "64")
                set(_template_stdcxx_arch_flag "-m64")
            endif()
            execute_process(
                COMMAND ${CMAKE_CXX_COMPILER} ${_template_stdcxx_arch_flag} -print-file-name=libstdc++.a
                OUTPUT_VARIABLE _template_stdcxx_a
                OUTPUT_STRIP_TRAILING_WHITESPACE
                ERROR_QUIET)
            if(NOT IS_ABSOLUTE "${_template_stdcxx_a}" OR NOT EXISTS "${_template_stdcxx_a}")
                file(GLOB _template_stdcxx_candidates
                    "/usr/lib/gcc/*/*/${TEMPLATE_ARCH}/libstdc++.a"
                    "/usr/lib/gcc/*/*/libstdc++.a")
                if(_template_stdcxx_candidates)
                    list(GET _template_stdcxx_candidates 0 _template_stdcxx_a)
                endif()
            endif()
            if(IS_ABSOLUTE "${_template_stdcxx_a}" AND EXISTS "${_template_stdcxx_a}")
                get_filename_component(_template_stdcxx_dir "${_template_stdcxx_a}" DIRECTORY)
                list(APPEND TEMPLATE_STDCXX_FLAG "-static-libstdc++" "-L${_template_stdcxx_dir}")
            else()
                message(FATAL_ERROR
                    "TEMPLATE_STATIC_LIBSTDCXX=ON but libstdc++.a was not found.\n"
                    "Install the 32-bit static C++ runtime (e.g. libstdc++-static.i686), "
                    "or set TEMPLATE_STATIC_LIBSTDCXX=OFF explicitly (NOT recommended for L4D2).")
            endif()
        endif()

        add_library(template_ext SHARED
            src/extension/extension.cpp
            src/extension/diagnostics.cpp
            src/extension/config_store.cpp
            src/extension/config_service.cpp
            src/extension/composition_root.cpp
            src/extension/maintenance.cpp
            src/extension/run_controller.cpp
            src/extension/sync_service.cpp
            src/extension/status_query_service.cpp
            src/extension/status_view.cpp
            "${SM_SDK_DIR}/public/smsdk_ext.cpp")
        # SDK glue is third-party code: keep the project's -Werror for our
        # sources but not for smsdk_ext.cpp.
        set_source_files_properties("${SM_SDK_DIR}/public/smsdk_ext.cpp"
            PROPERTIES COMPILE_OPTIONS "-Wno-error")
        target_link_libraries(template_ext PRIVATE bucket_sync_runtime)
        if(TEMPLATE_EXT_ASYNC_LOG)
            target_sources(template_ext PRIVATE src/base/async/async_log.cpp)
        endif()
        target_include_directories(template_ext PRIVATE
            include include/extension src)
        # SDK / third-party headers are not ours to fix: keep them out of the
        # project's warning profile (template rule: SDK code is -isystem).
        target_include_directories(template_ext SYSTEM PRIVATE
            "${SM_SDK_DIR}/public"
            "${SM_SDK_DIR}/public/amtl"
            "${SM_SDK_DIR}/public/sourcepawn"
            "${SM_SDK_DIR}/sourcepawn/include"
            "${HL2SDK_DIR}/public"
            "${HL2SDK_DIR}/public/engine"
            "${HL2SDK_DIR}/public/tier1"
            "${HL2SDK_DIR}/public/game/server")
        if(TEMPLATE_EXT_NEEDS_METAMOD)
            target_include_directories(template_ext SYSTEM PRIVATE
                "${MMSOURCE_DIR}/core"
                "${MMSOURCE_DIR}/core/sourcehook")
        endif()
        if(TEMPLATE_EXT_ASYNC_LOG)
            target_include_directories(template_ext SYSTEM PRIVATE
                third_party/spdlog/include)
        endif()
        target_compile_options(template_ext PRIVATE
            ${TEMPLATE_TARGET_FLAGS} -fPIC -fvisibility=hidden -pthread)
        target_link_options(template_ext PRIVATE
            ${TEMPLATE_TARGET_FLAGS} -shared -static-libgcc ${TEMPLATE_STDCXX_FLAG}
            -pthread -Wl,--strip-debug -Wl,-z,relro,-z,now)
        target_link_directories(template_ext PRIVATE "${HL2SDK_DIR}/lib/linux")
        if(EXISTS "${HL2SDK_DIR}/lib/linux/tier1_i486.a")
            target_link_libraries(template_ext PRIVATE
                "${HL2SDK_DIR}/lib/linux/tier1_i486.a" dl m pthread)
        else()
            target_link_libraries(template_ext PRIVATE tier1 dl m pthread)
        endif()
        # Tier0/vstdlib are provided by the game; explicit NEEDED entries keep
        # ConColorMsg/ConMsg resolvable when the extension loads.
        foreach(_tier_lib tier0_srv vstdlib_srv)
            if(EXISTS "${HL2SDK_DIR}/lib/linux/lib${_tier_lib}.so")
                target_link_libraries(template_ext PRIVATE
                    "${HL2SDK_DIR}/lib/linux/lib${_tier_lib}.so")
            endif()
        endforeach()
        set_target_properties(template_ext PROPERTIES
            PREFIX "" OUTPUT_NAME "bucket_sync.ext.2.l4d2")

        add_custom_target(check_glibc
            COMMAND ${CMAKE_COMMAND}
                -DSO=$<TARGET_FILE:template_ext>
                -DGLIBC_MAX=${TEMPLATE_GLIBC_MAX}
                -P ${CMAKE_CURRENT_SOURCE_DIR}/cmake/check_glibc.cmake
            DEPENDS template_ext
            COMMENT "Checking GLIBC symbol ceiling")

        if(TEMPLATE_ARCH STREQUAL "32" OR TEMPLATE_ARCH STREQUAL "64")
            set(_template_abi_arch "${TEMPLATE_ARCH}")
        else()
            set(_template_abi_arch "auto")
        endif()
        add_custom_target(check_abi
            COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/scripts/check_extension_abi.sh
                $<TARGET_FILE:template_ext> ${_template_abi_arch} ${TEMPLATE_GLIBC_MAX} "${TEMPLATE_ABI_UND_SYMBOL_PATTERN}"
            DEPENDS template_ext
            COMMENT "Checking extension ABI (ELF class, libstdc++, tier0/vstdlib, GLIBC)")
    else()
        message(STATUS "SM/HL2/MM SDK not found - extension target skipped "
                       "(set SM_SDK_DIR/HL2SDK_DIR/MMSOURCE_DIR)")
    endif()
endif()
