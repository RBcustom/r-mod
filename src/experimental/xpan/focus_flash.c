/* Opt-in --focus-bracket: flash with the electronic shutter (see focus_bracket.h, "Flash with the electronic shutter"). */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#else
#define CODE
#endif
#define FF_GET_SHUTTER 0xe07db6b9u /* the shutter setting, 3: electronic */
#define FF_SET_SHUTTER 0xe07db6a1u
#define FF_MOVIE 2u
#define FF_NO_SYNC (-0x7800)       /* Canon's answer for the electronic shutter */
#define FF_SYNC 0x1100             /* 1/50 s: the slowest third of a stop that is longer than the readout of 16.9 ms */
#define FF_BURN 1000u              /* us; Canon's own shortest time between the flash and the end it reports */
#define FF_ANY (-0x1000)           /* slower than 30 s */
#define FF_CHOICE 0xe077271du      /* E07726E4, Canon's choice of high-speed sync, right after it asked for the sync speed */
#define FF_HIGH_SPEED 2u
#define FF_PULSE 8u                /* us (E0BABC34) */
#define FF_EXPOSURE 0xe0959f99u    /* E0959F1A, the exposure calculation, likewise */
#define FF_EXPOSURE_FLAGS 0x14c86du /* its input + 0x7D; 4: the flash is in high-speed sync, so no limit */
#define FF_EXPOSURE_LIMITS 0x14c812u /* its input + 0x22: int16, the slowest and the fastest time that it may choose for a flash */
#define FF_OPEN 17200u             /* us after the start of the exposure: all lines are open. The last starts after 16.9 ms, measured on photos too */
#define FF_SEQUENCE 0x7c           /* in the shot: 0xD one photo, 0xE continuous, 0x41 focus stack */
#define FF_LAG 2000u               /* us from the order to the sensor to the first line; Canon gives it that early for 0xD and 0xE only (E0CA88F4) */
#define FF_CLOSING 300u            /* us to spare before the first line closes */
#define FF_SHORTEST 1600u          /* us that Canon's own sum (E0BAB7C4) makes of 0 */
#define FF_LONGEST 8000u           /* us; a V100 at low power is out after some 10 ms whatever it is told */

#ifdef OBSERVER_FIRMWARE
#define DATA __attribute__((section(".resident_rodata")))
#else
#define DATA
#endif
static const uint8_t presets[] DATA = {0u, 5u, 10u, 15u, 20u, 30u, 40u, 50u, 56u}; /* 56: -0.5 ms */

CODE static int32_t delay(void) /* tenths of a ms */
{
    int32_t field = (int32_t)FB_DELAY_FIELD(__atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE));
    return field > (int32_t)FB_DELAY_LATEST ? field - (int32_t)FB_DELAYS : field;
}

CODE const char *focus_flash_delay_name(void)
{
    static const char empty[8] DATA = "+0.0 ms";
    static char text[8];
    int32_t tenths = delay();
    uint32_t rest = (uint32_t)(tenths < 0 ? -tenths : tenths);
    for (uint32_t i = 0u; i < sizeof text; ++i)
        ((volatile char *)text)[i] = empty[i];
    if (tenths < 0)
        text[0] = '-';
    for (; rest >= 10u; rest -= 10u)
        ++text[1];
    text[3] = (char)('0' + rest);
    return tenths ? text : text + 1;
}

/* A tenth, or on to the next preset. */
CODE void focus_flash_delay_step(uint32_t back, uint32_t preset)
{
    uint32_t extras = __atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE), now = FB_DELAY_FIELD(extras), next = 0u;
    if (!preset)
        next = fb_step(now, FB_DELAYS - 1u, back);
    else
        for (uint32_t i = sizeof presets; i--;)
            if (presets[i] > now)
                next = presets[i];
    __atomic_store_n(&focus_bracket_state.extras, (extras & ~(63u << FB_DELAY_SHIFT)) | next << FB_DELAY_SHIFT, __ATOMIC_RELEASE);
}

CODE static uint32_t at(uint32_t address)
{
    return *(const volatile uint32_t *)(uintptr_t)address;
}

CODE static uint32_t chosen(void)
{
    return FB_FLASH_FIELD(__atomic_load_n(&focus_bracket_state.options, __ATOMIC_ACQUIRE));
}

/* Without a flash Canon still goes through its flash steps for every photo once firing is allowed: 11 ms more in a burst. So then all is as if switched off. */
CODE static uint32_t wanted(void)
{
    uint32_t ctx = at(FB_CTX_SLOT);
    return chosen() && ctx && *(const volatile uint8_t *)(uintptr_t)(ctx + FB_CTX_EXTERNAL) != 0u;
}

/* P, Tv, Av, M and Fv. C1 to C3 come here as the mode that is saved in them. Bulb and the scene modes are as stock. */
CODE uint32_t focus_flash_on(void)
{
    uint32_t ctx = at(FB_CTX_SLOT), mode = ctx ? at(ctx + 4u) : 0u;
    return wanted() && (mode <= 3u || mode == 0x37u);
}

/* Any task; caller: the return address of Canon's question. A flash in normal sync waits for the contact, which only the shutter unit closes.
 * focus_flash_way makes it fire on Canon's timer. In high-speed sync that is always so: let Canon choose that at every speed, if the flash is set to it. The light still has to fall
 * while all lines are open, so the exposure calculation must keep the limit that a flash without high-speed sync has. Canon fills its input
 * anew before each run (E095765C). */
CODE int32_t focus_flash_sync(uint32_t caller)
{
    if (!focus_flash_on())
        return FF_NO_SYNC;
    if (caller == FF_CHOICE)
        return FF_ANY;
    if (caller == FF_EXPOSURE) {
        *(volatile uint8_t *)FF_EXPOSURE_FLAGS &= (uint8_t)~4u;
        /* Where the camera chooses the time, Canon can put these at 1/60 (slow synchro setting, Fv) or, in high-speed sync, at more. */
        volatile int16_t *limit = (volatile int16_t *)FF_EXPOSURE_LIMITS;
        for (uint32_t i = 0u; i < 2u; ++i)
            if (limit[i] > FF_SYNC)
                limit[i] = FF_SYNC;
    }
    return FF_SYNC;
}

/* Canon's flash task, when a flash without high-speed sync is made ready. failed: Canon's own report that the contact does not work.
 * Not 0: tell the flash to fire on the signal of the timer instead of on the contact (Canon's "STSP 1st Sync Mode"). */
CODE uint32_t focus_flash_way(uint32_t failed)
{
    return failed || (chosen() && at(at(FB_CTX_SLOT) + FB_CTX_MODE) == FB_ELECTRONIC);
}

/* The same task, a moment later. Not 0: tell a flash that knows Canon's newer orders in the older ones, the only ones with "on the signal". Chosen for a
 * trigger that needs it (Godox X2T with firmware V1.4); a flash that fires with plain Enable keeps its own. */
CODE uint32_t focus_flash_orders(void)
{
    return chosen() == FB_FLASH_X2T && focus_flash_way(0u);
}

static uint32_t lit, begin;
static int32_t late; /* us, of the shot being taken: of light, from the start of the exposure to that of the timer's window, and the chosen delay in it */

/* PhotoOperator task, before every flash. message: +4 the kind of sync, +0x18 how long the flash must burn in us, for Canon the exposure and the
 * run of the curtains (shot+0x228); here as long as all lines of the sensor are open. */
CODE void focus_flash_ready(const uint8_t *shot, uint32_t *message)
{
    lit = FF_SHORTEST;
    late = 0;
    begin = FF_OPEN + FF_PULSE - FF_BURN; /* the signal is a pulse at the end of the window */
    if (!wanted() || at(at(FB_CTX_SLOT) + FB_CTX_MODE) != FB_ELECTRONIC)
        return;
    uint32_t exposure = message[6] - *(const uint32_t *)(const void *)(shot + 0x228), least = FF_OPEN + FF_CLOSING + (message[1] == FF_HIGH_SPEED ? FF_SHORTEST : 0u);
    int32_t room = exposure > least ? (int32_t)(exposure - least) : 0;
    late = 100 * delay();
    if (late > room)
        late = room;
    begin += (uint32_t)late;
    if (message[1] != FF_HIGH_SPEED)
        return;
    begin = FF_OPEN + 500u + (uint32_t)late; /* in high-speed sync Canon starts 0.5 ms earlier (E0BABB2C) */
    least = FF_OPEN + FF_CLOSING + (uint32_t)late;
    if (exposure > least + FF_SHORTEST)
        lit = exposure > least + FF_LONGEST ? FF_LONGEST : exposure - least;
    message[6] = lit - FF_SHORTEST;
}

/* PhotoOperator task, for every flash. shot: Canon's record of this release; when: start and end of the timer's signal. In us of Canon's clock.
 * The mechanical shutter reports when it closes; without it Canon keeps old times there, and tells the flash those. */
CODE void focus_flash_time(uint8_t *shot, uint64_t when[2])
{
    if (!wanted() || at(at(FB_CTX_SLOT) + FB_CTX_MODE) != FB_ELECTRONIC)
        return;
    uint64_t start = *(const uint64_t *)(const void *)(shot + 0x1f0); /* of the exposure, as planned */
    uint32_t sequence = *(const uint32_t *)(const void *)(shot + FF_SEQUENCE);
    if (sequence != 0xdu && sequence != 0xeu)
        start += FF_LAG; /* a focus stack starts that much later than planned */
    when[0] = start + begin;
    when[1] = when[0] + FF_BURN;
    *(uint64_t *)(void *)(shot + 0x210) = *(uint64_t *)(void *)(shot + 0x218) = start + (uint32_t)((int32_t)(FF_OPEN + lit) + late);
}

/* GUI task, at every refresh of live view. Canon looks at its flash rule only when a setting changes, not when a flash comes or goes: set the shutter mode to what it is. */
CODE void focus_flash_refresh(void)
{
    static uint32_t applied;
    uint32_t on = wanted();
    if (on == applied || focus_bracket_api.lv_state() == FF_MOVIE)
        return;
    applied = on;
    if (((uint32_t (*)(void))FF_GET_SHUTTER)() == 3u)
        ((void (*)(uint32_t))FF_SET_SHUTTER)(3u);
}
