/* Opt-in --focus-bracket: a focus stack between two points, A and B (see focus_bracket.h, "A to B").
 *
 * The lens counts its focus motor's steps. Canon's E0A2D860 asks it for that count, in the unit of the stack's own moves. Canon starts the count
 * anew after each One-Shot AF, so what it was then is added up here. It also starts anew when the lens gets power, and zooming changes what it means. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define GET(field) __atomic_load_n(&focus_bracket_state.field, __ATOMIC_ACQUIRE)
#define PUT(field, value) __atomic_store_n(&focus_bracket_state.field, value, __ATOMIC_RELEASE)
#define READ_POSITION ((uint32_t (*)(int32_t *, uint32_t *))0xe0a2d861u) /* position, when; 0: read. Waits for the lens without an end */
#define CANON_POSITION ((void (*)(int32_t *, uint32_t *))0xe0a2d821u) /* the last one Canon's autofocus has, without asking the lens */
#define MAX_PULSES ((int32_t (*)(void))0xe0a9eb83u) /* the longest move this lens takes, as Canon limits its own (E0A2D17C) */
#define SLEEP_MS ((void (*)(uint32_t))FB_SLEEP_MS)

CODE static uint32_t divide(uint32_t a, uint32_t b) /* b above 0; no division is linked */
{
    uint32_t q = 0u;
    for (uint32_t i = 32u; i--;)
        if (a >> i >= b) {
            a -= b << i;
            q |= 1u << i;
        }
    return q;
}

#if FB_LOG
/* shortcut: for tests in the camera, kept in R5FPS.CFG; to be taken out when stacks from A to B and the next face in Servo are proven. */
CODE void focus_note(uint32_t kind, int32_t value)
{
    uint32_t at = __atomic_fetch_add(&focus_bracket_state.noted, 1u, __ATOMIC_ACQ_REL);
    PUT(notes[at % FB_NOTES], kind << 28 | ((uint32_t)value & 0x0fffffffu));
}
#endif

/* Canon clears "the lens has answered" only after its wait for it, so the first answer can be the one to an earlier question. */
CODE static uint32_t read_position(int32_t *position)
{
    uint32_t when = 0u;
    (void)READ_POSITION(position, &when);
    return READ_POSITION(position, &when) == 0u;
}

CODE void focus_far_restart(void)
{
    if (!GET(far_set))
        return;
    int32_t position = 0;
    if (!read_position(&position)) {
        PUT(far_set, 0u); /* A cannot be found again */
        return;
    }
    PUT(base, GET(base) + position);
    focus_note(FB_NOTE_RESTART, position);
}

CODE void focus_lens_step(void)
{
    uint32_t later = GET(later), end = later && (int32_t)(GET(ticks) - later) >= 0;
    if (end)
        PUT(later, 0u);
    if (!GET(lens_ask) && !end)
        return;
    int32_t position = 0;
    uint32_t good = read_position(&position);
    position += GET(base);
    focus_note(end ? FB_NOTE_END : FB_NOTE_READ, good ? position : FB_NOTE_NONE);
    PUT(lens_position, position);
    PUT(lens_good, good);
    PUT(lens_ask, 0u);
}

CODE uint32_t focus_lens_position(int32_t *position)
{
    PUT(lens_good, 0u);
    PUT(lens_ask, 1u);
    for (uint32_t i = 0u; i < 40u && GET(lens_ask); ++i)
        SLEEP_MS(10u);
    *position = GET(lens_position);
    return !GET(lens_ask) && GET(lens_good);
}

CODE void focus_far_choose(void)
{
    PUT(extras, GET(extras) ^ FB_A_TO_B);
    PUT(far_set, 0u);
}

CODE void focus_far_mark(void)
{
    int32_t position;
    uint32_t good = focus_lens_position(&position);
    PUT(far, position);
    PUT(far_set, good);
}

CODE uint32_t focus_far_shots(uint32_t canon)
{
    int32_t position = 0;
    uint32_t on = GET(far_set) && focus_lens_position(&position); /* the lens is where the first photo is taken */
    if (on) {
        int32_t way = GET(far) - position, known = 0;
        uint32_t when = 0u, pulses = divide((uint32_t)(way < 0 ? -way : way), 10u);
        PUT(left, way < 0 ? -(int32_t)pulses : (int32_t)pulses);
        PUT(moves, 0u);
        PUT(steps, canon != FB_SHOTS_HOLD ? canon - 1u : 0u);
        CANON_POSITION(&known, &when);
        focus_note(FB_NOTE_SHOTS, (int32_t)canon);
        focus_note(FB_NOTE_FAR, GET(far));
        focus_note(FB_NOTE_CANON, known);
    }
    PUT(goal_set, on);
    return canon;
}

CODE uint32_t focus_far_reached(void)
{
    if (!GET(goal_set))
        return 2u;
    /* Canon asks this twice for each photo, and has ordered the step after that photo already: so its own count, which is one ahead. */
    uint32_t taken = *(const volatile uint32_t *)(*(const uint8_t *const volatile *)(uintptr_t)FB_CTX_SLOT + FB_CTX_TAKEN) - 1u;
    focus_note(FB_NOTE_FRAME, (int32_t)taken);
    return !GET(left) && taken > GET(moves); /* the photo after the last step is taken */
}

/* The move before the first photo has the width 0 in Canon's camera; with the user's own, Canon works out one step and focus_far_pulses gets it. */
CODE uint32_t focus_far_width(uint32_t width)
{
    uint32_t back = GET(front) && !((GET(extras) & FB_A_TO_B) && GET(far_set)); /* from A to B the user has chosen both ends */
    PUT(pull, back);
    return back ? width : 0u;
}

CODE const char *focus_front_name(void)
{
    static const char names[FB_FRONTS][12] DATA = {"Disable", "1 step", "2 steps", "3 steps", "4 steps", "5 steps", "6 steps", "7 steps", "8 steps", "9 steps", "10 steps"};
    return names[GET(front)];
}

/* Canon's E0A2D17C makes a move from two positions: (where to - where from) / 10. So a move above 0 raises the position. */
CODE int32_t focus_far_pulses(int32_t pulses, uint32_t width)
{
    if (__atomic_exchange_n(&focus_bracket_state.pull, 0u, __ATOMIC_ACQ_REL)) { /* nearer: Canon's stacks go away from the camera, upwards */
        int32_t most = MAX_PULSES(), all = (pulses < 0 ? -pulses : pulses) * (int32_t)GET(front);
        return all > most ? -most : -all;
    }
    if (!GET(goal_set) || !width)
        return pulses;
    if (!GET(left)) /* A is reached; Canon asks for a step after the last photo too */
        return 0;
    int32_t left = GET(left), most = MAX_PULSES(), size = pulses < 0 ? -pulses : pulses, away = left < 0 ? -left : left;
    uint32_t steps = GET(steps);
    PUT(moves, GET(moves) + 1u);
    if (steps) { /* equal parts of the way: worked out from the start, nothing is asked of the lens on the way */
        size = (int32_t)divide((uint32_t)away, steps);
        PUT(steps, steps > 1u ? steps - 1u : 1u);
    }
    size = size < 1 ? 1 : size > most ? most : size;
    if (away < size || 4 * (int64_t)(away - size) <= size) /* the last one lands on A, also when less than a quarter of a step would be left */
        size = away < most ? away : most;
    focus_note(FB_NOTE_MOVE, left < 0 ? -size : size);
    PUT(left, left < 0 ? left + size : left - size);
#if FB_LOG
    if (away == size)
        PUT(later, (GET(ticks) + 100u) | 1u); /* 2 s */
#endif
    return left < 0 ? -size : size;
}
