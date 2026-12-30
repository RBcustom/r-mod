/* Opt-in --crop-ratio camera: the XPan item's picture shows the ratio (crop_icon.h). */
#include "crop_icon.h"
#include "crop_ratio.h"
#include "menu_table.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
_Static_assert(CROP_ICON_SLOTS * CROP_ICON_SLOT_BYTES == MENU_EXTRA_RESERVED, "the slots are in the table's allocation");

#define GROUP 88u /* the path group's offset in the picture; after it come the timeline and the styles */
#define UNIT 10u  /* a digit is 33 x 51 units, the whole "2.34" 121 x 51, as wide and high as "XPan" */
enum { DOT = 10, GLYPHS };
/* x, y from the top left; a contour's last point has 0x80 added to x. Outlines clockwise, holes the other way. */
#define END 0x80u
static const uint8_t points[] DATA = {
    /* 0 */ 8, 0, 25, 0, 33, 8, 33, 43, 25, 51, 8, 51, 0, 43, END | 0, 8, 10, 10, 10, 41, 23, 41, END | 23, 10,
    /* 1 */ 14, 0, 24, 0, 24, 51, 14, 51, 14, 13, 5, 18, END | 5, 7,
    /* 2 */ 0, 8, 8, 0, 25, 0, 33, 8, 33, 20, 13, 41, 33, 41, 33, 51, 0, 51, 0, 40, 23, 17, 23, 10, 10, 10, 10, 16, END | 0, 16,
    /* 3 */ 0, 8, 8, 0, 25, 0, 33, 8, 33, 21, 29, 25, 33, 29, 33, 43, 25, 51, 8, 51, 0, 43, 0, 35, 10, 41, 23, 41,
            23, 30, 12, 30, 12, 20, 23, 20, 23, 10, 10, 10, END | 0, 16, /* "3.3" has to fit in one path */
    /* 4 */ 17, 0, 28, 0, 28, 31, 33, 31, 33, 41, 28, 41, 28, 51, 18, 51, 18, 41, 0, 41, END | 0, 31, 18, 15, 10, 31, END | 18, 31,
    /* 5 */ 0, 0, 33, 0, 33, 10, 10, 10, 10, 19, 25, 19, 33, 27, 33, 43, 25, 51, 8, 51, 0, 43, 0, 35, 10, 35, 10, 41, 23, 41,
            23, 29, END | 0, 29,
    /* 6 */ 8, 0, 25, 0, 33, 8, 33, 14, 23, 14, 23, 10, 10, 10, 10, 20, 25, 20, 33, 28, 33, 43, 25, 51, 8, 51, 0, 43, END | 0, 8,
            10, 30, 10, 41, 23, 41, END | 23, 30,
    /* 7 */ 0, 0, 33, 0, 33, 10, 17, 51, 6, 51, 22, 10, END | 0, 10,
    /* 8 */ 8, 0, 25, 0, 33, 8, 33, 43, 25, 51, 8, 51, 0, 43, END | 0, 8, 10, 10, 10, 20, 23, 20, END | 23, 10,
            10, 30, 10, 41, 23, 41, END | 23, 30,
    /* 9 */ 25, 51, 8, 51, 0, 43, 0, 37, 10, 37, 10, 41, 23, 41, 23, 31, 8, 31, 0, 23, 0, 8, 8, 0, 25, 0, 33, 8, END | 33, 43,
            23, 21, 23, 10, 10, 10, END | 10, 21,
    /* . */ 0, 41, 10, 41, 10, 51, END | 0, 51,
};
static const uint8_t contours[GLYPHS] DATA = {2, 1, 1, 1, 2, 1, 2, 1, 3, 2, 1};
struct place {
    uint8_t glyph, x;
};

#ifdef CROP_RATIO_HOST
extern uint8_t *crop_icon_host_table(void);
extern void crop_icon_host_clean(const void *start, uint32_t bytes);
#define picture_table crop_icon_host_table
#define clean crop_icon_host_clean
#else
#include "menu_native.h"
#define picture_table() ((uint8_t *)(uintptr_t)menu_table_ready())
#define clean(start, bytes) menu_clean((uint32_t)(uintptr_t)(start), bytes)
#endif

CODE static uint32_t half(const uint8_t *from)
{
    return from[0] | (uint32_t)from[1] << 8;
}
CODE static void put(uint8_t *to, uint32_t value, uint32_t bytes)
{
    for (; bytes; --bytes, value >>= 8)
        *(volatile uint8_t *)to++ = (uint8_t)value; /* volatile: no memcpy is linked */
}
CODE static uint32_t word(const uint8_t *from)
{
    return half(from) | half(from + 2) << 16;
}

/* One path: the record of its commands, then that of its coordinates. Returns the offset after it. */
CODE static uint32_t path(uint8_t *out, uint32_t at, const struct place *places, uint32_t count)
{
    uint32_t record = at, segments = 0u, coordinates = 0u;
    for (uint32_t pass = 0u; pass < 2u; ++pass) {
        for (uint32_t i = 0u; i < count; ++i) {
            const uint8_t *p = points;
            uint32_t left = 0u;
            for (uint32_t g = 0u; g < places[i].glyph; ++g)
                left += contours[g];
            for (; left; p += 2)
                left -= *p >> 7;
            uint32_t first = 1u;
            for (left = contours[places[i].glyph]; left; p += 2) {
                uint32_t end = *p >> 7;
                if (!pass) {
                    put(out + record + 6u + segments++, first ? 2u : 4u, 1u); /* move, line */
                    if (end)
                        put(out + record + 6u + segments++, 0u, 1u); /* close */
                } else {
                    put(out + record + 6u + 2u * coordinates++, (places[i].x + (*p & 0x7fu)) * UNIT, 2u);
                    put(out + record + 6u + 2u * coordinates++, p[1] * UNIT, 2u);
                }
                first = end;
                left -= end;
            }
        }
        uint32_t n = pass ? coordinates : segments, size = (2u + (pass ? 2u * n : n) + 7u) & ~3u;
        put(out + record, pass ? 0xaaa1u : 0xaaa0u, 2u);
        put(out + record + 2u, size, 2u);
        put(out + record + 4u, n, 2u);
        record += size;
    }
    return record;
}

CODE uint32_t crop_icon_draw(uint8_t *out, const uint8_t *xpan, uint32_t hundredths)
{
    uint32_t tens = crop_ratio_divide(hundredths, 10u), ones = crop_ratio_divide(tens, 10u);
    const struct place dot = {DOT, 37u}, start[2] = {{(uint8_t)ones, 0u}, {(uint8_t)(tens - ones * 10u), 51u}},
                       last = {(uint8_t)(hundredths - tens * 10u), 88u};
    uint32_t at = GROUP + 16u, old = half(xpan + GROUP + 2u), total = word(xpan + 4u);
    for (uint32_t i = 0u; i < GROUP; ++i)
        put(out + i, xpan[i], 1u);
    put(out + GROUP, 0xcc10u, 2u);
    put(out + GROUP + 4u, 4u, 2u);
    for (uint32_t i = 0u; i < 4u; ++i) {
        put(out + GROUP + 6u + 2u * i, (at - GROUP - 6u) / 2u, 2u);
        at = i == 1u ? path(out, at, start, 2u) : path(out, at, i == 3u ? &last : &dot, 1u);
    }
    put(out + GROUP + 2u, at - GROUP, 2u);
    uint32_t moved = at - GROUP - old;
    for (uint32_t i = GROUP + old; i < total; ++i)
        put(out + (i + moved), xpan[i], 1u); /* moved may be negative */
    put(out + 4u, total + moved, 4u);
    put(out + 16u, total + moved, 4u);
    put(out + 20u, word(xpan + 20u) + moved, 4u);
    return total + moved;
}

CODE void crop_icon_show(uint32_t height, uint32_t hundredths)
{
    static uint32_t drawn[CROP_ICON_SLOTS], next; /* the height in each slot; 0: none */
    uint8_t *table = picture_table();
    if (!table)
        return; /* Canon's own picture stays */
    volatile uint32_t *entry = (volatile uint32_t *)(void *)table + MENU_TARGET_ID;
    uint32_t offset = MENU_TABLE_RESERVED;
#if CROP_RATIO_SWITCH
    if (height == XPAN_STOCK_LARGE_HEIGHT)
        offset = MENU_SOURCE_TARGET_PREFIX - (uint32_t)(uintptr_t)table; /* Canon's own picture */
    else
#endif
    if (height != XPAN_LARGE_HEIGHT) {
        uint32_t slot = 0u;
        while (slot < CROP_ICON_SLOTS && drawn[slot] != height)
            ++slot;
        if (slot == CROP_ICON_SLOTS) {
            slot = next;
            if (*entry == MENU_TABLE_RESERVED + MENU_PREFIX_RESERVED + slot * CROP_ICON_SLOT_BYTES)
                slot = slot + 1u < CROP_ICON_SLOTS ? slot + 1u : 0u;
            next = slot + 1u < CROP_ICON_SLOTS ? slot + 1u : 0u;
            uint8_t *to = table + MENU_TABLE_RESERVED + MENU_PREFIX_RESERVED + slot * CROP_ICON_SLOT_BYTES;
            for (uint32_t i = 0u; i < CROP_ICON_SLOT_BYTES; i += 4u)
                *(volatile uint32_t *)(void *)(to + i) = 0u;
            put(to, crop_icon_draw(to + 4u, table + MENU_TABLE_RESERVED + 4u, hundredths), 4u);
            clean(to, CROP_ICON_SLOT_BYTES);
            drawn[slot] = height;
        }
        offset = MENU_TABLE_RESERVED + MENU_PREFIX_RESERVED + slot * CROP_ICON_SLOT_BYTES;
    }
    __atomic_store_n(entry, offset, __ATOMIC_RELEASE);
    clean(table + 4u * MENU_TARGET_ID, 4u);
}
