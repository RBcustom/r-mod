/* Opt-in --focus-bracket: "Eye detection" with Disable, Auto, Right eye, Left eye in Canon's own line, as on newer cameras. Canon's detection finds both eyes of a
 * person or an animal and tells the subject's right eye from the left one; here only which of the two it uses is decided, by the newer camera's rule: the chosen
 * one if it is there, else the other. The library runs from memory: focus_auto.c turns its instructions into calls of the first six functions. With Auto they do
 * what Canon does. Canon's property only ever gets on or off. */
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
#define MORE __atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE)
#define SETTINGS WORD(0x20f5cu)
#define EYES 0x1b4u /* eye detection is on */
#define CANON(type, at) ((type)(uintptr_t)((at) | 1u))
typedef uint32_t (*call_1)(uint32_t);
typedef uint32_t (*call_3)(uint32_t, uint32_t, uint32_t);
typedef uint32_t (*call_4)(uint32_t, uint32_t, uint32_t, uint32_t);
/* a person */
#define WANTED 0x2d0u /* the eye to use: 1 the right one, 2 the left one, 3 not known which */
#define TURNED 0x29cu
/* a thing */
#define FACE 0x44u    /* 1: its face is found */
#define EYE_1 0x7cu   /* 0x1C bytes each, the first one is used */
#define EYE_2 0x98u
#define EYE_BYTES 0x1cu
#define PLACE 0x14u   /* of an eye: two half-words */
#define HELD 0xdu     /* the state of a subject that is held (focus_auto.c, STATE) */
enum { AS_CANON, KEEP, SWAP };

static uint32_t given; /* the detection's task only: an eye was chosen since power-on */

/* 0 Auto, 1 the subject's right eye, 2 its left eye */
CODE static uint32_t choice(void)
{
    uint32_t settings = SETTINGS;
    return settings && !(settings & 3u) && settings < 0x10000000u && WORD(settings + EYES) == 1u ? FB_SIDE_FIELD(MORE) : 0u;
}

/* 79472: which eye of a person is used, while none is held. */
CODE void focus_eye_person(uint32_t person)
{
    uint32_t eye = choice();
    if (eye || given)
        WORD(person + WANTED) = eye;
    if (!eye) {
        (void)CANON(call_1, 0x78e2cu)(person);
        return;
    }
    given = 1u;
    if (WORD(person + TURNED) == 1u)
        (void)CANON(call_3, 0x78fa2u)(person, WORD(person + 0x2a0u), WORD(person + 0x2a4u));
    (void)CANON(call_1, 0x78e94u)(person);
}

/* 7908E: a person becomes the target, by itself. 1: done, and the wish stays although the other eye may be in use. */
CODE uint32_t focus_eye_target(uint32_t person)
{
    uint32_t eye = choice();
    if (!eye) {
        (void)CANON(call_1, 0x78e2cu)(person);
        return 0u;
    }
    given = 1u;
    WORD(person + WANTED) = eye;
    (void)CANON(call_1, 0x78e94u)(person);
    return 1u;
}

/* 79548: how Canon goes on when an eye was not seen for a while: 3 is "no change to the other one". */
CODE uint32_t focus_eye_late(uint32_t way)
{
    return choice() ? 3u : way;
}

CODE static uint32_t apart(uint32_t a, uint32_t b)
{
    return a > b ? a - b : b - a;
}

/* Which eye is the one at a, if b is the other? By how the camera is held. 0: not known. clear: they are side by side, not one above the other. */
CODE static uint32_t side(uint32_t a, uint32_t b, uint32_t *clear)
{
    uint32_t held = CANON(call_1, 0x52f60u)(0u), ax = HALF(a), ay = HALF(a + 2u), bx = HALF(b), by = HALF(b + 2u), x = apart(ax, bx), y = apart(ay, by);
    if (held > 3u)
        return 0u;
    *clear = held == 0u || held == 3u ? x > y : y > x;
    return held == 0u ? (ax >= bx ? 1u : 2u) : held == 1u ? (ay < by ? 1u : 2u) : held == 2u ? (ay >= by ? 1u : 2u) : ax < bx ? 1u : 2u;
}

/* 6E01A: a thing that is followed has both eyes. The state for Canon's next test; HELD: they stay as they are now. */
CODE uint32_t focus_eye_followed(uint32_t thing, uint32_t state)
{
    uint32_t eye = choice(), clear = 0u;
    if (!eye || state == HELD)
        return state;
    uint32_t is = side(thing + EYE_1 + PLACE, thing + EYE_2 + PLACE, &clear);
    if (!is)
        return state;
    if (clear && is != eye)
        for (uint32_t i = 0u; i < EYE_BYTES; i += 4u) {
            uint32_t one = WORD(thing + EYE_1 + i);
            WORD(thing + EYE_1 + i) = WORD(thing + EYE_2 + i);
            WORD(thing + EYE_2 + i) = one;
        }
    return HELD;
}

/* 6DC90 and 6DD54: two eyes of a thing are found for the first time, at a and b; is a to be the first? */
CODE uint32_t focus_eye_found(uint32_t thing, uint32_t a, uint32_t b)
{
    uint32_t eye = choice(), clear = 0u, is;
    if (!eye || WORD(thing + FACE) != 1u || !(is = side(a, b, &clear)))
        return AS_CANON;
    return is == eye ? KEEP : SWAP;
}

/* Canon's line "Eye detection" (0xCF) in the menu, with four values in place of two. GUI task. */
#define LINE FB_EYE_LINE
#define FE_GET 0xe07d8573u
#define FE_SET 0xe07d855du
#define FE_METHOD 0xe07d8533u /* the AF method; 2 Face+Tracking */
#define FE_SHOW 0xe05d3837u   /* (window, item, on) */
#define FE_SET_VALUE 0xe07c338du
#define FE_CHANGED 0xe09f3ca5u
static const uint32_t values[24] DATA = { /* as Canon's for a line with four values (E1D008D8); on and off as E1D00A08 */
    0x1e2100u, 4u, 0u, 0x40001u, 0x1d3100u, 4u, 0u, 0x40001u, 0x11c7d00u, 0x11u, 0u, 0x40006u, 0x11c7d01u, FB_TEXT_AUTO, 0u, 0x40006u,
    0x11c7d02u, FB_TEXT_RIGHT, 0u, 0x40006u, 0x11c7d03u, FB_TEXT_LEFT, 0u, 0x40006u};
static const uint32_t look[6] DATA = {LINE, 7u, 0xe1d00378u, 13u, (uint32_t)(uintptr_t)values, 6u};

CODE uint32_t focus_eye_look(uint32_t *to)
{
    volatile uint32_t *out = to; /* volatile: no memcpy is linked */
    for (uint32_t i = 0u; i < 6u; ++i)
        out[i] = look[i];
    return 1u;
}

CODE void focus_eye_show(uint32_t window, uint32_t item)
{
    uint32_t on = ((uint32_t (*)(void))FE_GET)(), eye = FB_SIDE_FIELD(MORE);
    ((void (*)(uint32_t, uint32_t, uint32_t))FE_SHOW)(window, item, on);
    if (on != 1u || !eye)
        return;
    ((void (*)(uint32_t, uint32_t, uint32_t))FE_SET_VALUE)(window, item, 1u + eye);
    ((void (*)(uint32_t, uint32_t, uint32_t))FE_CHANGED)(window, LINE, 1u);
}

CODE void focus_eye_choose(uint32_t value)
{
    if (value > 3u)
        return;
    __atomic_store_n(&focus_bracket_state.more, (MORE & ~FB_SIDE_BITS(3u)) | FB_SIDE_BITS(value > 1u ? value - 1u : 0u), __ATOMIC_RELEASE);
    ((void (*)(uint32_t))FE_SET)(value != 0u);
}

/* E0B5C6D2: is the line grey? Canon: with every AF method but Face+Tracking. Whole area tracking follows eyes from any AF area. */
CODE uint32_t focus_eye_blocked(void)
{
    return ((uint32_t (*)(void))FE_METHOD)() != 2u && !(MORE & FB_TRACK);
}
