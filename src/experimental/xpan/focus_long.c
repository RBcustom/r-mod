/* Opt-in --focus-bracket: the release type of electronic exposures of 1 s and longer, and with a flash (see focus_bracket.h, "Long exposures"). */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif

CODE static uint32_t at(uint32_t address)
{
    return *(const volatile uint32_t *)(uintptr_t)address;
}

/* The smooth bursts: looked up with the drive mode of the self-timer that takes several photos, which has the sequence with normal live view between them. */
CODE static uint32_t smooth(const uint32_t *key)
{
    uint32_t drive = key[5];
    return FB_BURST_FIELD(__atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE)) >= FB_BURST_SMOOTH && key[0] == 0u && key[1] == 0u && key[3] == 0u &&
           key[8] == 0u && (drive == 4u || drive == 8u || drive == FB_HIGH_SPEED_PLUS);
}

/* shootType, stroboType, EttlMeteringType, Tv (1: 1 s or longer), afMode, driveMode, flicker, stillState, specialSequence */
static const uint32_t single[9] DATA = {0u, 0u, 0u, 1u, 0u, 0u, 0u, 0u, 0u};

CODE const uint32_t *focus_long_key(const uint32_t *key)
{
    static uint32_t dark[9]; /* the key without its flash; only this task looks release types up */
    uint32_t mode = at(at(FB_CTX_SLOT) + FB_CTX_MODE);
    if (mode == FB_ELECTRONIC && smooth(key)) {
        for (uint32_t i = 0u; i < 9u; ++i)
            dark[i] = i == 5u ? 0x10u : key[i];
        return dark;
    }
    if (mode == FB_ELECTRONIC && key[0] == 0u && key[1] != 0u && key[8] == 0u) {
        for (uint32_t i = 0u; i < 9u; ++i)
            dark[i] = i == 1u ? 0u : key[i];
        key = dark;
    }
    return mode == FB_ELECTRONIC && key[0] == 0u && key[1] == 0u && key[3] == 1u && key[8] == 0u && key[5] != 0u && key[5] != 0x10u
               ? single : key;
}

#define SETTINGS_SLOT 0x0001266cu
#define SETTINGS_TABLE 0x3534u   /* the settings in use */
#define SETTINGS_SHUTTER 0xb98u  /* 3: electronic */
#define SENSOR_GROUPS 0x00126e08u /* six tables of 12 pointers, one for each range of exposure times (E083A434) */
#define GROUP_FAST 9u            /* 1/16000 */

/* The fastest time that can be set. The sensor's own data for it must be there. */
CODE int32_t focus_fast_limit(int32_t limit)
{
    if (limit != FB_TV_CANON || !(__atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE) & FB_FAST) ||
        at(at(at(SETTINGS_SLOT) + SETTINGS_TABLE) + SETTINGS_SHUTTER) != 3u)
        return limit;
    for (uint32_t table = 0u; table < 6u; ++table)
        if (!at(SENSOR_GROUPS + table * 48u + GROUP_FAST * 4u))
            return limit;
    return FB_TV_FAST;
}
