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
#define FF_CLOSING 300u            /* us to spare before the first line closes */
#define FF_SHORTEST 1600u          /* us that Canon's own sum (E0BAB7C4) makes of 0 */
#define FF_LONGEST 8000u           /* us; a V100 at low power is out after some 10 ms whatever it is told */

CODE static uint32_t at(uint32_t address)
{
    return *(const volatile uint32_t *)(uintptr_t)address;
}

CODE static uint32_t chosen(void)
{
    return FB_FLASH_FIELD(__atomic_load_n(&focus_bracket_state.options, __ATOMIC_ACQUIRE));
}

/* P, Tv, Av, M and Fv. C1 to C3 come here as the mode that is saved in them. Bulb and the scene modes are as stock. */
CODE uint32_t focus_flash_on(void)
{
    uint32_t ctx = at(FB_CTX_SLOT), mode = ctx ? at(ctx + 4u) : 0u;
    return chosen() && (mode <= 3u || mode == 0x37u);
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

static uint32_t lit, begin; /* us, of the shot being taken: of light, and from the start of the exposure to that of the timer's window */

/* PhotoOperator task, before every flash. message: +4 the kind of sync, +0x18 how long the flash must burn in us, for Canon the exposure and the
 * run of the curtains (shot+0x228); here as long as all lines of the sensor are open. */
CODE void focus_flash_ready(const uint8_t *shot, uint32_t *message)
{
    lit = FF_SHORTEST;
    begin = FF_OPEN + FF_PULSE - FF_BURN; /* the signal is a pulse at the end of the window */
    if (!chosen() || at(at(FB_CTX_SLOT) + FB_CTX_MODE) != FB_ELECTRONIC || message[1] != FF_HIGH_SPEED)
        return;
    begin = FF_OPEN + 500u; /* in high-speed sync Canon starts 0.5 ms earlier (E0BABB2C) */
    uint32_t exposure = message[6] - *(const uint32_t *)(const void *)(shot + 0x228), least = FF_OPEN + FF_CLOSING;
    if (exposure > least + FF_SHORTEST)
        lit = exposure > least + FF_LONGEST ? FF_LONGEST : exposure - least;
    message[6] = lit - FF_SHORTEST;
}

/* PhotoOperator task, for every flash. shot: Canon's record of this release; when: start and end of the timer's signal. In us of Canon's clock.
 * The mechanical shutter reports when it closes; without it Canon keeps old times there, and tells the flash those. */
CODE void focus_flash_time(uint8_t *shot, uint64_t when[2])
{
    if (!chosen() || at(at(FB_CTX_SLOT) + FB_CTX_MODE) != FB_ELECTRONIC)
        return;
    uint64_t start = *(const uint64_t *)(const void *)(shot + 0x1f0); /* of the exposure */
    when[0] = start + begin;
    when[1] = when[0] + FF_BURN;
    *(uint64_t *)(void *)(shot + 0x210) = *(uint64_t *)(void *)(shot + 0x218) = start + FF_OPEN + lit;
}

/* GUI task, at every refresh of live view. Canon looks at its flash rule only when a setting changes: set the shutter mode to what it is. */
CODE void focus_flash_refresh(void)
{
    static uint32_t applied;
    uint32_t on = chosen() != 0u;
    if (on == applied || focus_bracket_api.lv_state() == FF_MOVIE)
        return;
    applied = on;
    if (((uint32_t (*)(void))FF_GET_SHUTTER)() == 3u)
        ((void (*)(uint32_t))FF_SET_SHUTTER)(3u);
}
