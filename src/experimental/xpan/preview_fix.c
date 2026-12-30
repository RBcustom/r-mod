/* Issue #34: only the real rows of an XPan photo reach its preview and thumbnail (preview_fix.h). */
#include "preview_fix.h"
#if defined(R5_CROP_RATIO) && R5_CROP_RATIO
#include "crop_ratio.h"
#endif

#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif

#define XPAN_ROWS (XPAN_LARGE_HEIGHT * 15u / 64u)
#define ENCODE_ROWS (XPAN_ROWS & ~7u) /* the encoder takes strips of 8 rows */
#if !defined(R5_CROP_RATIO) || !R5_CROP_RATIO
/* Canon's 16:9 record (E1D48834, E1D488E4) with the real height: 240-pixel tiles, 8-row strips, width and height. */
static const uint32_t encode_record[10] DATA = {
    240u, 240u, 240u, 7u, 8u, 8u, 8u, ENCODE_ROWS / 8u - 1u, PREVIEW_WIDTH, ENCODE_ROWS,
};
#endif
static const uint32_t encode_stock[10] DATA = {
    240u, 240u, 240u, 7u, 8u, 8u, 8u, PREVIEW_HEIGHT / 8u - 1u, PREVIEW_WIDTH, PREVIEW_HEIGHT,
};
/* The thumbnail request for 16:9 (records E1D4843C and E1D4865C); the six words that hold addresses are left out. */
static const uint32_t thumb_stock[PREVIEW_THUMB_WORDS] DATA = {
    [8] = PREVIEW_WIDTH, [10] = 160u, [PREVIEW_THUMB_OUT_ROW] = 15u, [17] = PREVIEW_WIDTH,
    [PREVIEW_THUMB_ROWS] = PREVIEW_HEIGHT, [23] = 8u, [24] = 8u, [25] = 2u, [26] = 3u, [27] = 2u, [28] = 3u,
};
#define THUMB_ADDRESS_WORDS 0x77u /* 0..2 and 4..6 */
_Static_assert(XPAN_STOCK_LARGE_HEIGHT * 15u == PREVIEW_HEIGHT * 64u, "stock 16:9 fills the preview");
_Static_assert(ENCODE_ROWS >= 16u && ENCODE_ROWS < PREVIEW_HEIGHT, "the crop fills part of the preview");

static volatile struct {
    uint32_t low, high, height;
} notes[PREVIEW_SLOTS];
static volatile uint32_t next_slot;

CODE uint32_t xpan_preview_rows(uint32_t height)
{
    return height < XPAN_STOCK_LARGE_HEIGHT ? height * 15u / 64u : 0u;
}

CODE void xpan_preview_note(uint32_t low, uint32_t high, uint32_t height)
{
    uint32_t free = PREVIEW_SLOTS;
    for (uint32_t i = 0u; i < PREVIEW_SLOTS; ++i) {
        if (notes[i].height && notes[i].low == low && notes[i].high == high) {
            notes[i].height = height;
            return;
        }
        if (!notes[i].height && free == PREVIEW_SLOTS)
            free = i;
    }
    if (!height || (!low && !high))
        return;
    if (free == PREVIEW_SLOTS) { /* never with Canon's two buffers; don't get stuck if there are more */
        free = next_slot & (PREVIEW_SLOTS - 1u);
        next_slot = free + 1u;
    }
    notes[free].height = 0u;
    notes[free].low = low;
    notes[free].high = high;
    notes[free].height = height;
}

CODE uint32_t xpan_preview_height(uint32_t low, uint32_t high)
{
    for (uint32_t i = 0u; i < PREVIEW_SLOTS; ++i) {
        uint32_t height = notes[i].height;
        if (height && notes[i].low == low && notes[i].high == high)
            return height;
    }
    return 0u;
}

/* A resize is about to fill job+32. */
CODE void xpan_preview_resize(const uint32_t *job, uint32_t kind, const uint32_t *request, uint32_t lr)
{
    uint32_t xpan = !(kind & 1u) && !job[0] && !job[1] && job[2] == PREVIEW_ASPECT_16_9 &&
                    lr == PREVIEW_DISPATCH && request[4] == PREVIEW_RAW_ASPECT;
    xpan_preview_note(job[8], job[9], xpan ? XPAN_ACTIVE_HEIGHT : 0u);
}

CODE uint32_t xpan_preview_thumb_apply(uint32_t *request, uint32_t window, void (*clear)(uint32_t, uint32_t))
{
    uint32_t rows = xpan_preview_rows(xpan_preview_height(request[PREVIEW_THUMB_IN], request[PREVIEW_THUMB_IN + 1u]));
    /* 24 rows make 2 thumbnail rows (1/8, then 2/3). x * 43691 >> 17 is x / 3 here; no division helper is linked. */
    uint32_t pairs = (rows >> 3) * 43691u >> 17, out = request[PREVIEW_THUMB_OUT];
    if (!pairs)
        return 0u;
    for (uint32_t i = 0u; i < PREVIEW_THUMB_WORDS; ++i)
        if ((i > 6u || !(THUMB_ADDRESS_WORDS >> i & 1u)) && request[i] != thumb_stock[i])
            return 0u;
    if (window != PREVIEW_CHANNEL || request[PREVIEW_THUMB_OUT + 1u] != PREVIEW_CHANNEL || (out & 31u) || !out ||
        out > PREVIEW_WINDOW_BYTES - PREVIEW_THUMB_BYTES)
        return 0u;
    uint32_t bar = PREVIEW_HEIGHT / 24u - pairs; /* half of the rows that are gone */
    uint32_t top = PREVIEW_WINDOW + out + request[PREVIEW_THUMB_OUT_ROW] * PREVIEW_THUMB_ROW_BYTES;
    if (bar) {
        clear(top, bar * PREVIEW_THUMB_ROW_BYTES);
        clear(top + (bar + pairs * 2u) * PREVIEW_THUMB_ROW_BYTES, bar * PREVIEW_THUMB_ROW_BYTES);
    }
    request[PREVIEW_THUMB_ROWS] = pairs * 24u;
    request[PREVIEW_THUMB_OUT_ROW] += bar;
    return 1u;
}

#ifdef OBSERVER_FIRMWARE
CODE static void clear(uint32_t address, uint32_t bytes)
{
    volatile uint32_t *p = (volatile uint32_t *)(uintptr_t)address;
    for (uint32_t n = bytes / 4u; n; --n)
        *p++ = 0u;
}

CODE void xpan_preview_thumb(uint32_t *request)
{
    if (xpan_preview_thumb_apply(request, *(const volatile uint32_t *)(uintptr_t)PREVIEW_WINDOW_REGISTER, clear))
        __asm__ volatile("dsb" ::: "memory"); /* the bars are in memory before the engine starts */
}
#endif

CODE const uint32_t *xpan_preview_record(const uint32_t *record, const uint32_t *job)
{
#if defined(R5_CROP_RATIO) && R5_CROP_RATIO
    const struct crop_geometry *g = crop_ratio_active();
    const uint32_t *encode_record = g->preview, height = g->height;
    if (crop_ratio_off())
        return record;
#else
    const uint32_t height = XPAN_LARGE_HEIGHT;
#endif
    if (xpan_preview_height(job[0], job[1]) != height)
        return record;
    for (uint32_t i = 0u; i < 10u; ++i)
        if (record[i] != encode_stock[i])
            return record;
    return encode_record;
}
