/* Opt-in --focus-bracket: the pure colours of C-Log2 (see focus_bracket.h, "C-Log2").
 * After the brightness curve the image chip looks each colour up in a table of 25 x 25 x 25, which turns the sensor's colours into the chosen colour space. A log
 * curve bends how far apart red, green and blue are, so Canon's table for C-Log3 is right for greys only when the curve is C-Log2's; strong colours, blue most, end
 * far too dark. Here a table for C-Log2 is worked out in the camera from the camera's own: each of its colours is taken as light, looked up in Canon's table where
 * C-Log3 would have it, and written down again as C-Log2. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define STEPS 25u
#define COLOURS (STEPS * STEPS * STEPS) /* red goes fastest, blue slowest */
#define MOST (1023 * 16)
#include "focus_colour_numbers.h"

/* Canon's three for C-Log3, from E04E5512: BT.709, BT.2020 and Cinema Gamut. Colour differences are BT.709's in the last one too, as the file says. */
static const uint32_t tables[3] DATA = {0xe111f3b8u, 0xe112e7dcu, 0xe113dc00u};
#define HOLD 10u /* ticks after which a table given out has surely been read: the chip gets all of it at once, by a loop */

static uint32_t table; /* 0: no memory for it, then Canon's is used */
static uint32_t colour_from; /* Canon's that ours was made from; 0: none */
static uint32_t colour_busy, colour_held;

/* Brightness and two signed differences of 10 bits each, one of them at a time. */
CODE static int32_t part(uint32_t word, uint32_t which)
{
    return which ? (int32_t)(word << (which == 1u ? 12u : 22u)) >> 22 : (int32_t)(word >> 20 & 1023u);
}

CODE static int32_t log2_of(int32_t log3, uint32_t class)
{
    log3 = log3 < 0 ? 0 : log3 > MOST ? MOST : log3;
    if (!class && log3 < 256 * 16) {
        uint32_t i = (uint32_t)log3 >> 7;
        int32_t w = log3 & 127;
        return (fine[i] * (128 - w) + fine[i + 1u] * w) >> 7;
    }
    const uint16_t *c = curve[class] + (log3 >> 8);
    int32_t w = log3 & 255;
    return (c[0] * (256 - w) + c[1] * w) >> 8;
}

CODE static int32_t limit(int32_t v) /* 16ths, to a signed 10 bits */
{
    v = (v + 8) >> 4;
    return v > 511 ? 511 : v < -512 ? -512 : v;
}

CODE static void build(const volatile uint32_t *from, const struct weights *k)
{
    volatile uint32_t *to = (volatile uint32_t *)(uintptr_t)table;
    uint32_t step[3] = {0u, 0u, 0u}; /* of red, green and blue */
    for (uint32_t n = 0u; n < COLOURS; ++n) {
        uint32_t most = 0u, at = 0u;
        int32_t part_of[3], value[3], light[3];
        for (uint32_t i = 0u; i < 3u; ++i)
            most = step[i] > most ? step[i] : most;
        uint32_t class = most > PLAIN ? most - PLAIN : 0u;
        for (uint32_t i = 0u, each = 1u; i < 3u; ++i, each *= STEPS) {
            uint32_t place = places[class][step[i]], whole = place >> 7;
            whole = whole > STEPS - 2u ? STEPS - 2u : whole;
            part_of[i] = (int32_t)(place - (whole << 7));
            at += whole * each;
        }
        uint32_t corner[8];
        for (uint32_t i = 0u; i < 8u; ++i)
            corner[i] = from[at + (i & 1u) + (i >> 1 & 1u) * STEPS + (i >> 2) * STEPS * STEPS];
        for (uint32_t p = 0u; p < 3u; ++p) {
            int32_t line[4];
            for (uint32_t i = 0u; i < 4u; ++i)
                line[i] = part(corner[2u * i], p) * (128 - part_of[0]) + part(corner[2u * i + 1u], p) * part_of[0];
            int32_t near = (line[0] * (128 - part_of[1]) + line[1] * part_of[1]) >> 7, far = (line[2] * (128 - part_of[1]) + line[3] * part_of[1]) >> 7;
            value[p] = (near * (128 - part_of[2]) + far * part_of[2]) >> 10; /* 16ths */
        }
        light[0] = log2_of(value[0] + (k->rr * value[2] >> 12), class);
        light[1] = log2_of(value[0] - ((k->gb * value[1] + k->gr * value[2]) >> 12), class);
        light[2] = log2_of(value[0] + (k->bb * value[1] >> 12), class);
        int32_t y = (k->yr * light[0] + k->yg * light[1] + k->yb * light[2]) >> 12;
        to[n] = (uint32_t)((y + 8) >> 4) << 20 | ((uint32_t)limit(k->ib * (light[2] - y) >> 12) & 1023u) << 10 | ((uint32_t)limit(k->ir * (light[0] - y) >> 12) & 1023u);
        for (uint32_t i = 0u; i < 3u && ++step[i] == STEPS; ++i)
            step[i] = 0u;
    }
}

/* Whoever sets the image chip up for C-Log3 asks for the table, when a picture's path is opened. */
CODE uint32_t focus_colour_table(uint32_t canon)
{
    uint32_t which = 0u, mine = canon;
    while (which < 3u && tables[which] != canon)
        ++which;
    if (which == 3u || !__atomic_load_n(&table, __ATOMIC_ACQUIRE) || !focus_clog2_shown() || __atomic_exchange_n(&colour_busy, 1u, __ATOMIC_ACQUIRE)) /* another task is at it: Canon's */
        return canon;
    if (colour_from != canon && !__atomic_load_n(&colour_held, __ATOMIC_RELAXED)) {
        build((const volatile uint32_t *)(uintptr_t)canon, &weights[which == 1u]);
        colour_from = canon;
    }
    if (colour_from == canon) {
        __atomic_store_n(&colour_held, HOLD, __ATOMIC_RELAXED);
        mine = table;
    }
    __atomic_store_n(&colour_busy, 0u, __ATOMIC_RELEASE);
    return mine;
}

/* The camera starts: later the memory could be in use. */
CODE void focus_colour_room(void)
{
    if (!table)
        __atomic_store_n(&table, focus_heap_take(4u * COLOURS), __ATOMIC_RELEASE);
}

CODE void focus_colour_step(void)
{
    uint32_t left = __atomic_load_n(&colour_held, __ATOMIC_RELAXED);
    if (left)
        __atomic_compare_exchange_n(&colour_held, &left, left - 1u, 0, __ATOMIC_RELAXED, __ATOMIC_RELAXED);
}
