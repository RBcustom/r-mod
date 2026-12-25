/* Opt-in --focus-bracket: the size of Zone AF (see focus_bracket.h, "Zone AF"). Any task that asks Canon for the zone.
 *
 * Canon keeps the zone of each AF method as a record in its ROM: a mask on the grid of 39 x 27 points, and the frame's size in the picture. The
 * frame, the points sent to the focus side and the area for faces and eyes all come from that record. Ours has the same form. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define GRID_COLUMNS 39u
#define MASK_BITS 0x8cu       /* bytes of the bitmap, after the two of the grid's size */
#define MASK_BYTES 0x96u
#define MASK_COLUMNS 0x92u    /* half-words; the two before them are offsets, 0 */
#define MASK_ROWS 0x94u
#define CANON 9               /* its zone is 9 x 9 */
#define RECORDS 28u
struct zone { uint32_t mask; uint16_t width, height; };

static const uint8_t sizes[FB_ZONE_WIDTHS] DATA = {CANON, 3u, 5u, 7u, 11u, 13u, 15u}; /* odd: the focus side centres the mask */
static const char names[FB_ZONE_WIDTHS][12] DATA = {"9 (Canon)", "3", "5", "7", "11", "13", "15"};
static uint8_t mask[MASK_BYTES] __attribute__((aligned(4)));
static struct zone zones[RECORDS];
static uint32_t ready; /* the size the mask was made for */
#define LV_STATE 0x1809cu
#define LV_METHOD 0x5f0u
#define METHOD_ZONE 4u
#define COUNT_LAST 999u
#define KEEP_TICKS 15u /* 20 ms each: an eye that is lost for a moment */
/* Half-words of the message: middle of the zone, frame, distance of the points; then the two eyes, 6 apart: a word "found", size, middle. */
enum { MSG_X = 2, MSG_WIDTH = 6, MSG_PITCH = 8, MSG_EYES = 0xac, EYE_X = 4 };
/* The autofocus's result: start of its grid, one distance before the first point. */
enum { RESULT_START = 0x4c };
#define LV_POINT 0x658u /* two half-words: the shown point's distance from its place in the grid */
/* Live view's task only: the last eye in the zone, x and y; the zone as Canon sent it. */
static uint32_t kept, kept_tick;
static uint16_t sent[MSG_PITCH + 2];

CODE const char *focus_zone_name(uint32_t extras, uint32_t shift)
{
    return names[FB_ZONE_FIELD(extras, shift)];
}

/* Every byte is stored once with its final value, so two tasks that do this at the same time do no harm. */
CODE static void make_mask(uint32_t columns, uint32_t rows, uint32_t middle)
{
    volatile uint8_t *m = mask; /* volatile: no memset is linked */
    m[0] = (uint8_t)columns;
    m[1] = (uint8_t)rows;
    for (uint32_t i = 0u, column = 0u, row = 0u; i < MASK_BITS; ++i) {
        uint32_t bits = 0u;
        for (uint32_t bit = 0u; bit < 8u; ++bit) {
            if (middle ? column == columns / 2u && row == rows / 2u : column < columns && row < rows)
                bits |= 1u << bit;
            if (++column == GRID_COLUMNS) {
                column = 0u;
                ++row;
            }
        }
        m[2u + i] = (uint8_t)bits;
    }
    m[MASK_COLUMNS - 4u] = middle ? (uint8_t)(columns / 2u) : 0u; /* a part of the grid has its place and size here, as in Canon's record 12 */
    m[MASK_COLUMNS - 2u] = middle ? (uint8_t)(rows / 2u) : 0u;
    m[MASK_COLUMNS] = middle ? 1u : (uint8_t)columns;
    m[MASK_ROWS] = middle ? 1u : (uint8_t)rows;
}

/* One direction: how many points from the middle to the eye, kept inside the frame. */
CODE static uint32_t nearest(uint32_t middle, uint32_t eye, uint32_t size, uint32_t pitch)
{
    int32_t at = (int32_t)middle, away = (int32_t)eye - at, step = (int32_t)pitch, room = (int32_t)size / 2 - step;
    int32_t sign = away < 0 ? -1 : 1;
    for (away *= sign; 2 * away > step && room >= step; away -= step, room -= step)
        at += sign * step;
    return (uint32_t)at;
}

CODE void focus_zone_shown(uint32_t view, const volatile uint16_t *result)
{
    volatile uint16_t *point = (volatile uint16_t *)(uintptr_t)(view + LV_POINT);
    if (!(__atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE) & FB_EYE) || *(const volatile uint32_t *)(uintptr_t)(view + LV_METHOD) != METHOD_ZONE || !(__atomic_load_n(&ready, __ATOMIC_ACQUIRE) & FB_EYE)) /* no such mask made yet */
        return;
    for (uint32_t i = 0u; i < 2u; ++i) {
        int32_t pitch = sent[MSG_PITCH + i], away = (int32_t)result[RESULT_START + i] + pitch - sent[MSG_X + i], size = sent[MSG_WIDTH + i];
        if (2 * away > size || -2 * away > size)
            away = 0; /* a result from before the zone was moved */
        point[i] = (uint16_t)(point[i] + mask[i] / 2u * (uint32_t)pitch + (uint32_t)away);
    }
}

CODE void focus_zone_eye(volatile uint16_t *message)
{
    uint32_t state = *(const volatile uint32_t *)(uintptr_t)LV_STATE, now = __atomic_load_n(&focus_bracket_state.ticks, __ATOMIC_ACQUIRE);
    if (!state || *(const volatile uint32_t *)(uintptr_t)(state + LV_METHOD) != METHOD_ZONE) {
        kept = 0u;
        return;
    }
    for (uint32_t i = MSG_X; i < MSG_PITCH + 2u; ++i)
        ((volatile uint16_t *)sent)[i] = message[i];
    uint32_t counts = __atomic_load_n(&focus_bracket_state.eyes, __ATOMIC_ACQUIRE), seen = 0u, inside = 0u;
    for (uint32_t i = 0u; i < 3u && !inside; ++i) { /* the two eyes, then the one kept */
        const volatile uint16_t *eye = message + MSG_EYES + 6u * i;
        uint32_t x, y;
        if (i < 2u) {
            if (!(eye[0] | eye[1]))
                continue;
            seen = 1u;
            x = eye[EYE_X];
            y = eye[EYE_X + 1u];
        } else {
            if (!kept || now - kept_tick >= KEEP_TICKS)
                break;
            x = kept & 0xffffu;
            y = kept >> 16;
        }
        int32_t right = 2 * ((int32_t)x - message[MSG_X]), down = 2 * ((int32_t)y - message[MSG_X + 1]), width = message[MSG_WIDTH], height = message[MSG_WIDTH + 1];
        if (right > width || -right > width || down > height || -down > height)
            continue;
        inside = 1u + i;
        if (i < 2u) {
            kept = x | y << 16;
            kept_tick = now;
        }
        uint32_t across = message[MSG_PITCH], along = message[MSG_PITCH + 1];
        if (__atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE) & FB_EYE && across && along) {
            message[MSG_X] = (uint16_t)nearest(message[MSG_X], x, (uint32_t)width, across);
            message[MSG_X + 1] = (uint16_t)nearest(message[MSG_X + 1], y, (uint32_t)height, along);
        }
    }
    if ((counts & 1023u) < COUNT_LAST)
        __atomic_store_n(&focus_bracket_state.eyes, counts + (1u | seen << 10 | (inside - 1u < 2u) << 20), __ATOMIC_RELEASE);
}

/* canon: its record for Zone AF; the next is Large Zone vertical (more rows), the sixth after it Large Zone horizontal (13 columns). */
CODE const void *focus_zone(const void *canon, uint32_t record)
{
    const struct zone *own = canon;
    uint32_t extras = __atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE), key = (extras >> FB_ZONE_WIDTH_SHIFT & 63u) | (extras & FB_EYE);
    int32_t columns = sizes[FB_ZONE_FIELD(extras, FB_ZONE_WIDTH_SHIFT)], rows = sizes[FB_ZONE_FIELD(extras, FB_ZONE_HEIGHT_SHIFT)];
    if (!key || record >= RECORDS)
        return canon;
    int32_t tall = (own[1].height - own->height) * (rows - CANON), more = ((const uint8_t *)(uintptr_t)own[1].mask)[1] - CANON;
    if (more == 4) /* no division is linked, except by a constant */
        tall /= 4;
    else if (more == 10)
        tall /= 10;
    else if (more == 12)
        tall /= 12;
    else
        return canon;
    if (__atomic_load_n(&ready, __ATOMIC_ACQUIRE) != key) {
        make_mask((uint32_t)columns, (uint32_t)rows, key & FB_EYE);
        __atomic_store_n(&ready, key, __ATOMIC_RELEASE);
    }
    volatile struct zone *z = &zones[record];
    z->mask = (uint32_t)(uintptr_t)mask;
    z->width = (uint16_t)((own->width + (own[6].width - own->width) * (columns - CANON) / 4) & ~7);
    z->height = (uint16_t)((own->height + tall) & ~7);
    return (const void *)z;
}
