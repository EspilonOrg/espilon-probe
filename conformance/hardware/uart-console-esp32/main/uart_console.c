/*
 * uart_console.c - real-hardware counterpart of the virtual UART Console model.
 *
 * This firmware is a BYTE-FOR-BYTE port of conformance/console.py to C on a classic
 * ESP32. By default it drives UART2 on GPIO17(TX)/16(RX) as a raw stream - the faithful
 * "clip your own USB-TTL to the pins" gesture - and reproduces the reference model's exact
 * observable bytes (define CONSOLE_ON_UART0 to run the console on UART0/USB instead). The same
 * source builds for the ESP32-C6, where the default line is the chip's built-in USB-Serial-JTAG
 * (CDC-ACM) port; only the line changes, never the console bytes:
 *
 *   - boot: BANNER + PROMPT emitted once
 *   - per NON-terminator byte: echo it verbatim and buffer it
 *   - Enter is CR (0x0d) - a real U-Boot/boot> console, and what a terminal (screen/picocom)
 *     and probe's default `--eol cr` actually send. On CR: dispatch the accumulated line and
 *     reset the buffer. LF (0x0a) also dispatches (bare-LF tolerance). The second half of a
 *     CRLF/LFCR pair is swallowed, so a two-byte Enter dispatches exactly once.
 *   - a dispatching terminator emits "\r\n" (fresh line) in place of echoing the raw terminator
 *     byte, then the response + PROMPT. CR/LF never enter the line buffer.
 *
 * The console runs on the raw UART (or USB-Serial-JTAG) driver, NOT on stdio/VFS, so there is
 * NO CRLF translation, NO cooked echo, and NO log interleaving:
 * the line carries only the console protocol bytes. On the default UART2 path the mask-ROM
 * boot log (which is on UART0) does not even reach the console line; it only applies to the
 * CONSOLE_ON_UART0 variant. See README.md for the model spec and the wiring.
 */

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "driver/uart.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"
#if CONFIG_IDF_TARGET_ESP32C6
#include "driver/usb_serial_jtag.h"
#include "usj_tx.h"
#endif

/* Console line, chosen per target at build time (README.md "Build / flash").
 *   esp32,   default       -> UART2 on GPIO17(TX)/16(RX): the faithful "clip your own USB-TTL
 *                             adapter onto the pins" gesture (real hardware gesture).
 *   esp32c6, default       -> the chip's built-in USB-Serial-JTAG (CDC-ACM, /dev/ttyACM*): one
 *                             cable on the native USB connector, no bridge chip.
 *   any target, CONSOLE_ON_UART0 -> UART0 on its default pins, i.e. the board's USB-UART bridge
 *                             (one-cable variant; on a two-port ESP32-C6 board, the "UART" port).
 * Only the line differs; the console bytes are the same on every variant. */
#if defined(CONSOLE_ON_UART0)
#define CONSOLE_UART    UART_NUM_0
#elif CONFIG_IDF_TARGET_ESP32
#define CONSOLE_UART    UART_NUM_2
#define CONSOLE_TX_GPIO 17   /* ESP32 TX -> connect to USB-TTL RX */
#define CONSOLE_RX_GPIO 16   /* ESP32 RX -> connect to USB-TTL TX */
#elif CONFIG_IDF_TARGET_ESP32C6
#define CONSOLE_USB_SERIAL_JTAG 1
#else
#error "uart-console-esp32: no console line defined for this target (esp32, esp32c6)"
#endif

/* Receive ring of the console driver. 8 KiB holds a whole 4 KiB burst (the S08 case) even while
 * the task is busy echoing: the USB-Serial-JTAG driver's ISR drains the hardware FIFO
 * unconditionally and DROPS a whole 64-byte packet when its ring is full (no USB back-pressure),
 * which lost 15 to 17 packets of a 4096-byte burst with the old 1 KiB ring. The UART variants
 * share the margin: a long response blocks the task while the line keeps receiving. */
#define UART_RX_BUF  8192
/* USB-Serial-JTAG transmit ring: room for a long response, so the echo rarely blocks the reader. */
#define USJ_TX_BUF   4096
/* Give up on a write after this long without ANY byte accepted (the host stopped reading). */
#define USJ_TX_STALL_MS 1000
#define READ_CHUNK   256
#define LINE_MAX     2048

/* Mirror console.py exactly (byte-for-byte). */
static const char BANNER[] = "=== espilon uart console (pilot) ===\r\n";
static const char PROMPT[] = "boot> ";
static const char EOL[]    = "\r\n";

/* Partial-line buffer across reads, the C analogue of Console._line (a real UART FIFO). */
static uint8_t s_line[LINE_MAX];
static size_t  s_line_len = 0;

/* The terminator just dispatched ('\r'/'\n', or 0), the C analogue of Console._prev_term:
   used to swallow the second half of a CRLF/LFCR pair so a two-byte Enter dispatches once. */
static uint8_t s_prev_term = 0;

#ifdef CONSOLE_USB_SERIAL_JTAG
/* USB-Serial-JTAG: the IDF v5.3.2 driver's write is all-or-nothing and can never accept more than
 * its ring holds, so send through usj_tx_all(): chunks of at most USJ_TX_CHUNK bytes, a yield when a
 * chunk is refused, and a bound when the host stops reading (usj_tx.h). While the host reads, every
 * byte is queued in order, so the line stays lossless. */
_Static_assert(USJ_TX_CHUNK <= USJ_TX_BUF, "a chunk must fit the driver's TX ring");

static int usj_write(const void *p, size_t n)
{
    return usb_serial_jtag_write_bytes(p, n, pdMS_TO_TICKS(10));
}

static void usj_yield(void)
{
    vTaskDelay(1);
}

static uint32_t usj_now_ms(void)
{
    return (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);
}

static inline void tx(const void *data, size_t len)
{
    if (len) {
        (void)usj_tx_all((const uint8_t *)data, len, usj_write, usj_yield, usj_now_ms,
                         USJ_TX_STALL_MS);
    }
}

static inline int rx(uint8_t *buf, size_t len)
{
    return usb_serial_jtag_read_bytes(buf, len, pdMS_TO_TICKS(20));
}
#else
static inline void tx(const void *data, size_t len)
{
    if (len) {
        uart_write_bytes(CONSOLE_UART, (const char *)data, len);
    }
}

static inline int rx(uint8_t *buf, size_t len)
{
    return uart_read_bytes(CONSOLE_UART, buf, len, pdMS_TO_TICKS(20));
}
#endif

static inline void tx_str(const char *s)
{
    tx(s, strlen(s));
}

/* Python bytes.strip() whitespace set: space, \t, \n, \r, \v, \f. */
static inline int is_py_ws(uint8_t c)
{
    return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\v' || c == '\f';
}

static inline int eq(const uint8_t *p, size_t n, const char *lit)
{
    return n == strlen(lit) && memcmp(p, lit, n) == 0;
}

/*
 * Port of Console._dispatch(line): line is the accumulated bytes. CR/LF are consumed as
 * terminators by feed() and never buffered, so the line carries no stray CR/LF.
 *
 *   cmd, _, arg = line.partition(b" ")   # split on FIRST space only
 *   cmd = cmd.strip()                    # arg is NOT stripped
 */
static void dispatch(const uint8_t *line, size_t n)
{
    /* partition on the first space */
    const uint8_t *cmd = line;
    size_t cmd_len = n;
    const uint8_t *arg = line + n;
    size_t arg_len = 0;
    for (size_t i = 0; i < n; i++) {
        if (line[i] == ' ') {
            cmd_len = i;
            arg = line + i + 1;
            arg_len = n - i - 1;
            break;
        }
    }

    /* cmd.strip() - leading and trailing Python-whitespace */
    while (cmd_len > 0 && is_py_ws(cmd[0])) { cmd++; cmd_len--; }
    while (cmd_len > 0 && is_py_ws(cmd[cmd_len - 1])) { cmd_len--; }

    if (cmd_len == 0) {
        tx_str(PROMPT);
        return;
    }
    if (eq(cmd, cmd_len, "help")) {
        tx_str("commands: help printenv echo <text>\r\n");
    } else if (eq(cmd, cmd_len, "printenv")) {
        tx_str("bootcmd=run distro_bootcmd\r\nbaudrate=115200\r\nver=pilot-1\r\n");
    } else if (eq(cmd, cmd_len, "echo")) {
        tx(arg, arg_len);
        tx_str(EOL);
    } else {
        tx_str("unknown command: ");
        tx(cmd, cmd_len);
        tx_str(EOL);
    }
    tx_str(PROMPT);
}

/*
 * Port of Console.feed(data): CR (0x0d) is the line terminator (Enter on a real terminal and
 * probe's default `--eol cr`); LF (0x0a) also dispatches. On a dispatching terminator, emit
 * "\r\n" (echo is on) in place of the raw terminator byte, then dispatch the accumulated line
 * and reset the buffer - exactly as `out += EOL; ... out += self._dispatch(...)`. The second
 * half of a CRLF/LFCR pair is swallowed via s_prev_term so Enter dispatches once. Non-terminator
 * bytes are echoed verbatim and buffered; CR/LF never enter the buffer.
 */
static void feed(const uint8_t *data, size_t len)
{
    for (size_t i = 0; i < len; i++) {
        uint8_t b = data[i];
        if (b == '\r' || b == '\n') {
            if (s_prev_term != 0 && b != s_prev_term) {
                s_prev_term = 0;            /* pair consumed; the next terminator dispatches */
                continue;
            }
            tx_str(EOL);                    /* echo is on: Enter -> fresh line, not the raw byte */
            dispatch(s_line, s_line_len);
            s_line_len = 0;
            s_prev_term = b;
        } else {
            tx(&b, 1);                      /* echo (self.echo is True) */
            if (s_line_len < LINE_MAX) {
                s_line[s_line_len++] = b;
            }
            s_prev_term = 0;
            /* If the line exceeds LINE_MAX the model's buffer is unbounded; the conformance
             * tape lines are short, so overflow bytes are dropped from the buffer only (echo
             * still happens). See README deviation note. */
        }
    }
}

#ifdef CONSOLE_USB_SERIAL_JTAG
static void console_open(void)
{
    /* Own the USB-Serial-JTAG CDC-ACM port directly through its driver, NOT through stdio/VFS:
       no CRLF translation, no cooked echo. The IDF console is detached from it in
       sdkconfig.defaults.esp32c6 (primary none, secondary none). */
    usb_serial_jtag_driver_config_t cfg = USB_SERIAL_JTAG_DRIVER_CONFIG_DEFAULT();
    cfg.rx_buffer_size = UART_RX_BUF;
    cfg.tx_buffer_size = USJ_TX_BUF;
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&cfg));
}
#else
static void console_open(void)
{
    const uart_config_t cfg = {
        .baud_rate  = 115200,
        .data_bits  = UART_DATA_8_BITS,
        .parity     = UART_PARITY_DISABLE,
        .stop_bits  = UART_STOP_BITS_1,
        .flow_ctrl  = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };

    /* Own the console UART directly (UART2 on GPIO17/16 by default on esp32, UART0 when
       CONSOLE_ON_UART0): blocking TX (tx buffer 0), RX FIFO buffered. */
    ESP_ERROR_CHECK(uart_driver_install(CONSOLE_UART, UART_RX_BUF, 0, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(CONSOLE_UART, &cfg));
#ifndef CONSOLE_ON_UART0
    /* Route UART2 to the GPIO pins; clip your USB-TTL adapter here (TX17/RX16/GND). */
    ESP_ERROR_CHECK(uart_set_pin(CONSOLE_UART, CONSOLE_TX_GPIO, CONSOLE_RX_GPIO,
                                 UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));
#else
    /* UART0 uses the default USB-serial pins (TXD0/RXD0); no uart_set_pin needed. */
#endif
}
#endif

void app_main(void)
{
    console_open();

    /* Boot banner: BANNER + PROMPT, exactly Console.banner(). */
    tx_str(BANNER);
    tx_str(PROMPT);

    uint8_t buf[READ_CHUNK];
    for (;;) {
        int n = rx(buf, sizeof(buf));
        if (n > 0) {
            feed(buf, (size_t)n);
        }
    }
}
