/* Opt-in --focus-bracket: "Limit subject to detect", as on the R6 Mark III: a line of ours in Canon's AF menu that opens Canon's own page with a row of
 * boxes to tick, that of "Limit AF methods" (E0BBC142). The page asks for all it shows by the number of the setting; between opening it from our line and the
 * next opening of any page of that kind the answers are ours. At least one box stays ticked, by Canon's own rule (E0AB0932).
 * The subjects without a tick are left out where a button goes through them; Canon's page "Subject to detect" still has all. GUI task only. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define CUSTOM __atomic_load_n(&focus_bracket_state.custom, __ATOMIC_ACQUIRE)
#define SETTING 15u        /* "Limit AF methods" among the pages of this kind */
#define SUBJECTS 5u        /* Auto, people, animals, vehicles, none: the bits of FB_CUSTOM_LIMIT */
#define PAGE 0xe0bba000u   /* the code of the page */
#define PAGE_END 0xe0bbc400u
#define FL_LIMIT_AF 0xe1feeca0u /* Canon's record: number, line, name, kind, help */
#define FL_OPEN 0xe0b40a59u     /* opens the page of the line that was chosen */
#define FL_GET_TRACKING 0xe07d7761u
#define FL_SET_TRACKING 0xe07d773du
#define PICTURE_AUTO 0x40000324u
static const uint16_t bits[SUBJECTS] DATA __attribute__((aligned(4))) = {4u, 0x400u, 2u, 0x20u, 0x40u}; /* what the page takes for its first boxes (E1FEECE0) */
static const uint32_t names[SUBJECTS] DATA = {FB_TEXT_AUTO, FB_TEXT_PEOPLE_ROW, 0x2628u, 0x26b6u, 0x2570u};
static const uint32_t icons[SUBJECTS] DATA = {PICTURE_AUTO, 0x4000087du, 0x4000087cu, 0x4000087eu, 0x400003cfu};
static uint32_t ours;

CODE static uint32_t first(void) /* without the new subjects there is no Auto */
{
    return !focus_models_here();
}

/* A line of the menu was chosen: which function opens its page. 1: ours, copied. */
CODE uint32_t focus_limit_opener(uint32_t line, uint32_t *to)
{
    if ((line & 0x7fffffffu) != FB_LIMIT_LINE)
        return 0u;
    for (uint32_t i = 0u; i < 5u; ++i)
        ((volatile uint32_t *)to)[i] = i == 0u ? FB_LIMIT_LINE : i == 4u ? FL_OPEN : 0u;
    return 1u;
}

/* The page opens: its record. 1: ours, copied. */
CODE uint32_t focus_limit_open(uint32_t line, uint32_t *to)
{
    ours = line == FB_LIMIT_LINE;
    if (!ours)
        return 0u;
    for (uint32_t i = 0u; i < 5u; ++i)
        ((volatile uint32_t *)to)[i] = i == 1u ? FB_LIMIT_LINE : i == 2u ? FB_TEXT_LIMIT : ((const uint32_t *)(uintptr_t)FL_LIMIT_AF)[i];
    return 1u;
}

/* How many boxes; 0: not ours. */
CODE uint32_t focus_limit_count(uint32_t setting)
{
    return ours && setting == SETTING ? SUBJECTS - first() : 0u;
}

/* The name (0) or the picture of a box; 0: not ours. */
CODE uint32_t focus_limit_box(uint32_t setting, uint32_t box, uint32_t picture)
{
    if (box >= focus_limit_count(setting))
        return 0u;
    box += first();
    return !picture ? names[box] : box ? icons[box] : focus_models_auto_picture();
}

/* The ticks as Canon keeps those of "Limit AF methods"; 0: not ours. */
CODE uint32_t focus_limit_get(uint32_t setting, uint32_t caller)
{
    uint32_t count = caller - PAGE < PAGE_END - PAGE ? focus_limit_count(setting) : 0u, off = FB_CUSTOM_LIMIT(CUSTOM) >> first(), ticks = 0u;
    for (uint32_t i = 0u; i < count; ++i)
        if (!(off >> i & 1u))
            ticks |= bits[i];
    return ticks;
}

/* SET: the ticks are chosen. A subject that lost its tick is not in use any more. 1: ours. */
CODE uint32_t focus_limit_set(uint32_t setting, uint32_t ticks)
{
    uint32_t count = focus_limit_count(setting), custom = CUSTOM, off = 0u, tracking[3];
    if (!count)
        return 0u;
    for (uint32_t i = 0u; i < count; ++i)
        if (!(ticks & bits[i]))
            off |= 1u << i;
    if (off == (1u << count) - 1u)
        return 1u;
    off = off << first() | (first() ? FB_CUSTOM_LIMIT(custom) & 1u : 0u);
    __atomic_store_n(&focus_bracket_state.custom, (custom & ~(31u << FB_CUSTOM_LIMIT_SHIFT)) | off << FB_CUSTOM_LIMIT_SHIFT, __ATOMIC_RELEASE);
    ((void (*)(uint32_t *))FL_GET_TRACKING)(tracking);
    if (!focus_models_limited(tracking[0]))
        return 1u;
    tracking[0] = focus_models_next(tracking[0]);
    ((void (*)(const uint32_t *))FL_SET_TRACKING)(tracking);
    return 1u;
}
