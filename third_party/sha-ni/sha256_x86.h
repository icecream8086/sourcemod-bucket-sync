#pragma once

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Processes length bytes (multiple of 64) of data into state[8].
 * Public domain implementation by Jeffrey Walton (noloader/SHA-Intrinsics),
 * based on Intel and Sean Gulley (miTLS). */
__attribute__((target("sha,sse4.1,ssse3")))
void sha256_process_x86(uint32_t state[8], const uint8_t data[], uint32_t length);

#ifdef __cplusplus
}
#endif
