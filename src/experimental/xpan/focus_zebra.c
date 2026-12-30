/* Opt-in --focus-bracket: Canon's zebra pattern for photos too, with a choice of looks (see focus_bracket.h, "Zebras"). */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define GET(field) __atomic_load_n(&focus_bracket_state.field, __ATOMIC_ACQUIRE)
#define MOVIE 2u /* Canon's "live view or movie" setting */

/* Y, Cb, Cr, width (0..7; Canon draws with black, 2). */
#define LOOK(y, cb, cr, width) ((y) << 24 | (cb) << 16 | (cr) << 8 | (width))
static const uint32_t looks[FB_ZEBRAS] DATA = {
    LOOK(0x90u, 0x80u, 0x80u, 1u), LOOK(0x50u, 0x80u, 0x80u, 2u), LOOK(0x10u, 0x80u, 0x80u, 2u), LOOK(0x10u, 0x80u, 0x80u, 5u),
    LOOK(0x51u, 0x5au, 0xf0u, 2u), LOOK(0x51u, 0x5au, 0xf0u, 5u), LOOK(0x29u, 0xf0u, 0x6eu, 2u),
};
static const char names[FB_ZEBRAS + 1u][24] DATA = {"Zebra off", "Zebra faint", "Zebra grey", "Zebra black", "Zebra black wide",
                                                    "Zebra red", "Zebra red wide", "Zebra blue"};
static uint32_t applied; /* worker only */

/* Canon's setting (a copy: on, pattern, two levels) on its way to the display. Returns what Canon takes "movie" from. */
CODE uint32_t focus_zebra_setting(uint32_t *setting, uint32_t movie)
{
    uint32_t zebra = GET(zebra);
    if (!zebra || movie == MOVIE)
        return movie;
    setting[0] = 1u;
    return MOVIE;
}

CODE uint32_t focus_zebra_look(void) /* 0: Canon's own */
{
    uint32_t zebra = GET(zebra);
    return zebra ? looks[zebra - 1u] : 0u;
}

CODE const char *focus_zebra_name(void)
{
    return names[GET(zebra)];
}

CODE void focus_zebra_choose(uint32_t back)
{
    __atomic_store_n(&focus_bracket_state.zebra, fb_step(GET(zebra), FB_ZEBRAS, back), __ATOMIC_RELEASE);
}

CODE void focus_zebra_step(void)
{
    volatile uint32_t *sent = (volatile uint32_t *)(uintptr_t)FB_ZEBRA_SENT;
    uint32_t zebra = GET(zebra);
    if (zebra == applied || !*sent) /* 0: Canon has not set the display up yet */
        return;
    applied = zebra;
    *sent = 0u; /* or Canon drops a setting that differs in its look only */
    uint32_t message[3] = {FB_ZEBRA_LV_STATE, focus_bracket_api.lv_state(), 1u};
    focus_bracket_api.zebra_message(message);
}
