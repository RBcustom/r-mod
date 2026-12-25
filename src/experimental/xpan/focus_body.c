/* Opt-in --focus-bracket: the stabiliser in the camera apart from the one in the lens (see focus_bracket.h, "Stabiliser in the camera").
 *
 * Off with the lens's switch on: only the lens. On with the switch off: only the camera. The lens itself is never told anything new. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#else
#define CODE
#endif
#define MODE_ON 0u
#define MODE_OFF 1u
#define LENS_NEVER 0x56ecu  /* a byte the lens sends; not 0: Canon takes its IS as off whatever the switch says */
#define VIEW 0x57d4u        /* what live view does; 1: Canon turns the stabiliser off, with the same number as the switch does */

CODE uint32_t focus_body(uint32_t mode)
{
    uint32_t choice = FB_BODY_FIELD(__atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE));
    if (choice == 1u)
        return MODE_OFF;
    if (choice == 2u && mode == MODE_OFF && !*(const volatile uint8_t *)LENS_NEVER && *(const volatile uint32_t *)VIEW != 1u)
        return MODE_ON;
    return mode;
}
