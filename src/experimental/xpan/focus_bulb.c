/* Opt-in --focus-bracket: exposure times above 30 s on the dial of the shutter speed (see focus_bracket.h, "Past 30 s"). */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define SETTINGS (*(const volatile uint32_t *)(*(const volatile uint32_t *)0x0001266cu + 0x3534u)) /* the settings in use */
#define MODE (*(const volatile uint32_t *)(SETTINGS + 8u))
#define MODE_M 3
#define MODE_B 4u
#define TV_30S (-0xf00)
#define KIND_SHUTTER 0u
#define KIND_APERTURE 1u
#define MAIN_DIAL 0u
#define DIALS 3u /* 7: the lens ring */
#define DIAL_CLICKS ((int32_t (*)(uint32_t, uint32_t))0xe0651901u)    /* (dial, 1: Canon's "Dial direction" counts); counts anew */
#define DIAL_TOLD ((void (*)(uint32_t, int32_t))0xe0287cd1u)          /* what Canon does with the clicks of its main dial */
#define GET_TIMER ((void (*)(uint8_t *))0xe07d68adu)                  /* on, hours, minutes, seconds */
#define SET_TIMER ((void (*)(const uint8_t *))0xe07d68c7u)            /* as Canon's menu does */
#define DIAL_MODE ((uint32_t (*)(void))0xe05a6161u)                   /* GUI: the mode chosen, or C1 to C3 */
#define MODE_ALLOWED ((uint32_t (*)(uint32_t))0xe0b6978fu)            /* Canon's "Restrict shooting modes" */
#define CHOOSE_MODE ((void (*)(uint32_t))0xe07dbe3fu)                 /* GUI_SetAEMode, as Canon's screens for the mode do */
#define DRAW_TIME ((void (*)(uint32_t, uint32_t))0xe062c5a1u)         /* (window, draw even without a change) */
#define REDRAW ((void (*)(uint32_t))0xe06024a7u)
#define CLICKS focus_bracket_state.bulb_clicks
#define ON (__atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE) & FB_BULB)
#define TICKS __atomic_load_n(&focus_bracket_state.ticks, __ATOMIC_ACQUIRE)
#define MODE_TICKS 50u /* a second for Canon to change the mode */
#define OLD_TICKS 100u /* clicks that no live view has seen since are forgotten */

static const uint16_t times[] DATA = {60u, 90u, 120u, 180u, 240u, 300u, 480u, 600u, 720u, 900u};
#define TIMES (sizeof(times) / sizeof(times[0]))

static uint32_t shutter_dial, turned_at; /* the camera control task writes them */

CODE static uint32_t bulb(void)
{
    return ON && MODE == MODE_B;
}

CODE static void longer(int32_t clicks)
{
    __atomic_store_n(&turned_at, TICKS, __ATOMIC_RELEASE);
    (void)__atomic_fetch_add(&CLICKS, clicks, __ATOMIC_ACQ_REL);
}

/* Camera control task: a dial was turned. 1: done with it. */
CODE uint32_t focus_bulb_dial(uint32_t kind, uint32_t dial)
{
    if (!ON)
        return 0u;
    if (kind == KIND_SHUTTER && dial < DIALS && MODE == MODE_M)
        shutter_dial = dial; /* the same one goes on in B, where Canon's dials have the aperture */
    if (MODE != MODE_B || !(kind == KIND_SHUTTER || (kind == KIND_APERTURE && dial == shutter_dial)))
        return 0u;
    int32_t clicks = DIAL_CLICKS(dial, 1u);
    if (dial == MAIN_DIAL)
        DIAL_TOLD(0x35u, clicks);
    longer(-clicks);
    return 1u;
}

/* Camera control task: Canon works out the next shutter speed. step: clicks, speed now, limits, 1/3 or 1/2, mode, movie. */
CODE void focus_bulb_slower(const int32_t *step)
{
    if (ON && step[0] < 0 && *(const int16_t *)(const void *)(step + 1) == TV_30S && step[4] == MODE_M && step[5] != 1)
        longer(-step[0]);
}

CODE static uint32_t seconds(void) /* 0: no timer */
{
    uint8_t timer[4] = {0u, 0u, 0u, 0u};
    GET_TIMER(timer);
    return timer[0] == 1u ? timer[1] * 3600u + timer[2] * 60u + timer[3] : 0u;
}

CODE static void set_seconds(uint32_t now)
{
    uint8_t timer[4];
    GET_TIMER(timer);
    timer[0] = now != 0u;
    if (now) {
        timer[1] = timer[2] = 0u;
        for (; now >= 60u; now -= 60u)
            ++timer[2];
        timer[3] = (uint8_t)now;
    }
    SET_TIMER(timer);
}

/* GUI task, at every refresh of live view. M at 30 s, then B with 60 to 900 s, and back. */
CODE void focus_bulb_refresh(uint32_t window)
{
    static uint32_t asked, asked_at; /* a mode, and 1 more */
    if (!ON) {
        CLICKS = 0;
        return;
    }
    uint32_t mode = MODE, now = TICKS, chosen, was;
    if (asked && mode + 1u != asked && now - asked_at < MODE_TICKS)
        return;
    asked = 0u;
    int32_t clicks = __atomic_exchange_n(&CLICKS, 0, __ATOMIC_ACQ_REL);
    if (!clicks || now - __atomic_load_n(&turned_at, __ATOMIC_ACQUIRE) > OLD_TICKS || (mode != MODE_M && mode != MODE_B))
        return;
    chosen = DIAL_MODE(); /* C1 to C3 keep the mode saved in them */
    if (mode == MODE_M && (clicks < 0 || chosen != MODE_M || MODE_ALLOWED(MODE_B) != 1u))
        return;
    was = now = mode == MODE_B ? seconds() : 0u;
    for (; clicks > 0; --clicks)
        for (uint32_t i = 0u; i < TIMES; ++i)
            if (times[i] > now) {
                now = times[i];
                break;
            }
    for (; clicks < 0; ++clicks) {
        uint32_t next = 0u;
        for (uint32_t i = 0u; i < TIMES && times[i] < now; ++i)
            next = times[i];
        now = next;
    }
    if (now == was)
        return;
    set_seconds(now);
    if (mode == MODE_M || (!now && chosen == MODE_B && MODE_ALLOWED(MODE_M) == 1u)) {
        mode = mode == MODE_M ? MODE_B : MODE_M;
        asked = mode + 1u;
        asked_at = TICKS;
        CHOOSE_MODE(mode); /* Canon draws the rest */
        return;
    }
    DRAW_TIME(window, 1u);
    REDRAW(window);
}

/* GUI task: the text for the exposure time. 1: written, seconds and their sign as Canon has it, where BULB would be. */
CODE uint32_t focus_bulb_text(char *text)
{
    uint32_t left = bulb() ? seconds() : 0u, n = 0u;
    if (!left || left > 9999u)
        return 0u;
    for (uint32_t unit = 1000u; unit; unit = unit == 1000u ? 100u : unit == 100u ? 10u : unit == 10u ? 1u : 0u) {
        char digit = '0';
        for (; left >= unit; left -= unit)
            ++digit;
        if (n || digit != '0')
            text[n++] = digit;
    }
    text[n++] = '"';
    text[n] = 0;
    return 1u;
}
