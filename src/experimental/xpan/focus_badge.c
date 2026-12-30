/* Opt-in --focus-bracket: the camera's own C.LOG3 badge with a 2 in place of the 3 (see focus_bracket.h, "C-Log2"). Made from the ROM when the camera
 * starts: the two pictures for the screen, and one more character in the small font of symbols that every language falls back on. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define POINTS 40u
/* Our own 2: from the left end of the bow over the top, clockwise; as wide and high as the 3 of the font, up is more. */
static const struct { uint8_t x; uint16_t y; } two[POINTS] DATA = {
    {8u, 553u}, {28u, 565u}, {48u, 574u}, {69u, 581u}, {90u, 586u}, {112u, 587u}, {143u, 584u}, {170u, 574u}, {193u, 558u}, {211u, 537u},
    {225u, 510u}, {233u, 477u}, {236u, 440u}, {234u, 401u}, {227u, 365u}, {215u, 329u}, {200u, 293u}, {182u, 256u}, {160u, 215u}, {94u, 82u},
    {243u, 82u}, {243u, 0u}, {0u, 0u}, {0u, 70u}, {96u, 250u}, {114u, 286u}, {130u, 318u}, {144u, 348u}, {154u, 377u}, {160u, 406u},
    {162u, 436u}, {159u, 461u}, {152u, 481u}, {140u, 496u}, {124u, 504u}, {104u, 507u}, {80u, 504u}, {56u, 496u}, {34u, 484u}, {12u, 467u}};

/* The two pictures of C.LOG3, wide and narrow. In both the third path is at 340, its 3 begins at command 14 and coordinate 38. */
#define PICTURES 2u
#define PATH 340u
#define FIRST_COMMAND 14u
#define FIRST_COORDINATE 38u
#define SHARE(part, whole) (((part) * 65536u + (whole) / 2u) / (whole))
static const struct { uint32_t rom, bytes, left, bottom, wide, high; } pictures[PICTURES] DATA = {
    {0xe38eb294u, 1620u, 1270u, 549u, SHARE(190u, 243u), SHARE(458u, 587u)},
    {0xe38eb8ecu, 1628u, 939u, 524u, SHARE(141u, 243u), SHARE(401u, 587u)}};

/* The small font (0x11000009) up to its table "name"; the parts of the character C.LOG3 (U+E066 of the large one) before its 3, which comes last. */
#define FONT 0xe3bc4860u
#define GLYF 0x444u
#define GLYPH 0x1d88u        /* ours, over the names of the font and its glyphs, which nobody draws */
#define GLYPH_END 0x23f4u
#define FONT_END 0x25c4u
#define LOG3 0xe3b5cae8u
#define GLYPHS 90u           /* in Canon's font: ours is the next */
#define METRICS 79u
#define BEFORE 259u          /* points before the 3, the last of them here */
#define LAST_X 1449u
#define LAST_Y 443u
#define HMTX_AT FONT_END
#define LOCA_AT (HMTX_AT + 4u * (GLYPHS + 1u))
#define CMAP_AT (LOCA_AT + 2u * (GLYPHS + 2u))
#define NAME_AT (CMAP_AT + sizeof cmap)
#define POST_AT (NAME_AT + 8u)
#define FONT_BYTES (POST_AT + 32u)
#define FB_BADGE 0xe078u     /* free in all of Canon's fonts; focus_badge_text writes it */
/* Which glyph each character has: Canon's, and ours as number 90. */
static const uint16_t cmap[] DATA = {
    0u, 3u, 0u, 3u, 0u, 28u, 1u, 0u, 0u, 116u, 3u, 1u, 0u, 28u,
    4u, 88u, 0u, 18u, 16u, 3u, 2u,
    0xe012u, FB_BADGE, 0xe5b0u, 0xe5b3u, 0xe6d9u, 0xe6deu, 0xe6e3u, 0xe71eu, 0xffffu, 0u,
    0xe012u, FB_BADGE, 0xe5b0u, 0xe5b2u, 0xe6d9u, 0xe6deu, 0xe6e2u, 0xe71cu, 0xffffu,
    0x2047u, 0x1fe2u, 0x1a94u, 0x1a93u, 0x196eu, 0x196au, 0x1967u, 0x192fu, 1u,
    0u, 0u, 0u, 0u, 0u, 0u, 0u, 0u, 0u,
    6u, 12u, 0u, 0u, 1u, 0u};
#define PICTURE_LOG3 0x400001d0u /* the wide one; the narrow one is the next */
#define GUI_MODE (*(const volatile uint32_t *)(uintptr_t)0x8f40u)
#define GUI_PLAYBACK 0x2002u
#define CANON_HEAP (*(const volatile uint32_t *)(uintptr_t)0x5350u)
#define CANON_HEAP_BASE 0x012c9000u
#define CANON_HEAP_END 0x02140000u
#define CANON_HEAP_TAKE 0xe08093c1u /* (heap, bytes); 0: no room */
#define ROOM (1620u + 1628u + ((FONT_BYTES + 3u) & ~3u))
static uint32_t copy; /* 0: not made; else the two pictures and the font, one after the other. Written once, before Canon draws any text. */

CODE static void bytes(uint32_t to, uint32_t from, uint32_t count)
{
    for (uint32_t i = 0u; i < count; ++i)
        ((volatile uint8_t *)(uintptr_t)to)[i] = ((const volatile uint8_t *)(uintptr_t)from)[i];
}

CODE static uint32_t put(uint32_t to, uint32_t value) /* as in a font: the high byte first */
{
    ((volatile uint8_t *)(uintptr_t)to)[0] = (uint8_t)(value >> 8);
    ((volatile uint8_t *)(uintptr_t)to)[1] = (uint8_t)value;
    return to + 2u;
}

CODE static void draw(uint32_t to, uint32_t n)
{
    bytes(to, pictures[n].rom, pictures[n].bytes);
    const volatile uint8_t *command = (const volatile uint8_t *)(uintptr_t)(to + PATH + 6u + FIRST_COMMAND);
    volatile uint16_t *at = (volatile uint16_t *)(uintptr_t)(to + PATH + *(const volatile uint16_t *)(uintptr_t)(to + PATH + 2u) + 6u) + FIRST_COORDINATE;
    uint32_t i = 0u, x = 0u, y = 0u;
    /* Canon's commands stay: one for a point gets the next of ours, or the last again; one along x or y only stays where it is. */
    for (; *command; ++command) {
        for (uint32_t ends = *command == 10u ? 2u : 1u; ends; --ends) {
            if (*command != 6u && *command != 8u) {
                x = pictures[n].left + ((two[i].x * pictures[n].wide + 0x8000u) >> 16);
                y = pictures[n].bottom - ((two[i].y * pictures[n].high + 0x8000u) >> 16);
                if (i < POINTS - 1u)
                    ++i;
            }
            if (*command != 8u)
                *at++ = (uint16_t)x;
            if (*command != 6u)
                *at++ = (uint16_t)y;
        }
    }
}

/* The outline: the ends of its parts, no program, then a byte, the step in x and the step in y for every point. */
CODE static uint32_t outline(uint32_t to)
{
    bytes(to, LOG3, 24u);
    to = put(put(to + 24u, BEFORE + POINTS - 1u), 0u);
    bytes(to, LOG3 + 595u, 255u);
    to += 255u;
    for (uint32_t i = 0u; i < POINTS; ++i)
        ((volatile uint8_t *)(uintptr_t)to++)[0] = 1u;
    for (uint32_t way = 0u; way < 2u; ++way) {
        uint32_t last = way ? LAST_Y : LAST_X, count = way ? 234u : 236u;
        bytes(to, LOG3 + (way ? 1328u : 975u), count);
        to += count;
        for (uint32_t i = POINTS; i--;) { /* the parts of a font go round the other way */
            uint32_t now = way ? 114u + two[i].y : 1703u + two[i].x;
            to = put(to, now - last);
            last = now;
        }
    }
    return to;
}

CODE static void table(uint32_t font, uint32_t n, uint32_t at, uint32_t length)
{
    put(put(font + 12u + 16u * n + 8u, 0u), at);
    put(put(font + 12u + 16u * n + 12u, 0u), length);
}

CODE static void font(uint32_t to)
{
    bytes(to, FONT, FONT_END);
    uint32_t end = (outline(to + GLYPH) - to + 1u) & ~1u;
    for (uint32_t i = 0u; i <= GLYPHS; ++i) { /* the width and the left edge of each */
        uint32_t from = FONT + 0x1b8u;
        bytes(to + HMTX_AT + 4u * i, from + 4u * (i < METRICS ? i : METRICS - 1u), 4u);
        if (i >= METRICS && i < GLYPHS)
            bytes(to + HMTX_AT + 4u * i + 2u, from + 4u * METRICS + 2u * (i - METRICS), 2u);
    }
    put(put(to + HMTX_AT + 4u * GLYPHS, 2099u), 77u);
    bytes(to + LOCA_AT, FONT + 0x38cu, 2u * (GLYPHS + 1u));
    put(to + LOCA_AT + 2u * (GLYPHS + 1u), (end - GLYF) / 2u);
    for (uint32_t i = 0u; i < sizeof cmap / 2u; ++i)
        put(to + CMAP_AT + 2u * i, cmap[i]);
    for (uint32_t i = 0u; i < 40u; i += 2u) /* no names; "post" 3: none for glyphs either */
        put(to + NAME_AT + i, i == 4u ? 6u : i == 8u ? 3u : 0u);
    put(to + 0x114u + 34u, GLYPHS + 1u);     /* hhea: widths */
    put(to + 0x138u + 4u, GLYPHS + 1u);      /* maxp: glyphs, points */
    put(to + 0x138u + 6u, BEFORE + POINTS);
    table(to, 3u, CMAP_AT, sizeof cmap);
    table(to, 5u, GLYF, end - GLYF);
    table(to, 8u, HMTX_AT, 4u * (GLYPHS + 1u));
    table(to, 9u, LOCA_AT, 2u * (GLYPHS + 2u));
    table(to, 11u, NAME_AT, 6u);
    table(to, 12u, POST_AT, 32u);
}

CODE uint32_t focus_heap_take(uint32_t count)
{
    uint32_t to = CANON_HEAP == CANON_HEAP_BASE ? ((uint32_t (*)(uint32_t, uint32_t))CANON_HEAP_TAKE)(CANON_HEAP_BASE, count) : 0u;
    return to < CANON_HEAP_BASE || to >= CANON_HEAP_END || (to & 3u) ? 0u : to;
}

/* Canon asks for the size of the small font, to load it: {address, size} of ours, or 0 to load its own. Another processor reads all of it, so it goes
 * where our other pictures are: Canon's heap, and out of the data cache. */
CODE uint32_t focus_badge_font(uint32_t *size)
{
    focus_colour_room();
    if (!copy) {
        uint32_t to = focus_heap_take(ROOM);
        if (!to)
            return 0u;
        draw(to, 0u);
        draw(to + pictures[0].bytes, 1u);
        font(to + pictures[0].bytes + pictures[1].bytes);
#ifdef OBSERVER_FIRMWARE
        __asm__ volatile("dsb sy" ::: "memory");
        for (uint32_t line = to & ~31u; line < to + ROOM; line += 32u)
            __asm__ volatile("mcr p15,0,%0,c7,c10,1" ::"r"(line) : "memory");
        __asm__ volatile("dsb sy" ::: "memory");
#endif
        copy = to;
    }
    *size = FONT_BYTES;
    return copy + pictures[0].bytes + pictures[1].bytes;
}

/* At every drawing of a picture. In playback Canon's stays: there it is about the file. */
CODE uint32_t focus_badge_picture(uint32_t picture)
{
    uint32_t n = picture - PICTURE_LOG3;
    if (n >= PICTURES || !copy || GUI_MODE == GUI_PLAYBACK || !focus_clog2_shown())
        return 0u;
    return copy + (n ? pictures[0].bytes : 0u);
}

/* Canon's "On (C.LOG3)" in the language of the menu, with our character. */
CODE const char *focus_badge_text(void)
{
    static char text[32];
    uint32_t from = ((uint32_t (*)(uint32_t, uint32_t))0xe026ad39u)(((uint32_t (*)(void))0xe07e14a7u)(), 0x268eu);
    const volatile uint8_t *canon = (const volatile uint8_t *)(uintptr_t)from;
    uint32_t found = 0u, i = 0u;
    if (!copy || !from)
        return "C-Log2";
    for (; i < sizeof text - 1u && canon[i]; ++i) {
        uint32_t here = i >= 2u && canon[i - 2u] == 0xeeu && canon[i - 1u] == 0x81u && canon[i] == 0xa6u;
        found |= here;
        ((volatile char *)text)[i] = (char)(here ? 0xb8u : canon[i]);
    }
    ((volatile char *)text)[i] = 0;
    return found && !canon[i] ? text : "C-Log2";
}
