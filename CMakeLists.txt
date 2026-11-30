cmake_minimum_required(VERSION 3.16)
project(sourcemod_cpp_ext_template LANGUAGES CXX)

# The extension uses AsyncLog for worker-thread diagnostics.
set(TEMPLATE_EXT_ASYNC_LOG ON CACHE BOOL "Compile AsyncLog into the extension target" FORCE)

set(TEMPLATE_CXX_STANDARD "17" CACHE STRING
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
    add_compile_options(-fsanitize=${TEMPLATE_SANITIZE} -fno-omit-frame-pointer)
    add_link_options(-fsanitize=${TEMPLATE_SANITIZE})
endif()

function(template_warnings target)
    if(TEMPLATE_WERROR)
        target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Werror)
    endif()
endfunction()

# ---------------------------------------------------------------- host code
add_library(template_base STATIC
    src/dispatch.cpp
    src/base/distance_scalar.cpp
    src/isa/avx2/distance_avx2.cpp)
target_include_directories(template_base PUBLIC include)
template_warnings(template_base)

# Reusable asynchronous file logger. It is a separate target so an extension
# that does not log does not pull in std::thread/spdlog/ABI requirements.
add_library(bucket_sync_async STATIC src/base/async.cpp)
target_include_directories(bucket_sync_async PUBLIC include)
target_include_directories(bucket_sync_async SYSTEM PUBLIC
    third_party/readerwriterqueue
    third_party/concurrentqueue)
target_compile_features(bucket_sync_async PRIVATE cxx_std_20)
find_package(Threads REQUIRED)
target_link_libraries(bucket_sync_async PUBLIC Threads::Threads)
template_warnings(bucket_sync_async)

add_library(bucket_sync_core STATIC
    src/base/config.cpp
    src/base/backend.cpp
    src/base/sha256.cpp
    src/base/vpk.cpp
    src/base/state_store.cpp
    src/base/url_codec.cpp
    src/base/downloader.cpp
    third_party/ada/ada.cpp
    third_party/sha-ni/sha256_x86.cpp)
target_include_directories(bucket_sync_core SYSTEM PRIVATE
    third_party/sha-ni
    third_party/ada)
set_source_files_properties(third_party/ada/ada.cpp
    PROPERTIES COMPILE_OPTIONS "-Wno-error")
target_compile_definitions(bucket_sync_core PUBLIC _FILE_OFFSET_BITS=64)
target_include_directories(bucket_sync_core PUBLIC include)
target_include_directories(bucket_sync_core SYSTEM PRIVATE
    third_party/tomlplusplus/include
    third_party/nlohmann_json/include
    third_party/opendal/include)
target_include_directories(bucket_sync_core SYSTEM PUBLIC
    third_party/tl_expected/include)
target_link_libraries(bucket_sync_core PUBLIC dl bucket_sync_async)
target_compile_features(bucket_sync_core PRIVATE cxx_std_20)
target_compile_definitions(bucket_sync_core PRIVATE TOML_EXCEPTIONS=0)
template_warnings(bucket_sync_core)

add_library(template_async_log STATIC src/base/async_log.cpp)
target_include_directories(template_async_log
    PUBLIC include
    SYSTEM PRIVATE third_party/spdlog/include)
target_link_libraries(template_async_log PUBLIC pthread)
target_compile_options(template_async_log PRIVATE -pthread)
template_warnings(template_async_log)
if(TEMPLATE_DISABLE_AVX2)
    target_compile_definitions(template_base PRIVATE TEMPLATE_DISABLE_AVX2=1)
endif()

if(TEMPLATE_BUILD_TESTS)
    enable_testing()
    add_executable(template_tests tests/test_distance.cpp)
    target_link_libraries(template_tests PRIVATE template_base)
    template_warnings(template_tests)
    add_test(NAME distance COMMAND template_tests)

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
    target_link_libraries(bucket_sync_vpk_tests PRIVATE bucket_sync_core)
    template_warnings(bucket_sync_vpk_tests)
    add_test(NAME bucket_sync_vpk COMMAND bucket_sync_vpk_tests)

    add_executable(bucket_sync_state_tests tests/test_state_store.cpp)
    target_link_libraries(bucket_sync_state_tests PRIVATE bucket_sync_core)
    template_warnings(bucket_sync_state_tests)
    add_test(NAME bucket_sync_state COMMAND bucket_sync_state_tests)

    add_executable(bucket_sync_result_tests tests/test_result.cpp)
    target_link_libraries(bucket_sync_result_tests PRIVATE bucket_sync_core)
    target_include_directories(bucket_sync_result_tests SYSTEM PRIVATE
        third_party/tl_expected/include)
    template_warnings(bucket_sync_result_tests)
    add_test(NAME bucket_sync_result COMMAND bucket_sync_result_tests)

    add_executable(bucket_sync_progress_bar_tests tests/test_progress_bar.cpp)
    target_link_libraries(bucket_sync_progress_bar_tests PRIVATE bucket_sync_async)
    template_warnings(bucket_sync_progress_bar_tests)
    add_test(NAME bucket_sync_progress_bar COMMAND bucket_sync_progress_bar_tests)

    add_executable(bucket_sync_downloader_tests tests/test_downloader.cpp)
    target_link_libraries(bucket_sync_downloader_tests PRIVATE bucket_sync_core)
    template_warnings(bucket_sync_downloader_tests)
    add_test(NAME bucket_sync_downloader COMMAND bucket_sync_downloader_tests)

    add_executable(bucket_sync_backend_tests tests/test_backend.cpp)
    target_link_libraries(bucket_sync_backend_tests PRIVATE bucket_sync_core)
    template_warnings(bucket_sync_backend_tests)
    add_test(NAME bucket_sync_backend COMMAND bucket_sync_backend_tests)

    add_executable(bucket_sync_progress_tests tests/test_progress.cpp)
    target_link_libraries(bucket_sync_progress_tests PRIVATE bucket_sync_async)
    template_warnings(bucket_sync_progress_tests)
    add_test(NAME bucket_sync_progress COMMAND bucket_sync_progress_tests)

    add_executable(bucket_sync_async_tests tests/test_async.cpp)
    target_link_libraries(bucket_sync_async_tests PRIVATE bucket_sync_async)
    template_warnings(bucket_sync_async_tests)
    add_test(NAME bucket_sync_async COMMAND bucket_sync_async_tests)

    add_executable(bucket_sync_config_tests tests/test_config.cpp)
    target_link_libraries(bucket_sync_config_tests PRIVATE bucket_sync_core)
    template_warnings(bucket_sync_config_tests)
    add_test(NAME bucket_sync_config COMMAND bucket_sync_config_tests)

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

if(TEMPLATE_BUILD_BENCH)
    add_executable(template_bench bench/bench_distance.cpp)
    target_include_directories(template_bench PRIVATE third_party/nanobench)
    target_link_libraries(template_bench PRIVATE template_base)
endif()

# --------------------------------------------------------- formal verification
find_package(Python3 COMPONENTS Interpreter QUIET)
if(Python3_FOUND)
    add_custom_target(verify
        COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/verify/verify_dispatch.py
        COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/verify/verify_completeness.py
        COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/verify/verify_distance.py
        COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/verify/verify_sort.py
        WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
        COMMENT "Running Z3 formal checks (requires z3-solver)")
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
            src/extension.cpp
            "${SM_SDK_DIR}/public/smsdk_ext.cpp")
        # SDK glue is third-party code: keep the project's -Werror for our
        # sources but not for smsdk_ext.cpp.
        set_source_files_properties("${SM_SDK_DIR}/public/smsdk_ext.cpp"
            PROPERTIES COMPILE_OPTIONS "-Wno-error")
        target_link_libraries(template_ext PRIVATE bucket_sync_async bucket_sync_core)
        if(TEMPLATE_EXT_ASYNC_LOG)
            target_sources(template_ext PRIVATE src/base/async_log.cpp)
        endif()
        target_include_directories(template_ext PRIVATE include src)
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
            -pthread -Wl,--strip-debug)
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


