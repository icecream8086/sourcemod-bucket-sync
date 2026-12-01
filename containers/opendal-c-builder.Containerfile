FROM docker.io/library/rust:1.91-bookworm

# OpenDAL C binding requires cmake and a 32-bit C/C++ toolchain; Rust 1.91 is
# the minimum required by opendal 0.59.x dependencies.
RUN apt-get update && apt-get install -y --no-install-recommends \
    cmake clang libclang-dev gcc-multilib g++-multilib

ENV PATH=/usr/local/cargo/bin:$PATH
