/* Opt-in --focus-bracket: what "Auto" (focus_models.c) takes as the subject. With Canon's setting "People" the detection library takes an animal or a vehicle only
 * while the autofocus runs: before that it is no target, so it has no frame on the screen, and there is nothing to switch to. A newer camera has a real "Auto":
 * people and all other subjects are equal, and the place in the picture decides. The rule here is that one, in the terms of this library.
 *
 * The library runs from memory: at power-on Canon copies it there from flash (LIBRARY). The mod runs its own copy of that start, and the first cleaning of the
 * cache comes right after the copy: focus_auto_library then turns 16 instructions into calls of the functions below and of focus_eye.c. All of them are as this firmware has them, or
 * none is touched. Each function goes on as Canon's unless Auto is on and the library's subject is "People". Nothing is written to flash. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define WORD(at) (*(volatile uint32_t *)(uintptr_t)(at))
#define HALF(at) (*(volatile uint16_t *)(uintptr_t)(at))
#define LIBRARY 0x426e8u
#define SETTINGS WORD(0x20f5cu)
#define ELAPSED WORD(0x34320u) /* since the last picture, ms */
/* the settings */
#define MODE 0x1acu
#define PRIORITY 0x1b0u
#define PEOPLE 1u
#define ANIMALS 2u
#define AREA 0x1bcu /* its middle: two half-words */
#define BETTER 0x200u /* ms another one must be the better one */
/* the pictures' data: the target, and what was found */
#define STATE 0x7d40u /* what is followed: 0 to 3, 9 nothing, 1 and B found while searching, 4 a person, C another subject, 6 to 8 by colour and shape, 5, A, D lost or held */
#define PERSON 4u
#define THING 0x631cu
#define THINGS 0x6320u
#define THING_BYTES 0xbcu
#define FAR 0x280u
#define THING_KIND 4u /* 2 to 5: found in the runs with slot 4, 6, 8, 10 */
#define WAITING 0x124u /* the camera puts 0xF0 here while its autofocus does not run, else it is 0 */
#define HOLD 180u      /* ms that Canon keeps a thing which the last pictures were not searched for */
#define HOLD_ROUND 1500u /* longer than a round of LOOKS with its REPEATS, two pictures each; one that is searched for and not there goes at once, as ever */
#define LOOKS 7u
#define REPEATS 4u

typedef uint32_t (*call_1)(uint32_t);
typedef uint32_t (*call_2)(uint32_t, uint32_t);
typedef uint32_t (*call_3)(uint32_t, uint32_t, uint32_t);
typedef uint32_t (*call_4)(uint32_t, uint32_t, uint32_t, uint32_t);
typedef uint32_t (*call_5)(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t);
#define CANON(type, at) ((type)(uintptr_t)((at) | 1u))

CODE static uint32_t automatic(void)
{
    uint32_t settings = SETTINGS;
    return settings && !(settings & 3u) && settings < 0x10000000u && WORD(settings + PRIORITY) == PEOPLE && focus_models_auto();
}

CODE static uint32_t distance(uint32_t x, uint32_t y)
{
    uint32_t far = 0u, area = SETTINGS + AREA;
    return CANON(call_5, 0x68638u)((uint32_t)(uintptr_t)&far, HALF(area), HALF(area + 2u), x, y) ? far : FAR;
}

/* A person, a thing, or both can be the target: a person inside the AF area, else a thing inside it, else the nearer one, the person if they are as near. */
CODE static uint32_t decide(uint32_t person, uint32_t thing, uint32_t request, uint32_t sure)
{
    if (person && thing) {
        uint32_t a = WORD(request + 0xcu), b = WORD(request + 0x10u), a_out = WORD(a + 0x88u), b_out = WORD(b + 0xb4u);
        person = !a_out || (b_out && distance(HALF(a + 0x18u), HALF(a + 0x1au)) <= distance(HALF(b + 0x3cu), HALF(b + 0x3eu)));
    }
    return person ? (sure ? 4u : 1u) : sure ? 0xcu : 0xbu;
}

/* 71704: which state follows? 0 none. */
CODE uint32_t focus_auto_choose(uint32_t request)
{
    if (!automatic())
        return CANON(call_1, 0x7bc92u)(request);
    uint32_t a = CANON(call_1, 0x7b6c0u)(request), b = CANON(call_1, 0x7b790u)(request);
    if (a || b)
        return decide(a, b, request, 1u);
    if (CANON(call_1, 0x7b892u)(request))
        return 6u;
    a = CANON(call_1, 0x7b95cu)(request);
    b = CANON(call_1, 0x7ba16u)(request);
    if (a || b)
        return CANON(call_4, 0x7b632u)(a, b, WORD(request + 4u), WORD(request + 8u));
    a = CANON(call_1, 0x7ba90u)(request);
    b = CANON(call_1, 0x7bb38u)(request);
    return a || b ? decide(a, b, request, 0u) : 0u;
}

/* 7171A: Canon answers for some states at once; with "People" the other subjects are refused here. */
CODE uint32_t focus_auto_refused(uint32_t out, uint32_t state, uint32_t data, uint32_t thing, uint32_t priority)
{
    if (!automatic())
        return CANON(call_5, 0x71b8au)(out, state, data, thing, priority);
    WORD(out) = 0u;
    return 0u;
}

/* May the target go from one to another now? A thing takes over only after it was the better one for some time; a person at once. */
CODE static uint32_t better(uint32_t now, uint32_t now_state, uint32_t thing, uint32_t settings)
{
    return thing && (!now || (now != thing && (WORD(now + now_state) == 2u || WORD(thing + 0x10u) >= WORD(settings + BETTER))));
}

/* 7173A: may this state follow the one there is? */
CODE uint32_t focus_auto_allowed(uint32_t state, uint32_t data, uint32_t person, uint32_t thing, uint32_t settings)
{
    if (!automatic())
        return CANON(call_5, 0x71af2u)(state, data, person, thing, settings);
    uint32_t now = WORD(data + STATE), mode = WORD(settings + MODE), one = 1u << state;
    if (!now)
        return 1u;
    if (!mode || state > 0xcu)
        return 0u;
    const uint32_t sure = 1u << 4 | 1u << 0xc, looks = 1u << 7 | 1u << 8, any = sure | 1u << 6 | looks;
    if (now <= 3u || now == 9u || now == 0xbu) {
        if (state == 1u && (now == 1u || now == 0xbu))
            return now == 1u ? CANON(call_2, 0x71ad0u)(data, person) : 1u;
        if (state == 0xbu)
            return now == 0xbu && CANON(call_2, 0x71adeu)(data, thing);
        return !!(one & any);
    }
    if (now >= 6u && now <= 8u) {
        if (one & sure)
            return 1u;
        if (mode == 1u)
            return 0u;
        if (now == 6u ? state == 6u : one & looks)
            return CANON(call_2, 0x71ab0u)(data, settings);
        return now != 6u && state == 6u;
    }
    if (mode == 1u)
        return 0u;
    if (now == 4u)
        return state == 4u ? CANON(call_3, 0x712b0u)(data, person, settings) : state == 0xcu && better(WORD(data + PERSON), 0x48u, thing, settings);
    if (now == 0xcu)
        return state == 4u ? person && person != WORD(data + PERSON) : state == 0xcu && better(WORD(data + THING), 0x28u, thing, settings);
    return 0u;
}

/* 719B4: is it lost for so long that nothing is followed? For another subject Canon looks only with that subject in the menu. */
CODE uint32_t focus_auto_lost(uint32_t data, uint32_t time, uint32_t priority)
{
    if (automatic() && WORD(data + STATE) - 0xbu <= 2u)
        priority = ANIMALS;
    return CANON(call_3, 0x71cdau)(data, time, priority);
}

/* 5BFC8: with "People", are other subjects left out when the target is looked for again? */
CODE uint32_t focus_auto_people_only(uint32_t state)
{
    return automatic() ? 0u : CANON(call_1, 0x5dfd0u)(state);
}

/* 5CA2C and 5B28C, where Canon's code takes the target back if the subject is "People" or none: 4 is neither. */
CODE uint32_t focus_auto_priority(uint32_t priority)
{
    return priority == PEOPLE && automatic() ? 4u : priority;
}

/* 5C5D8: for how long has each been better than the target? Canon compares people with people and things with things; here also things with the person. */
CODE void focus_auto_count(uint32_t data)
{
    (void)CANON(call_1, 0x5dfe4u)(data);
    uint32_t person = WORD(data + PERSON);
    if (!person || WORD(data + THING) || !automatic())
        return;
    uint32_t area = SETTINGS + AREA, most = WORD(SETTINGS + BETTER), time = ELAPSED, count = HALF(data + THINGS), x = HALF(person + 0x18u), y = HALF(person + 0x1au);
    uint32_t inside = CANON(call_3, 0x6b210u)(x, y, area), thing = data + THINGS + 4u;
    if (count & 0x8000u)
        return;
    for (uint32_t i = 0u; i < count; ++i, thing += THING_BYTES) {
        if (!HALF(thing + 0x1eu) || !HALF(thing + 0x20u))
            continue;
        uint32_t its_x = HALF(thing + 0x3cu), its_y = HALF(thing + 0x3eu), its_inside = CANON(call_3, 0x6b210u)(its_x, its_y, area), was = WORD(thing + 0x10u);
        uint32_t good = inside ? 0u : its_inside || distance(x, y) > distance(its_x, its_y);
        if (!good)
            WORD(thing + 0x10u) = was > time ? was - time : 0u;
        else if (was < most && (WORD(thing + 0x28u) | 2u) == 3u)
            WORD(thing + 0x10u) = was + time;
    }
}

/* Auto, and the autofocus does not run. */
CODE static uint32_t searching(void)
{
    return automatic() && WORD(SETTINGS + WAITING) == 0xf0u;
}

static const uint8_t looks[LOOKS] DATA = {4u, 6u, 8u, 10u, 6u, 8u, 10u}; /* slots; those from 6 have two models in turn (focus_models.c) */
static uint32_t row[6], own_row, look, again; /* the detection's task only */

/* 4DA7C: which slots run in this picture? Canon's row has two pictures of three runs. As soon as Canon follows something with "People" both are the same: that kind
 * and people, nothing else, so a wrong find stays for good. The newer camera goes on to look for all other kinds until the autofocus runs. So here: in every
 * second picture the run in the middle (people, or a person's second model) is one of the others, in turn. A kind with a new find that Canon does not trust yet has
 * a few more runs at once, REPEATS in a round. state: 1 a person is followed, 2 to 5 another kind; place: 3 x picture + run.
 * shortcut: the other model of the followed slot has no turn, its finds would be taken for that slot's; needs a class of its own in the library. */
CODE uint32_t focus_auto_runs(uint32_t canon, uint32_t state, uint32_t place, uint32_t data)
{
    if (place < 3u)
        own_row = 0u;
    if (place == 3u) {
        own_row = state - 1u < 5u && searching();
        if (own_row) {
            uint32_t followed = state == 1u ? 0u : 2u * state, slot = 0u, count = HALF(data + THINGS), thing = data + THINGS + 4u;
            for (uint32_t i = 0u; again < REPEATS && i < count && i < 35u && !slot; ++i, thing += THING_BYTES)
                if (HALF(thing + 0x1eu) && !HALF(thing + 0x20u) && WORD(thing + THING_KIND) - 2u < 4u && 2u * WORD(thing + THING_KIND) != followed)
                    slot = 2u * WORD(thing + THING_KIND);
            again += !!slot;
            while (!slot) {
                if (++look >= LOOKS)
                    look = again = 0u;
                slot = looks[look] != followed ? looks[look] : 0u;
            }
            for (uint32_t i = 0u; i < 6u; ++i)
                row[i] = i == 4u ? slot : WORD(canon + 4u * i);
        }
    }
    uint32_t tracker = focus_tracker_row(canon, state, place);
    return own_row ? (uint32_t)(uintptr_t)row : tracker ? tracker : canon;
}

/* 6D206: for how long is a thing kept that the pictures were not searched for? */
CODE uint32_t focus_auto_hold(void)
{
    return searching() ? HOLD_ROUND : HOLD;
}

/* E0986D8C: the frame on the screen before the autofocus runs. Canon draws it round an animal or a vehicle only with that very subject in the menu; the newer
 * camera has "or Auto" there in both places. Is it Auto? */
CODE uint32_t focus_auto_frame(uint32_t tracker)
{
    return WORD(tracker + 0x68u) == PEOPLE && focus_models_auto();
}

/* E05EA196: the subjects the arrows go to, copied from one list of the camera's face tracking to another; gives how many. With "People" only people. ~0: as Canon. */
CODE uint32_t focus_auto_arrows(uint32_t tracker, uint32_t to, uint32_t from)
{
    if (!focus_auto_frame(tracker))
        return ~0u;
    uint32_t count = 0u;
    for (uint32_t i = 0u; i < HALF(from); ++i) {
        uint32_t record = from + 4u + 0x68u * i, into = to + 4u + 0x68u * count;
        if (WORD(record + 4u) - 1u > 4u)
            continue;
        for (uint32_t at = 0u; at < 0x68u; at += 4u)
            WORD(into + at) = WORD(record + at);
        ++count;
    }
    return count;
}

/* Instructions of four bytes, on addresses that need not be a multiple of four: their half-words. */
static const struct { uint32_t at; uint16_t was[2]; void (*to)(void); } calls[19] DATA = {
    {0x71704u, {0xf00au, 0xfac5u}, (void (*)(void))focus_auto_choose}, {0x7171au, {0xf000u, 0xfa36u}, (void (*)(void))focus_auto_refused}, {0x7173au, {0xf000u, 0xf9dau}, (void (*)(void))focus_auto_allowed},
    {0x719b4u, {0xf000u, 0xf991u}, (void (*)(void))focus_auto_lost}, {0x5c5d8u, {0xf001u, 0xfd04u}, (void (*)(void))focus_auto_count}, {0x5bfc8u, {0xf002u, 0xf802u}, (void (*)(void))focus_auto_people_only},
    {0x5ca2cu, {0xf8dcu, 0x01b0u}, (void (*)(void))focus_auto_taken_1_entry}, {0x5b28cu, {0xf8d9u, 0x11b0u}, (void (*)(void))focus_auto_taken_2_entry},
    {0x4da7cu, {0xf852u, 0x0020u}, (void (*)(void))focus_auto_runs_entry}, {0x6d206u, {0xf04fu, 0x07b4u}, (void (*)(void))focus_auto_hold_entry},
    {0x4775au, {0xf006u, 0xfad0u}, (void (*)(void))focus_tracker_plan},
    {0x48684u, {0x6fe0u, 0x6d80u}, focus_tracker_follow_entry}, {0x4ae00u, {0xf013u, 0xff08u}, focus_tracker_colour_entry},
    /* focus_eye.c */
    {0x79472u, {0xf7ffu, 0xfcdbu}, (void (*)(void))focus_eye_person}, {0x7908eu, {0xf7ffu, 0xfecdu}, focus_eye_target_entry}, {0x79548u, {0xf8d0u, 0x11e4u}, focus_eye_late_entry},
    {0x6e01au, {0xf8d5u, 0x0d40u}, focus_eye_followed_entry}, {0x6dc90u, {0xf8d4u, 0x2d64u}, focus_eye_found_entry}, {0x6dd54u, {0xf7ffu, 0xfedau}, focus_eye_first_entry}};

/* The camera is starting, on one processor and without tasks: Canon's start has copied something and cleans the cache for it. The cleaning follows this. */
CODE void focus_auto_library(uint32_t address)
{
    if (address != LIBRARY)
        return;
    for (uint32_t i = 0u; i < sizeof calls / sizeof *calls; ++i)
        if (HALF(calls[i].at) != calls[i].was[0] || HALF(calls[i].at + 2u) != calls[i].was[1])
            return;
    for (uint32_t i = 0u; i < sizeof calls / sizeof *calls; ++i) {
        uint32_t far = ((uint32_t)(uintptr_t)calls[i].to & ~1u) - (calls[i].at + 4u), sign = far >> 24 & 1u;
        HALF(calls[i].at) = (uint16_t)(0xf000u | sign << 10 | (far >> 12 & 0x3ffu));
        HALF(calls[i].at + 2u) = (uint16_t)(0xd000u | (~(far >> 23 ^ sign) & 1u) << 13 | (~(far >> 22 ^ sign) & 1u) << 11 | (far >> 1 & 0x7ffu));
    }
}
