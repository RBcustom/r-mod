/* Opt-in --focus-bracket: one star on the first photo of a focus stack and the frames of a High-resolution shot (see focus_bracket.h, "Star"). Canon's file writing tasks. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
/* Canon's record of a shot, as E07FD87C returns it. The two words E06997EC gets for the "[GRID] FocusShift, Burst" number of the maker note. */
#define SHOT_STACK 0x1c9cu  /* 1: focus bracketing */
#define SHOT_NUMBER 0x830u  /* in front of the record: 1 for the first photo after the button was pressed */
static const char tag[] DATA = "<xmp:Rating>0<";
#define TAG_BYTES (sizeof(tag) - 1u)

CODE uint32_t focus_star(const uint8_t *shot)
{
    return __atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE) & FB_STAR && shot &&
           *(const volatile uint32_t *)(shot + SHOT_STACK) == 1u && *(const volatile uint32_t *)(shot - SHOT_NUMBER) == 1u;
}

/* The record's copy of setting 800000E1, from the start of the job as E07F8EFC gets it. */
#define JOB_HIGH_RES 0x10e4u /* 1: on */
#define JOB_SAVE 0x10e8u     /* 1: only the merged photo; 0: all */

CODE void focus_frames(volatile uint8_t *job)
{
    volatile uint32_t *save = (volatile uint32_t *)(job + JOB_SAVE);
    if (__atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE) >> FB_FRAMES_SHIFT & 3u && *(volatile uint32_t *)(job + JOB_HIGH_RES) == 1u && *save == 1u)
        *save = 0u;
}

/* What the setting for a card gets while High-resolution is on. */
CODE uint32_t focus_frames_format(void)
{
    return FB_FRAMES_FIELD(__atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE)) == 2u ? 7u : 1u;
}

#define JOB_STEPS 0x4u
#define JOB_COUNT 0xcu
#define JOB_UNSAVED 0x12cu /* 1: no file, no place on the card and no file number */
#define JOB_KIND 0x1d4cu
#define KIND_HIGH_RES (1u << 28)

/* Last step. Canon's end of the job unlocks the camera only if no other job is left at that moment, which a merge of eight seconds always finds; this one is
 * over at once. So that call is left out and the same request (4) sent here, always and once. The frames are on the card: the first step waited for them. */
CODE static uint32_t merge_end(uint32_t *handle, uint32_t id)
{
    *(volatile uint32_t *)(handle[1] + 0x3b0u + JOB_KIND) &= ~KIND_HIGH_RES;
    uint32_t error = ((uint32_t (*)(uint32_t *, uint32_t))0xe01033cbu)(handle, id);
    ((void (*)(uint32_t, uint32_t, uint32_t))0xe010e081u)(0u, 0u, 4u);
    return error;
}

static uint32_t (*const merge_steps[])(uint32_t *, uint32_t) DATA = {(uint32_t (*)(uint32_t *, uint32_t))0xe011ecc9u, (uint32_t (*)(uint32_t *, uint32_t))0xe07faac1u, merge_end};

/* Canon has made the job that merges the frames and given it its steps. */
CODE void focus_merge(volatile uint8_t *job)
{
    uint32_t extras = __atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE);
    if (!(extras & FB_NO_MERGE) || !FB_FRAMES_FIELD(extras) || *(volatile uint32_t *)(job + JOB_HIGH_RES) != 1u)
        return;
    *(volatile uint32_t *)(job + JOB_STEPS) = (uint32_t)(uintptr_t)merge_steps;
    *(volatile uint32_t *)(job + JOB_COUNT) = sizeof(merge_steps) / sizeof(merge_steps[0]);
    *(volatile uint32_t *)(job + JOB_UNSAVED) = 1u;
}

/* Canon has just written the text for a new RAW, always with rating 0. */
CODE void focus_star_raw(volatile uint8_t *text, uint32_t bytes, const uint8_t *shot)
{
    if (!focus_star(shot))
        return;
    for (uint32_t at = 0u; at + TAG_BYTES <= bytes; ++at) {
        uint32_t i = 0u;
        while (i < TAG_BYTES && text[at + i] == (uint8_t)tag[i])
            ++i;
        if (i == TAG_BYTES) {
            text[at + TAG_BYTES - 2u] = '1';
            return;
        }
    }
}
