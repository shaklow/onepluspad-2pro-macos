/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Non-blocking NT36536 startup state machine for the UEFI boot menu.
 * Runs the same register and SRAM download sequence as nt36536_read_trim() and
 * nt36536_load() in drivers/board/erhai/touch/Nt36536Protocol.h (referencing
 * drivers/input/touchscreen/nt36536/nt36536.c in linux-sm8750), split into
 * short slices so physical buttons and keyboards respond immediately while
 * NT36536_SETTLE_MS and the ~219 KiB SPI SRAM download progress in the menu
 * loop.
 *
 * Header-only C/C++, included after Nt36536Protocol.h so both UEFI firmware
 * and host unit tests compile the exact same state machine.
 */
#ifndef ERHAI_TOUCH_ASYNC_H
#define ERHAI_TOUCH_ASYNC_H

enum erhai_touch_async_phase {
    ERHAI_TOUCH_ASYNC_IDLE = 0,
    ERHAI_TOUCH_ASYNC_SETTLE,
    ERHAI_TOUCH_ASYNC_TRIM_WAIT,
    ERHAI_TOUCH_ASYNC_LOAD_RESET_WAIT,
    ERHAI_TOUCH_ASYNC_LOAD_WRITE,
    ERHAI_TOUCH_ASYNC_WAIT_AUTO_COPY,
    ERHAI_TOUCH_ASYNC_WAIT_BOOT_STATE,
    ERHAI_TOUCH_ASYNC_READY,
    ERHAI_TOUCH_ASYNC_FAILED
};

enum erhai_touch_async_rc {
    ERHAI_TOUCH_ASYNC_BUSY = 0,
    ERHAI_TOUCH_ASYNC_OK   = 1,
    ERHAI_TOUCH_ASYNC_ERR  = -1
};

struct erhai_touch_async {
    unsigned             phase;
    uint64_t             wait_start_ms;
    uint64_t             next_poll_ms;
    unsigned             part_idx;
    uint32_t             part_offset;
    unsigned             poll_count;
    struct nt36536_reply reply;
    const char          *failed;
};

static inline void erhai_touch_async_reset(struct erhai_touch_async *s)
{
    s->phase         = ERHAI_TOUCH_ASYNC_IDLE;
    s->wait_start_ms = 0;
    s->next_poll_ms  = 0;
    s->part_idx      = 0;
    s->part_offset   = 0;
    s->poll_count    = 0;
    s->reply.length  = 0;
    s->failed        = 0;
}

static inline enum erhai_touch_async_rc erhai_touch_async_fail(struct erhai_touch_async *s, const char *reason)
{
    s->failed = reason;
    s->phase  = ERHAI_TOUCH_ASYNC_FAILED;
    return ERHAI_TOUCH_ASYNC_ERR;
}

/*
 * Advance NT36536 initialization by one non-blocking slice.
 *
 * - budget_ms: wall-clock budget for SPI SRAM block writes per call (always
 *   writes at least 1 block of up to 1024 bytes when in LOAD_WRITE).
 * - max_blocks: upper bound on 1 KiB blocks per call (0 = unlimited within
 *   budget_ms).
 *
 * Returns ERHAI_TOUCH_ASYNC_BUSY while more work remains, ERHAI_TOUCH_ASYNC_OK
 * once NT36536_FIRMWARE_INFO is verified in s->reply, or ERHAI_TOUCH_ASYNC_ERR
 * with s->failed naming the failed step.
 */
static inline enum erhai_touch_async_rc erhai_touch_async_step(
    struct erhai_touch_async *s,
    struct touch_spi         *spi,
    const uint8_t            *image,
    uint64_t                (*now_ms_fn)(void),
    unsigned                  budget_ms,
    unsigned                  max_blocks)
{
    /* XN242 cascade SRAM layout from Nt36536Protocol.h nt36536_load(). */
    static const struct {
        uint32_t address, offset, size, crc;
    } parts[4] = {
        {0, 0x250, 0x1fe44, 0xa6b863ae},
        {0x100000, 0x22000, 0x159f8, 0xdf14ad7e},
        {0x1159f8, 0, 0x100, 0},
        {0x115af8, 0x100, 0x100, 0},
    };
    const uint64_t now = now_ms_fn();

    switch (s->phase) {
        case ERHAI_TOUCH_ASYNC_IDLE:
            s->wait_start_ms = now;
            s->phase         = ERHAI_TOUCH_ASYNC_SETTLE;
            return ERHAI_TOUCH_ASYNC_BUSY;

        case ERHAI_TOUCH_ASYNC_SETTLE:
            /* Nt36536Protocol.h NT36536_SETTLE_MS (nt36536.c msleep(500)). */
            if (now - s->wait_start_ms < NT36536_SETTLE_MS) {
                return ERHAI_TOUCH_ASYNC_BUSY;
            }
            /* nt36536.c nvt_bootloader_reset: write 0x69 then wait 5 ms. */
            nt36536_write_word(spi, NT36536_BOOTLOADER, 0x69, 1);
            s->wait_start_ms = now_ms_fn();
            s->phase         = ERHAI_TOUCH_ASYNC_TRIM_WAIT;
            return ERHAI_TOUCH_ASYNC_BUSY;

        case ERHAI_TOUCH_ASYNC_TRIM_WAIT: {
            /* nt36536.c nvt_bootloader_reset: msleep(5). */
            if (now - s->wait_start_ms < 5u) {
                return ERHAI_TOUCH_ASYNC_BUSY;
            }
            static const uint8_t    zeros[6] = {0, 0, 0, 0, 0, 0};
            struct nt36536_trim     trim;
            struct touch_spi_levels levels = {0, 0, 0};

            /* Same trim read sequence as nt36536_read_trim() in Nt36536Protocol.h. */
            nt36536_write(spi, 0x1fb104, zeros, sizeof(zeros));
            /* Linux leaves the trim page selected between the dummy write and read. */
            touch_spi_sample(spi, &levels, 1u << TOUCH_SPI_CS);
            touch_spi_begin(spi);
            trim.address_rx = touch_spi_exchange_byte(spi, 0x04, &levels);
            trim.dummy_rx   = touch_spi_exchange_byte(spi, 0, 0);
            for (unsigned n = 0; n < sizeof(trim.id); ++n) {
                trim.id[n] = touch_spi_exchange_byte(spi, 0, 0);
            }
            touch_spi_end(spi);
            /* Byte two is unmasked in the silicon trim table. */
            if (!(trim.id[0] == 0x15 && trim.id[1] == 0x0e && trim.id[3] == 0x23 &&
                  trim.id[4] == 0x65 && trim.id[5] == 0x03)) {
                return erhai_touch_async_fail(s, "trim");
            }

            s->reply.length = 1;
            nt36536_read(spi, 0x1fb12c, s->reply.bytes, 1);
            if (s->reply.bytes[0] & 1u) {
                return erhai_touch_async_fail(s, "cascade");
            }

            /* nt36536.c nvt_bootloader_reset before CRC register setup. */
            nt36536_write_word(spi, NT36536_BOOTLOADER, 0x69, 1);
            s->wait_start_ms = now_ms_fn();
            s->phase         = ERHAI_TOUCH_ASYNC_LOAD_RESET_WAIT;
            return ERHAI_TOUCH_ASYNC_BUSY;
        }

        case ERHAI_TOUCH_ASYNC_LOAD_RESET_WAIT:
            /* nt36536.c nvt_bootloader_reset: msleep(5). */
            if (now - s->wait_start_ms < 5u) {
                return ERHAI_TOUCH_ASYNC_BUSY;
            }
            for (unsigned i = 0; i < 2; ++i) {
                const uint32_t reg = 0x1fcc30 + 16 * i;
                nt36536_write_word(spi, reg, parts[i].address, 3);
                nt36536_write_word(spi, reg + 4, parts[i].size - 1, 3);
                nt36536_write_word(spi, reg + 8, parts[i].crc, 4);
            }
            nt36536_write_word(spi, NT36536_AUTO_COPY, 0x56, 1);
            s->part_idx    = 0;
            s->part_offset = 0;
            s->phase       = ERHAI_TOUCH_ASYNC_LOAD_WRITE;
            return ERHAI_TOUCH_ASYNC_BUSY;

        case ERHAI_TOUCH_ASYNC_LOAD_WRITE: {
            const uint64_t slice_start = now;
            unsigned       blocks      = 0;

            while (s->part_idx < 4u) {
                /* 1024-byte SPI transfer chunk from Nt36536Protocol.h nt36536_load(). */
                const uint32_t left  = parts[s->part_idx].size - s->part_offset;
                const uint32_t chunk = left < 1024u ? left : 1024u;
                nt36536_write(spi, parts[s->part_idx].address + s->part_offset,
                              image + parts[s->part_idx].offset + s->part_offset, chunk);
                s->part_offset += chunk;
                if (s->part_offset >= parts[s->part_idx].size) {
                    s->part_idx++;
                    s->part_offset = 0;
                }
                blocks++;
                if (s->part_idx < 4u &&
                    ((max_blocks != 0 && blocks >= max_blocks) ||
                     (budget_ms != 0 && (now_ms_fn() - slice_start) >= budget_ms))) {
                    return ERHAI_TOUCH_ASYNC_BUSY;
                }
            }

            s->reply.length   = 1;
            s->reply.bytes[0] = 0xff;
            s->poll_count     = 0;
            s->wait_start_ms  = now_ms_fn();
            s->next_poll_ms   = s->wait_start_ms;
            s->phase          = ERHAI_TOUCH_ASYNC_WAIT_AUTO_COPY;
            return ERHAI_TOUCH_ASYNC_BUSY;
        }

        case ERHAI_TOUCH_ASYNC_WAIT_AUTO_COPY:
            if (now < s->next_poll_ms) {
                return ERHAI_TOUCH_ASYNC_BUSY;
            }
            nt36536_read(spi, NT36536_AUTO_COPY, s->reply.bytes, 1);
            if (s->reply.bytes[0] == 0) {
                /* nt36536.c nvt_fw_crc_enable, then nvt_boot_ready; nvt_check_fw_reset_state waits 10 ms before polling. */
                nt36536_write_word(spi, NT36536_RESET_STATE, 0, 1);
                nt36536_write_word(spi, NT36536_HOST_COMMAND, 0xae, 1);
                nt36536_write_word(spi, 0x1fb50d, 1, 1);
                s->poll_count    = 0;
                s->wait_start_ms = now_ms_fn();
                s->next_poll_ms  = s->wait_start_ms + 10u;
                s->phase         = ERHAI_TOUCH_ASYNC_WAIT_BOOT_STATE;
                return ERHAI_TOUCH_ASYNC_BUSY;
            }
            /* nt36536.c nvt_check_tx_auto_copy: 200 polls, 1 ms after each (200 ms total). */
            s->poll_count++;
            if (s->poll_count >= 200u || (s->poll_count >= 2u && (now - s->wait_start_ms) >= 200u)) {
                return erhai_touch_async_fail(s, "SRAM copy");
            }
            s->next_poll_ms = now + 1u;
            return ERHAI_TOUCH_ASYNC_BUSY;

        case ERHAI_TOUCH_ASYNC_WAIT_BOOT_STATE:
            if (now < s->next_poll_ms) {
                return ERHAI_TOUCH_ASYNC_BUSY;
            }
            nt36536_read(spi, NT36536_RESET_STATE, s->reply.bytes, 1);
            if (nt36536_reset_complete(s->reply.bytes[0])) {
                s->reply.length = NT36536_INFO_BYTES;
                nt36536_read(spi, NT36536_FIRMWARE_INFO, s->reply.bytes, NT36536_INFO_BYTES);
                if ((unsigned)s->reply.bytes[0] + s->reply.bytes[1] != 255u) {
                    return erhai_touch_async_fail(s, "firmware info");
                }
                s->phase = ERHAI_TOUCH_ASYNC_READY;
                return ERHAI_TOUCH_ASYNC_OK;
            }
            /* nt36536.c nvt_check_fw_reset_state: 11 polls, 10 ms before each. */
            s->poll_count++;
            if (s->poll_count >= 11u) {
                return erhai_touch_async_fail(s, "boot state");
            }
            s->next_poll_ms = now + 10u;
            return ERHAI_TOUCH_ASYNC_BUSY;

        case ERHAI_TOUCH_ASYNC_READY:
            return ERHAI_TOUCH_ASYNC_OK;

        default:
            return ERHAI_TOUCH_ASYNC_ERR;
    }
}

#endif
