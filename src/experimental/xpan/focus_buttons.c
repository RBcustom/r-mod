/* Opt-in --focus-bracket: three functions of the R6 Mark III in Canon's own page "Customize buttons for shooting", on any button it has for photos: "Pre-cont.
 * shooting", "Start/stop whole area AF tracking" and "Direct select of sub to detect", with that camera's names, numbers and places in the list. And the
 * mod's own pictures, with the pre-capture symbol of live view.
 *
 * Canon's table of the buttons (13EDA4, stored in the camera) never gets a number it does not know. A button with one of ours has Canon's own "Focus guide"
 * there, which the list of each of these buttons has, and ours is in state.custom, which goes to the card. Only Canon's two pages are told ours. The camera
 * side hears a press first (E07024E0 and nine like it) and tells the screens only of functions that it does not do itself: "Focus guide" is one of those,
 * "Direct AF method selection" (build 115) is not. Then the press goes Canon's whole way to the start of a function (E0B16410), with all its tests; there ours
 * takes the place of that one. (With "No function", build 114, the way ends before that.)
 * Known limit: without the mod such a button switches Canon's focus guide on and off. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#include "focus_own_pictures.h" /* from tools/own_pictures.py */
#define MORE __atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE)
#define CUSTOM __atomic_load_n(&focus_bracket_state.custom, __ATOMIC_ACQUIRE)
#define TICKS __atomic_load_n(&focus_bracket_state.ticks, __ATOMIC_ACQUIRE)
#define WORD(at) (*(const volatile uint32_t *)(uintptr_t)(at))
#define NO_FUNCTION 0x1du
#define CARRIER 0x52u /* "Focus guide" */
#define FC_MOVIE 0xe07d8591u    /* 1: a button's function for movies counts */
#define FC_SCREEN_NOW 0xe07c659fu /* 0: shooting, no menu, no playback */
/* Canon's pages: "Customize buttons" and the list for one button. */
#define PAGE 0xe0b9c000u
#define PAGE_END 0xe0b9e000u
#define LIST 0xe0c43000u
#define LIST_END 0xe0c45000u
/* A button in those pages: movie, button, name, two pictures, 0x3C, list, how many, more; and an entry of the list: function, name, 0, picture, height, page
 * for more settings (0x1D: none). */
enum { R_MOVIE, R_BUTTON, R_LIST = 6, R_COUNT, RECORD_WORDS = 9 };
#define ENTRY_WORDS 6u
#define MOST 51u  /* the longest list of these buttons */
#define FEWEST 36u /* the shortest; those of the dials are shorter still */
static const uint8_t buttons[FB_CUSTOM_BUTTONS] DATA = {12u, 19u, 1u, 2u, 21u, 3u, 4u, 5u, 20u, 7u}; /* movie, MODE, AF-ON, AE lock, AF point, DOF preview, lens AF stop, M-Fn, LCD light, SET */
static const uint16_t presses[FB_CUSTOM_BUTTONS] DATA __attribute__((aligned(4))) = {0x2du, 0x44u, 0x46u, 0x48u, 0x4au, 0x60u, 0x4eu, 0x22u, 0x4cu, 0x83cu}; /* + 0x10000000, but SET's */
#define PRESS_SET 0x83cu
static const uint32_t ours[3][ENTRY_WORDS] DATA = {
    {0xd7u, FB_TEXT_AHEAD, 0u, FB_PICTURE_PRE, 0x2cu, NO_FUNCTION},
    {0x92u, FB_TEXT_BUTTON_TRACK, 0u, 0x4000005fu, 0x2cu, NO_FUNCTION},
    {0xa0u, FB_TEXT_BUTTON_SUBJECT, 0u, 0x4000087du, 0x2cu, NO_FUNCTION}};
static const uint8_t after[3] DATA = {0x40u, 0x07u, 0x2au}; /* "Drive mode", "Set AF point to center", "Direct AF method selection" */

static uint32_t list[(MOST + 3u) * ENTRY_WORDS], record[RECORD_WORDS]; /* GUI task only, for one button at a time */

CODE static uint32_t slot(uint32_t button)
{
    uint32_t i = 0u;
    while (i < FB_CUSTOM_BUTTONS && buttons[i] != button)
        ++i;
    return i;
}

CODE static uint32_t which(uint32_t function) /* 1 to 3, 0: Canon's */
{
    for (uint32_t i = 0u; i < 3u; ++i)
        if (ours[i][0] == function)
            return i + 1u;
    return 0u;
}

/* GUI task. The record of a button with ours in its list; Canon's own for a movie or any other control. */
CODE const uint32_t *focus_buttons_record(const uint32_t *canon)
{
    if (!canon || canon[R_MOVIE] || slot(canon[R_BUTTON]) >= FB_CUSTOM_BUTTONS || canon[R_COUNT] > MOST || canon[R_COUNT] < FEWEST)
        return canon;
    const uint32_t *from = (const uint32_t *)(uintptr_t)canon[R_LIST];
    volatile uint32_t *to = list; /* volatile: no memcpy is linked */
    uint32_t count = canon[R_COUNT], all = count;
    for (uint32_t i = 0u; i < count; ++i, from += ENTRY_WORDS) {
        for (uint32_t k = 0u; k < ENTRY_WORDS; ++k)
            *to++ = from[k];
        for (uint32_t n = 0u; n < 3u; ++n)
            if (from[0] == after[n] && all < MOST + 3u) {
                for (uint32_t k = 0u; k < ENTRY_WORDS; ++k)
                    *to++ = ours[n][k];
                ++all;
            }
    }
    for (uint32_t k = 0u; k < RECORD_WORDS; ++k)
        ((volatile uint32_t *)record)[k] = k == R_LIST ? (uint32_t)(uintptr_t)list : k == R_COUNT ? all : canon[k];
    return record;
}

/* GUI task, the page of all buttons: the record in which it looks for this function. */
CODE const uint32_t *focus_buttons_shown(const uint32_t *canon, uint32_t function)
{
    return which(function) ? focus_buttons_record(canon) : canon;
}

/* Any task: Canon asks what a button does in photos. */
CODE uint32_t focus_buttons_get(uint32_t canon, uint32_t button, uint32_t caller)
{
    if (canon != CARRIER || (caller - PAGE >= PAGE_END - PAGE && caller - LIST >= LIST_END - LIST))
        return canon;
    uint32_t at = slot(button), own = at < FB_CUSTOM_BUTTONS ? FB_CUSTOM_FIELD(CUSTOM, at) : 0u;
    return own ? ours[own - 1u][0] : canon;
}

/* GUI task: a function was chosen for a button. Gives the one for Canon's table. */
CODE uint32_t focus_buttons_choose(uint32_t button, uint32_t function, uint32_t movie)
{
    uint32_t own = which(function), at = slot(button), custom = CUSTOM;
    if (!movie && at < FB_CUSTOM_BUTTONS)
        __atomic_store_n(&focus_bracket_state.custom, (custom & ~(3u << 2u * at)) | own << 2u * at, __ATOMIC_RELEASE);
    return own ? CARRIER : function;
}

static uint32_t message, message_at; /* GUI task: a picture to show for a moment */

CODE void focus_buttons_say(uint32_t picture)
{
    message = picture;
    message_at = TICKS;
}

/* GUI task. Pre-capture on, as it was last, or off. */
CODE void focus_buttons_ahead(void)
{
    uint32_t more = MORE, now = FB_AHEAD_FIELD(more), custom = CUSTOM, last = FB_CUSTOM_AHEAD(custom);
    if (now)
        __atomic_store_n(&focus_bracket_state.custom, (custom & ~(15u << FB_CUSTOM_AHEAD_SHIFT)) | now << FB_CUSTOM_AHEAD_SHIFT, __ATOMIC_RELEASE);
    now = now ? 0u : last ? last : FB_AHEAD_CANON;
    __atomic_store_n(&focus_bracket_state.more, (more & ~(15u << FB_AHEAD_SHIFT)) | now << FB_AHEAD_SHIFT, __ATOMIC_RELEASE);
    focus_buttons_say(now ? FB_PICTURE_PRE : FB_PICTURE_PRE_OFF);
}

/* GUI task, where Canon starts a button's function, after its own tests. 1: it was ours, Canon does nothing more. */
CODE uint32_t focus_buttons_invoke(uint32_t function, uint32_t event)
{
    uint32_t key = event == PRESS_SET ? event : event - 0x10000000u, at = 0u;
    if (function != CARRIER || (key == PRESS_SET && event != PRESS_SET))
        return 0u;
    while (at < FB_CUSTOM_BUTTONS && presses[at] != key)
        ++at;
    uint32_t own = at < FB_CUSTOM_BUTTONS ? FB_CUSTOM_FIELD(CUSTOM, at) : 0u;
    if (!own || ((uint32_t (*)(void))FC_MOVIE)())
        return 0u;
    if (!((uint32_t (*)(void))FC_SCREEN_NOW)())
        focus_key_job(own == 1u ? FB_JOB_AHEAD : own == 2u ? FB_JOB_TRACK : FB_JOB_SUBJECT);
    return 1u;
}

/* The pictures. Another processor reads them, so they go to Canon's heap and out of the data cache, as those of the shutter modes. */
#define CANON_HEAP_BASE 0x012c9000u
#define CANON_HEAP_END 0x02140000u
#define CANON_HEAP_TAKE 0xe08093c1u /* (heap, bytes); 0: no room */
#define SIZE(x) ((uint16_t)(sizeof(x) / 4u))
static const struct { const uint32_t *words; uint32_t count; } pictures[FB_PICTURES] DATA = {
    {own_pre, SIZE(own_pre)}, {own_pre_off, SIZE(own_pre_off)}, {own_horse, SIZE(own_horse)}, {own_plane, SIZE(own_plane)}, {own_train, SIZE(own_train)}};
#define ALL_WORDS (SIZE(own_pre) + SIZE(own_pre_off) + SIZE(own_horse) + SIZE(own_plane) + SIZE(own_train))
static uint32_t copy; /* GUI task only. 0: not tried yet, 1: no memory */

CODE uint32_t focus_buttons_pictures(void) /* 1: there are pictures */
{
    if (copy)
        return copy != 1u;
    copy = 1u;
    uint32_t to = WORD(0x5350u) == CANON_HEAP_BASE ? ((uint32_t (*)(uint32_t, uint32_t))CANON_HEAP_TAKE)(CANON_HEAP_BASE, 4u * ALL_WORDS) : 0u, at = to;
    if (to < CANON_HEAP_BASE || to >= CANON_HEAP_END || (to & 3u))
        return 0u;
    for (uint32_t n = 0u; n < FB_PICTURES; ++n)
        for (uint32_t i = 0u; i < pictures[n].count; ++i, at += 4u)
            *(volatile uint32_t *)(uintptr_t)at = pictures[n].words[i];
#ifdef OBSERVER_FIRMWARE
    __asm__ volatile("dsb sy" ::: "memory");
    for (uint32_t line = to & ~31u; line < at; line += 32u)
        __asm__ volatile("mcr p15,0,%0,c7,c10,1" ::"r"(line) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
#endif
    copy = to;
    return 1u;
}

/* At every drawing of any picture: where ours is, or 0. */
CODE uint32_t focus_buttons_picture(uint32_t picture)
{
    uint32_t number = picture - FB_PICTURE_PRE;
    if (number >= FB_PICTURES || !focus_buttons_pictures())
        return 0u;
    uint32_t at = copy + 4u; /* after its size */
    for (uint32_t n = 0u; n < number; ++n)
        at += 4u * pictures[n].count;
    return at;
}

/* The symbol, in the item of live view that has the other letter of a dual fisheye lens (E0628546 draws that, just before this). As on the R6 Mark III
 * (E063F960): steady while a burst runs and nothing is saved yet, blinking while the camera still writes and cannot begin again. */
#define ITEM 0x125u
#define RULE_LENS 0x89u
#define CANON_SAW 0x229c4u /* four words: Canon hides the item when one of them changes */
#define SHOWN_TICKS 100u   /* 2 s */
#define BLINK 16u
#define FC_VISIBLE 0xe0778dafu
#define FC_SCREEN 0xe07c5ccfu
#define FC_POSTURE 0xe0b0e22fu
#define FC_ITEM_SET 0xe07ca42du
#define FC_ITEM_PICTURE 0xe062843fu
#define FC_ITEM_PLACE 0xe0628001u
#define FC_ITEM_POSITION 0xe07936c7u
#define FC_ITEM_SIZE 0xe07936f1u
#define FC_ITEM_SHOW 0xe07c33d7u
#define ANGLE 0x20c1d00u
static const uint8_t places[3][4] DATA = {{121u, 104u, 36u, 32u}, {13u, 100u, 32u, 28u}, {15u, 132u, 32u, 28u}}; /* x/4, y, height, picture height: below the subject's */
static uint32_t drawn, saw;

/* GUI task, at every refresh of live view. */
CODE void focus_buttons_icon(uint32_t window, uint32_t force)
{
    if (((uint32_t (*)(uint32_t))FC_VISIBLE)(RULE_LENS)) {
        drawn = ~0u;
        return;
    }
    uint32_t canon = WORD(CANON_SAW) * 27u + WORD(CANON_SAW + 4u) * 9u + WORD(CANON_SAW + 8u) * 3u + WORD(CANON_SAW + 12u), filling = focus_ahead_shown();
    uint32_t screen = ((uint32_t (*)(void))FC_SCREEN)(), picture = filling == 1u || (filling && TICKS & BLINK) ? FB_PICTURE_PRE : 0u;
    if (message && TICKS - message_at < SHOWN_TICKS)
        picture = message;
    else
        message = 0u;
    if (screen > 1u || (picture - FB_PICTURE_PRE < FB_PICTURES && !focus_buttons_pictures()))
        picture = 0u;
    if (screen && ((uint32_t (*)(void))FC_POSTURE)())
        screen = 2u;
    uint32_t now = picture ? (picture & 0xffffu) | (screen + 1u) << 16 : 0u;
    if (canon != saw || drawn == ~0u)
        force = 1u;
    saw = canon;
    if (now == drawn && !(force && now))
        return;
    drawn = now;
    if (now) {
        const uint8_t *place = places[screen];
        uint32_t look[3] = {picture, place[3] | 100u << 16, 100u}, angle = 0u;
        ((uint32_t (*)(uint32_t, uint32_t, const void *, uint32_t, uint32_t))FC_ITEM_SET)(window, ANGLE, &angle, 4u, ITEM);
        ((void (*)(uint32_t, uint32_t, const void *))FC_ITEM_PICTURE)(window, ITEM, look);
        ((void (*)(uint32_t, uint32_t, uint32_t))FC_ITEM_PLACE)(window, 1u, ITEM);
        ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FC_ITEM_POSITION)(window, 4u * place[0], place[1], ITEM);
        ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FC_ITEM_SIZE)(window, 48u, place[2], ITEM);
    }
    ((void (*)(uint32_t, uint32_t, uint32_t))FC_ITEM_SHOW)(window, ITEM, now != 0u);
}
