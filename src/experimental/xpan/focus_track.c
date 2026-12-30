/* Opt-in --focus-bracket: whole area tracking Servo AF, with its line in Canon's AF menu (see focus_bracket.h, "Whole area tracking"). */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define WORD(address) (*(volatile uint32_t *)(uintptr_t)(address))
#define HALF(address) (*(volatile uint16_t *)(uintptr_t)(address))
#define BYTE(address) (*(volatile uint8_t *)(uintptr_t)(address))
#define MORE __atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE)

/* Canon's camera conductor. */
#define FT_THEN 0x12694u      /* what runs once everything has taken the changed settings: a function, 0 none */
#define FT_CONDUCTOR 0x12698u /* pointer: its data */
#define FT_LISTS 0x12678u     /* pointer: per setting a list of the buttons that hold another value now; the last one counts */
#define METHOD_LIST 0xa04u
#define FT_PUSH 0xe0365691u     /* (list, who) */
#define FT_REMOVE 0xe0365517u   /* (list, who): nothing if it is not in there */
#define FT_WHO 0xe03653d5u      /* () the last one for the AF method, 0 none */
#define FT_RESOLVE 0xe034488fu  /* (the AF method, bytes, 0): works out the one that counts now, and notes a change */
#define FT_TEMPORARY 0xe03448dbu /* (its word, bytes, 0): notes that it is only for now */
#define FT_BUTTON_ACTIVE 0xe0365501u /* (1): a button changes the AF; only sent while no list has one */
#define FT_APPLY 0xe02fbe11u    /* () hands the noted changes to everything, then FT_THEN */
#define FT_AF_START 0xe06db36bu /* (&1, bytes, 0) */
#define FT_AF_STOP 0xe06db3bdu
#define FT_FULL_AUTO 0xe07465d9u /* (shooting mode) */
#define FT_IN_MOVIE 0xe0746687u /* (the conductor's data) */
#define US 6u /* a number Canon leaves free in the lists: it uses 1 to 4 and 7, and has places for 0 to 7 */
#define SETTINGS 0x3534u /* pointer, in the conductor's data */
#define SHOOTING 0x9ecu
#define PHOTO_LIVE_VIEW 3u
#define TEMPORARY 0x864u
#define ASKED 0xa6cu /* why there is AF now: a bit for each button */
#define MODE 8u      /* the rest: in the settings */
#define BACK_BUTTON_METHOD 0x168u /* AF-ON (function 10) with its own AF method; NO_METHOD: without */
#define OTHER_BUTTON_METHOD 0x180u /* the same for function 9 */
#define NO_METHOD 0xffffu
#define METHOD 0x53cu
#define OPERATION 0x550u /* bytes: AF operation as it is now, and as chosen */
#define SERVO 1u
#define WHOLE_AREA 2u /* Canon's Face+Tracking */
#define ALL_OF_IT 9u  /* its variant without frames */
#define FUNCTION_BACK 10u
#define BACK_BIT 8u
#define OTHER_BIT 4u
#define HALF_PRESS_BIT 2u
#define USERS_METHOD 0x30b0u /* in the conductor's data: the AF method the user chose, kept while a button has another one */
#define THREE_MORE 0x70u  /* 0x10, 0x20, 0x40: the AF point, DOF preview and lens AF stop buttons; they have no details of their own */
#define HELD_BITS (HALF_PRESS_BIT | OTHER_BIT | BACK_BIT | THREE_MORE) /* every button Canon allows "Metering and AF start" on; the rest (touch) stays Canon's */

CODE static uint32_t ours(void)
{
    return WORD(FT_LISTS) && ((uint32_t (*)(void))FT_WHO)() == US;
}

static uint32_t underway; /* Servo has begun to follow in this press: its next start is Canon going on, after a photo for instance */
static uint32_t followed; /* the tracker follows for us */
static uint32_t making; /* our number goes into the list right now; AF-ON's bit comes only after that */

CODE static uint32_t conductor(void)
{
    return WORD(FT_CONDUCTOR);
}

/* Conductor's task, as all of it down to focus_track_stopped. Does this AF start have to become one that follows? Only Servo, only photos in live view. */
CODE static uint32_t wanted(void)
{
    uint32_t data = conductor(), settings = WORD(data + SETTINGS), method = WORD(settings + METHOD);
    return MORE & FB_TRACK && WORD(data + SHOOTING) == PHOTO_LIVE_VIEW && !((uint32_t (*)(uint32_t))FT_IN_MOVIE)(data) &&
           BYTE(settings + OPERATION) == SERVO && BYTE(settings + OPERATION + 1u) == SERVO &&
           !((uint32_t (*)(uint32_t))FT_FULL_AUTO)(WORD(settings + MODE)) && method != WHOLE_AREA && method != ALL_OF_IT &&
           !((uint32_t (*)(void))FT_WHO)();
}

/* As Canon's own E0366B64 and E0366B9C for an AF-ON button with an AF method of its own. */
CODE static void change(uint32_t how)
{
    uint32_t data = conductor();
    making = how == FT_PUSH;
    ((void (*)(uint32_t, uint32_t))how)(WORD(FT_LISTS) + METHOD_LIST, US);
    ((void (*)(uint32_t, uint32_t, uint32_t))FT_RESOLVE)(WORD(data + SETTINGS) + METHOD, 12u, 0u);
    making = 0u;
    ((void (*)(uint32_t, uint32_t, uint32_t))FT_TEMPORARY)(data + TEMPORARY, 4u, 0u);
}

/* Canon takes a button with its own method out of the list and asks for the one that counts now: ours only if one of its buttons is still held. */
CODE uint32_t focus_track_method(uint32_t mode)
{
    if (ours() && !making && !(WORD(conductor() + ASKED) & HELD_BITS))
        ((void (*)(uint32_t, uint32_t))FT_REMOVE)(WORD(FT_LISTS) + METHOD_LIST, US);
    if (!((uint32_t (*)(void))FT_WHO)())
        __atomic_store_n(&underway, 0u, __ATOMIC_RELEASE);
    return ours() || ((uint32_t (*)(uint32_t))FT_FULL_AUTO)(mode);
}

CODE static void start(void)
{
    uint32_t one = 1u;
    if (WORD(conductor() + ASKED))
        ((void (*)(const uint32_t *, uint32_t, uint32_t))FT_AF_START)(&one, 4u, 0u);
}

CODE uint32_t focus_track_start(uint32_t forced)
{
    if (forced || WORD(FT_THEN) || !(WORD(conductor() + ASKED) & HELD_BITS) || !wanted())
        return 0u;
    ((void (*)(uint32_t))FT_BUTTON_ACTIVE)(1u);
    change(FT_PUSH);
    WORD(FT_THEN) = (uint32_t)(uintptr_t)start;
    ((void (*)(void))FT_APPLY)();
    return 1u;
}

/* A button with an AF method of its own keeps that. Canon hands the changes on itself, right after this. */
CODE void focus_track_button(uint32_t function)
{
    if (wanted() && HALF(WORD(conductor() + SETTINGS) + (function == FUNCTION_BACK ? BACK_BUTTON_METHOD : OTHER_BUTTON_METHOD)) == NO_METHOD)
        change(FT_PUSH);
}

/* Another button may still be held; if this one had a method of its own, following begins now. */
CODE void focus_track_released(uint32_t function)
{
    uint32_t held = WORD(conductor() + ASKED) & HELD_BITS & ~(function == FUNCTION_BACK ? BACK_BIT : OTHER_BIT);
    if (ours() ? !held : held && wanted())
        change(ours() ? FT_REMOVE : FT_PUSH);
}

CODE void focus_track_stopped(void)
{
    if (!ours() || WORD(conductor() + ASKED) & HELD_BITS) /* Canon also stops AF for a moment with a button held */
        return;
    change(FT_REMOVE);
    if (!WORD(FT_THEN))
        ((void (*)(void))FT_APPLY)();
}

/* Any task. Does Servo have to begin at the user's AF area? For ours, and also for a button that itself changes to Face+Tracking while the user has chosen another
   AF area: an AF-ON button with that AF method in its details (2, 3 in Canon's list) or with "Eye Detection AF" (7). Canon keeps the area for those just as for ours. */
CODE static uint32_t follows(void)
{
    uint32_t who = WORD(FT_LISTS) ? ((uint32_t (*)(void))FT_WHO)() : 0u, data = conductor(), settings;
    if (who == US)
        return 1u;
    if (!(MORE & FB_TRACK) || (who != 2u && who != 3u && who != 7u) || WORD(data + SHOOTING) != PHOTO_LIVE_VIEW || ((uint32_t (*)(uint32_t))FT_IN_MOVIE)(data))
        return 0u;
    settings = WORD(data + SETTINGS);
    return BYTE(settings + OPERATION) == SERVO && WORD(data + USERS_METHOD) != WHOLE_AREA && WORD(data + USERS_METHOD) != ALL_OF_IT &&
           (who == 7u || HALF(settings + (who == 2u ? BACK_BUTTON_METHOD : OTHER_BUTTON_METHOD)) == WHOLE_AREA);
}

/* The AF frame's and the tracker's tasks: "Initial Servo AF pt" is Auto (2). Following then has to begin at the frame all the same. */
CODE uint32_t focus_track_begins(uint32_t setting)
{
    return setting == 2u && follows() ? 1u : setting;
}

/* The tracker's task. Is following on, or about to be? Canon asks this while the new AF method is still on its way: with the answer for the old one
   any subject it knows would count as inside the AF area for a moment (E0986CDA), and for 200 ms after. */
CODE uint32_t focus_track_single(uint32_t method, uint32_t operation, uint32_t answer)
{
    return operation == SERVO && method != ALL_OF_IT && follows() ? 1u : answer;
}

#define SHOWN 0x10f010u /* the last picture's subject as the tracker shows it: flags, then at +8 and +16 two frames (centre x, y, width, height) */
#define SHOWN_LOCKED 2u
#define SHOWN_INSIDE 4u
#define AF_AREA 0x188u /* in the tracker's state: the same four, as words */

CODE static uint32_t meets(uint32_t frame, uint32_t area) /* Canon's own rule (E0986B02) */
{
    int32_t across = (int32_t)HALF(frame) - (int32_t)WORD(area), down = (int32_t)HALF(frame + 2u) - (int32_t)WORD(area + 4u);
    int32_t wide = (int32_t)(HALF(frame + 4u) / 2u + WORD(area + 8u) / 2u), high = (int32_t)(HALF(frame + 6u) / 2u + WORD(area + 12u) / 2u);
    return HALF(frame + 4u) && HALF(frame + 6u) && (across < 0 ? -across : across) < wide && (down < 0 ? -down : down) < high;
}

/* Servo starts to follow. Canon takes the subject on the screen if the flags say it is locked or inside. As in the R6 Mark III that has to be true of the AF
   area as it is now; if not, Canon starts at the point where AF has focused in it. */
CODE uint32_t focus_track_shown(uint32_t flags, uint32_t state)
{
    if (!follows())
        return flags;
    followed = 1u;
    if (__atomic_exchange_n(&underway, 1u, __ATOMIC_ACQ_REL) || meets(SHOWN + 8u, state + AF_AREA) || meets(SHOWN + 16u, state + AF_AREA))
        return flags;
    return flags & ~(SHOWN_LOCKED | SHOWN_INSIDE);
}

/* AF is over in the tracker. With Face+Tracking Canon can keep the subject for the next time (E05EDAEE); ours is forgotten, as with every other AF area. */
CODE void focus_track_over(uint32_t state)
{
    if (!followed || WORD(conductor() + ASKED) & HELD_BITS)
        return;
    followed = 0u;
    if (!WORD(state + 0x11cu))
        WORD(state + 0x11cu) = 1u;
}

/* The line in the menu: Canon's tables of the lines and of what each can do, as records of ours that its functions find too. GUI task. */
#define LINE FB_TRACK_LINE
#define PLACE 112u          /* after "Initial Servo AF pt", among all lines, with the two below */
#define AHEAD_PLACE 59u     /* after "Shutter mode", and the two after that */
#define SHOOTING_PAGE 5u    /* it has four lines for photos */
#define ANY_PHOTO_MODE 5u   /* as that line */
#define AF_PAGE 14u         /* the same page: it has five lines and room for seven */
#define FT_LINE_AT 0xe0b2f2c9u /* (place, to, bytes) */
#define FT_SET_VALUE 0xe07c338du /* (window, item, which of the values) */
#define FT_CHANGED 0xe09f3ca5u /* (window, line, not as delivered) */
#define TEXT_ON 0x12u
#define TEXT_OFF 0x13u
static const uint32_t line[4] DATA = {LINE, ANY_PHOTO_MODE, AF_PAGE, FB_TEXT_TRACK};
static const uint32_t ahead_lines[3][4] DATA = {{FB_AHEAD_LINE, ANY_PHOTO_MODE, SHOOTING_PAGE, FB_TEXT_AHEAD}, {FB_PACE_LINE, ANY_PHOTO_MODE, SHOOTING_PAGE, FB_TEXT_AHEAD + 1u},
                                               {FB_WAIT_LINE, ANY_PHOTO_MODE, SHOOTING_PAGE, FB_TEXT_WAIT}};
#define LIMIT_PLACE 117u    /* after "Electronic full-time MF", the last of that page */
static const uint32_t limit_line[4] DATA = {FB_LIMIT_LINE, ANY_PHOTO_MODE, AF_PAGE, FB_TEXT_LIMIT};
static const uint32_t limit_look[6] DATA = {FB_LIMIT_LINE, 0x17u, 0xe1d00058u, 13u, 0u, 0u}; /* as Canon's for "Limit AF methods": it opens a page */
static const uint32_t values[16] DATA = { /* as Canon's for "Continuous AF" (E1D00748), whose words are Enable and Disable */
    0x1e2100u, 2u, 0u, 0x40001u, 0x1d3100u, 2u, 0u, 0x40001u, 0x11c7d00u, TEXT_ON, 0u, 0x40006u, 0x11c7d01u, TEXT_OFF, 0u, 0x40006u};
static const uint32_t look[6] DATA = {LINE, 7u, 0xe1d00378u, 13u, (uint32_t)(uintptr_t)values, 4u}; /* as E1CFF820 */
/* As Canon's for a line with more values ("Metering timer", E1CFECB0, has seven). */
#define VALUE(n, words) 0x11c7d00u + (n), (words), 0u, 0x40006u
#define SIX(...) {0x1e2100u, 6u, 0u, 0x40001u, 0x1d3100u, 6u, 0u, 0x40001u, __VA_ARGS__}
#define FOUR(...) {0x1e2100u, 4u, 0u, 0x40001u, 0x1d3100u, 4u, 0u, 0x40001u, __VA_ARGS__}
static const uint32_t ahead_values[3][32] DATA = {
    SIX(VALUE(0u, TEXT_OFF), VALUE(1u, FB_TEXT_AHEAD + 2u), VALUE(2u, FB_TEXT_AHEAD + 3u), VALUE(3u, 0x6aau), VALUE(4u, FB_TEXT_AHEAD + 4u), VALUE(5u, 0x6abu)), /* 1 sec., 2 sec. */
    SIX(VALUE(0u, FB_TEXT_AHEAD + 5u), VALUE(1u, FB_TEXT_AHEAD + 6u), VALUE(2u, FB_TEXT_AHEAD + 7u), VALUE(3u, FB_TEXT_AHEAD + 8u), VALUE(4u, FB_TEXT_AHEAD + 9u), VALUE(5u, FB_TEXT_AHEAD + 10u)),
    FOUR(VALUE(0u, TEXT_OFF), VALUE(1u, FB_TEXT_WAIT + 1u), VALUE(2u, FB_TEXT_AHEAD + 3u), VALUE(3u, 0x6aau))};
static const uint32_t ahead_looks[3][6] DATA = {{FB_AHEAD_LINE, 7u, 0xe1d00378u, 13u, (uint32_t)(uintptr_t)ahead_values[0], 8u}, {FB_PACE_LINE, 7u, 0xe1d00378u, 13u, (uint32_t)(uintptr_t)ahead_values[1], 8u},
                                               {FB_WAIT_LINE, 7u, 0xe1d00378u, 13u, (uint32_t)(uintptr_t)ahead_values[2], 6u}};
static const uint8_t to_ahead[6] DATA = {0u, FB_AHEAD_CANON, 5u, 6u, 7u, 8u}, from_ahead[FB_AHEADS] DATA = {0u, 2u, 3u, 4u, 5u, 2u, 3u, 4u, 5u, 1u}; /* the ones with the full press show their seconds */
#define IS_AHEAD(number) ((number) - FB_AHEAD_LINE < 3u)

CODE static uint32_t copy(uint32_t *to, const uint32_t *from, uint32_t words)
{
    volatile uint32_t *out = to; /* volatile: no memcpy is linked */
    for (uint32_t i = 0u; i < words; ++i)
        out[i] = from[i];
    return 1u;
}

CODE uint32_t focus_track_line(uint32_t number, uint32_t *to)
{
    return number == LINE ? copy(to, line, 4u) : number == FB_LIMIT_LINE ? copy(to, limit_line, 4u) : IS_AHEAD(number) && copy(to, ahead_lines[number - FB_AHEAD_LINE], 4u);
}

CODE uint32_t focus_track_look(uint32_t number, uint32_t *to)
{
    return number == FB_EYE_LINE ? focus_eye_look(to) : number == FB_LIMIT_LINE ? copy(to, limit_look, 6u) : IS_AHEAD(number) ? copy(to, ahead_looks[number - FB_AHEAD_LINE], 6u) : number == LINE && copy(to, look, 6u);
}

CODE void focus_track_place(uint32_t place, uint32_t *to)
{
    if (place == PLACE)
        (void)copy(to, line, 4u);
    else if (place == LIMIT_PLACE)
        (void)copy(to, limit_line, 4u);
    else if (place - AHEAD_PLACE < 3u)
        (void)copy(to, ahead_lines[place - AHEAD_PLACE], 4u);
    else
        ((uint32_t (*)(uint32_t, uint32_t *, uint32_t))FT_LINE_AT)(place - (place > PLACE) - (place > LIMIT_PLACE) - (place > AHEAD_PLACE ? 3u : 0u), to, 16u);
}

CODE static uint32_t ahead_value(uint32_t more)
{
    uint32_t field = FB_AHEAD_FIELD(more);
    return field < FB_AHEADS ? from_ahead[field] : 0u;
}

CODE void focus_track_show(uint32_t window, uint32_t item, uint32_t number)
{
    if (number == FB_LIMIT_LINE)
        return;
    uint32_t more = MORE, value = number == LINE ? !(more & FB_TRACK) : number == FB_PACE_LINE ? FB_PACE_FIELD(more) : number == FB_WAIT_LINE ? FB_WAIT_FIELD(more) : ahead_value(more);
    ((void (*)(uint32_t, uint32_t, uint32_t))FT_SET_VALUE)(window, item, value);
    ((void (*)(uint32_t, uint32_t, uint32_t))FT_CHANGED)(window, number, number == LINE ? !value : value != 0u);
}

CODE void focus_track_choose(uint32_t number, uint32_t value)
{
    uint32_t more = MORE;
    if (number == LINE && value < 2u)
        more = value ? more & ~FB_TRACK : more | FB_TRACK;
    else if (number == FB_AHEAD_LINE && value < 6u) /* always the half press, also when a full press with the same seconds was chosen on the mod's page */
        more = (more & ~(15u << FB_AHEAD_SHIFT)) | (uint32_t)to_ahead[value] << FB_AHEAD_SHIFT;
    else if (number == FB_PACE_LINE && value < FB_PACES)
        more = (more & ~(7u << FB_PACE_SHIFT)) | value << FB_PACE_SHIFT;
    else if (number == FB_WAIT_LINE && value < FB_WAITS)
        more = (more & ~(3u << FB_WAIT_SHIFT)) | value << FB_WAIT_SHIFT;
    else
        return;
    __atomic_store_n(&focus_bracket_state.more, more, __ATOMIC_RELEASE);
}
