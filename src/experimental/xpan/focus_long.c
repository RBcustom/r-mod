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

/* shootType, stroboType, EttlMeteringType, Tv (1: 1 s or longer), afMode, driveMode, flicker, stillState, specialSequence */
static const uint32_t single[9] DATA = {0u, 0u, 0u, 1u, 0u, 0u, 0u, 0u, 0u};

CODE const uint32_t *focus_long_key(const uint32_t *key)
{
    static uint32_t dark[9]; /* the key without its flash; only this task looks release types up */
    uint32_t mode = at(at(FB_CTX_SLOT) + FB_CTX_MODE);
    if (mode == FB_ELECTRONIC && key[0] == 0u && key[1] != 0u && key[8] == 0u) {
        for (uint32_t i = 0u; i < 9u; ++i)
            dark[i] = i == 1u ? 0u : key[i];
        key = dark;
    }
    return mode == FB_ELECTRONIC && key[0] == 0u && key[1] == 0u && key[3] == 1u && key[8] == 0u && key[5] != 0u && key[5] != 0x10u
               ? single : key;
}
