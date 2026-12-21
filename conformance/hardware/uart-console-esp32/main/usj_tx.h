/*
 * usj_tx.h - chunked, bounded send for the USB-Serial-JTAG console line (ESP32-C6).
 *
 * Why this exists (measured in the P6 session on an ESP32-C6-DevKitC-1, firmware 14c3a5a): in
 * ESP-IDF v5.3.2, usb_serial_jtag_write_bytes() is ONE xRingbufferSend() of the whole buffer. It is
 * all-or-nothing, and a buffer larger than the driver's TX ring can never fit, so it returns 0
 * forever. The old tx() looped on that 0 without yielding: any response longer than the ring
 * (256 bytes by default) froze the console for good.
 *
 * usj_tx_all() sends in chunks of at most USJ_TX_CHUNK bytes (each one fits the ring), yields when a
 * chunk is refused, and gives up after `stall_ms` without ANY progress (the host stopped reading).
 * It returns the number of bytes queued, so a stall is visible to the caller instead of a hang.
 *
 * Kept free of ESP-IDF types on purpose: the driver call, the yield and the clock are passed in, so
 * tests/test_usj_tx.py compiles this exact header on the host against a model of the ring.
 */

#ifndef USJ_TX_H
#define USJ_TX_H

#include <stddef.h>
#include <stdint.h>

/* At most this many bytes per driver call. Must not exceed the driver's TX ring size. */
#define USJ_TX_CHUNK 256

/* write(p, n): bytes queued (0 or n for the IDF driver; any short count is handled). */
typedef int (*usj_write_fn)(const void *p, size_t n);
typedef void (*usj_yield_fn)(void);
typedef uint32_t (*usj_now_ms_fn)(void);

static inline size_t usj_tx_all(const uint8_t *p, size_t len, usj_write_fn write,
                                usj_yield_fn yield, usj_now_ms_fn now_ms, uint32_t stall_ms)
{
    size_t sent = 0;
    uint32_t last_progress = now_ms();
    while (sent < len) {
        size_t n = len - sent;
        if (n > USJ_TX_CHUNK) {
            n = USJ_TX_CHUNK;
        }
        int w = write(p + sent, n);
        if (w > 0) {
            sent += (size_t)w > n ? n : (size_t)w;
            last_progress = now_ms();
            continue;
        }
        if ((uint32_t)(now_ms() - last_progress) >= stall_ms) {
            break;                      /* the host stopped reading: bounded, never a hang */
        }
        yield();
    }
    return sent;
}

#endif /* USJ_TX_H */
