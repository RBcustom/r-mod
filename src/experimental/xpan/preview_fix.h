#ifndef R5_XPAN_PREVIEW_FIX_H
#define R5_XPAN_PREVIEW_FIX_H
#include <stdint.h>
#include "geometry.h"
/* Issue #34: the preview (MPF) and the 160x120 thumbnail inside an XPan JPEG.
 *
 * Canon makes both from one 1920x1080 picture, MpfYuv, in three steps, and has two complete sets of them
 * (path table E20BF084, types 0..9; ROM 2.2.1):
 *                                        first set (6, 7, 8)   second set (1, 2, 3)
 *   resize the photo into MpfYuv              E0CD95EA              E01672AC
 *   MpfYuv into the thumbnail                 E0CD870A              E0CD89E8
 *   MpfYuv into the preview JPEG              E0CD8C50              E0CD8D50
 * On the owner's R5 the JPEG of a RAW+JPEG photo takes the first set. JPEG-only photos did not (16 December 2026).
 *
 * The resize reads the stock 16:9 height, from the photo itself or from a quarter-size copy. The XPan crop fills only
 * 3024 of those 4608 rows, so MpfYuv holds the photo in its first 3024 * 15 / 64 = 708 rows and old memory below.
 * So the two readers are told how many rows are real:
 *  - the preview encoder gets a copy of its 16:9 record with the real height (1920x704), the photo's own shape;
 *  - the thumbnail resize reads 696 rows instead of 1080 and writes 58 rows from row 31 instead of 90 from row 15.
 *    Canon clears only its own bars (rows 0..14 and 105..119), so the mod clears rows 15..30 and 89..104.
 *
 * A resize job for 16:9 Large with the photo's own aspect code 7 is always an XPan photo in this build: jpeg_crop.c
 * crops exactly those. (Canon's job aspect 3 also stands for code 15, which isn't cropped.) Both resize steps are
 * called only from E0172E02, with its request in r4; the code is request+16. The readers' jobs don't carry the size, so the resize step notes the MpfYuv address it fills, or clears
 * the note, and the readers look their input up. The resize of a buffer always starts before its readers.
 *
 * Thumbnail memory: E0E2DEF8 places every thumbnail on channel 2, offsets 07C95000 and 078A0000. E000BC34 maps window
 * 6 (0x60000000, uncached) to channel 2 offset 0 at power-on; the register is read back first, as E091BF50 does. */
#define PREVIEW_WIDTH 1920u
#define PREVIEW_HEIGHT 1080u
#define PREVIEW_ASPECT_16_9 3u
#define PREVIEW_RAW_ASPECT 7u
#define PREVIEW_DISPATCH UINT32_C(0xe0172f4d) /* return address of that call */
#define PREVIEW_SLOTS 8u
#define PREVIEW_THUMB_WORDS 30u
#define PREVIEW_THUMB_ROW_BYTES 320u
#define PREVIEW_THUMB_BYTES (120u * PREVIEW_THUMB_ROW_BYTES)
#define PREVIEW_WINDOW UINT32_C(0x60000000)
#define PREVIEW_WINDOW_BYTES UINT32_C(0x10000000)
#define PREVIEW_WINDOW_REGISTER UINT32_C(0xd2144098) /* 0xD2144080 + 4 * 6 */
#define PREVIEW_CHANNEL 2u                           /* also the register's value: offset 0, channel 2 */
enum preview_thumb_word { /* the engine request E0CD870A and E0CD89E8 build */
    PREVIEW_THUMB_IN = 0, PREVIEW_THUMB_OUT = 4, PREVIEW_THUMB_OUT_ROW = 14, PREVIEW_THUMB_ROWS = 21,
};

/* Rows of a 1920x1080 preview that a photo of `height` rows fills; 0 for a stock one. */
uint32_t xpan_preview_rows(uint32_t height);
/* The picture at this bus address has `height` rows of the crop; 0: a stock picture. */
void xpan_preview_note(uint32_t low, uint32_t high, uint32_t height);
uint32_t xpan_preview_height(uint32_t low, uint32_t high);
/* 1 when the request was changed; clears the two bars through `clear` first. */
uint32_t xpan_preview_thumb_apply(uint32_t *request, uint32_t window, void (*clear)(uint32_t address, uint32_t bytes));

/* Called by preview_fix_hooks.S. The job: mode, tier, aspect, -, in (2 words), -, -, out (2 words). `kind` is the
 * second set's path kind (E01672E4 + 16): 1 and 3 ignore the job's tier and aspect and make a 3:2 preview. */
void xpan_preview_resize(const uint32_t *job, uint32_t kind, const uint32_t *request, uint32_t lr);
void xpan_preview_thumb(uint32_t *request);
const uint32_t *xpan_preview_record(const uint32_t *record, const uint32_t *job);
void xpan_preview_resize_entry(void);
void xpan_preview_resize2_entry(void);
void xpan_preview_thumb_entry(void);
void xpan_preview_thumb2_entry(void);
void xpan_preview_encode_entry(void);
void xpan_preview_encode2_entry(void);
#endif
