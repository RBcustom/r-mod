/* Opt-in --focus-bracket: pre-capture. Of a burst with the electronic shutter only the last seconds are saved ("Pre-capture").
 *
 * Full press: hold the button down, let go, and the last seconds are saved. Half press: the burst runs from the half press on; the full press saves the
 * seconds before it and all that follows, and letting go without a full press saves nothing.
 *
 * The worker notes when each photo was taken, by its number, and gives each its verdict: wait, keep or drop. The others only look it up.
 * Canon makes the file of each photo in memory and hands it to the stage that writes files (E041F27C, "fssPostJob"). A photo that has to wait is held back
 * there. The worker gives it to that same stage again (E03DABA8, Canon's own way in) when its verdict is in. One to drop is deleted first, as if the user
 * had deleted a photo that is not written yet: Canon's file manager marks it (E02EBFF2), skips it when it comes (E02E9098) and frees its place.
 * So Canon's own code ends every photo, in the order they were taken, and none waits for longer than the time chosen.
 *
 * Developing is slower than the camera shoots (5 to 7 a second at 32 MB), so most photos to drop never get that far. Each step before the file takes its
 * next photo with E07EBE48; there a photo to drop is deleted, taken off the step's list and given a shorter list of steps: what Canon does when
 * developing is over, tell of the file, write it (the file manager skips it), clean up.
 * By then Canon's ImageCodec has a buffer for its raw picture, or will have: it decodes ahead, in the order taken, into very few. ColorReg asks for it
 * (E0868776) and PreDevelop gives it back (E0869C9A); a photo that skips both keeps it for ever, and the camera ends with Err 70 or develops nothing any
 * more (84 to 86). So a dropped photo asks for it as ColorReg does, gives it back as PreDevelop does, and the worker sends the photo on.
 * What it is decoded from, the compressed raw data, stays in a memory of its own until the photo's file is made (E08E0558). ColorReg notes where it is
 * (E07EC162) and Canon frees it from that note (FreeImageMemory, E07FE878). A dropped photo skips both, and 87 and 89 filled that memory for good. So it
 * is noted here in the same way, and given back once the picture is decoded. For photos without a RAW file the decoder does that itself, and then there is
 * nothing to note (E08CC458).
 *
 * And ColorReg takes no photo that may still have to go (from version 91). Until then it developed 8 to 10 a second of those that were dropped a second
 * later. A developed photo keeps its raw data until its RAW file is packed, 7 a second, so the longer the button was held, the fuller the memory: full after
 * 5 to 8 s at 25 photos a second (camera, version 90). Now it stands still while the photo at the front waits for its verdict, as it does when there is
 * none. It looks again when the next photo comes (E08684BE); the worker wakes it, with Canon's own message, when the photo is to be kept.
 *
 * When a photo is taken Canon also takes its largest size (35 MB) off the space left on the card, and puts back what is too much once the file is made
 * (E08E0088). A photo dropped before that never got it back, so the number of photos left fell by one each, until the camera was switched off (camera,
 * versions 87 to 92: "DeleteShootImageStorage: fail decide 35311616"). Now it is given back with the same message.
 *
 * The buttons work as in the R6 Mark III (its engine E27B9F18 to E27BA2CA, the table in E272C5CC), with its states and their numbers: OFF; EMPTY and
 * WAITING, the burst runs from the half press on, without or with photos that wait; SAVING, the full press after that, which saves them too; REAL, a full
 * press with none to save; AGAIN_REAL and AGAIN_SAVED, the full press is over and the half press still held. Then it fills again as soon as the camera has
 * ended the real burst and is ready (its KEEP message, E29D844E), here: when few photos are left in memory. Letting go of the half press ends it all.
 * There one photo is taken before that message, here none.
 *
 * Who writes what: `head`, `tail` and what is held the stage's task; `asked` and the verdicts the worker; a place in `leaving` ColorReg while it is free,
 * ImageCodec while it is asked for, the worker once it is ready; `pause` ColorReg while it runs, and who takes `pause.on` away when it stands still; `opened`, `closed` and what goes with them
 * PhotoOperator; `state` the task of the switches, and the worker from EMPTY to WAITING, from there to AGAIN_SAVED and
 * from AGAIN to filling, all in one step each; `fully` and `quiet` whoever begins to fill (PhotoOperator ends quiet with the burst); `late` who makes it 0. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define GET(x) __atomic_load_n(&(x), __ATOMIC_ACQUIRE)
#define PUT(x, value) __atomic_store_n(&(x), (value), __ATOMIC_RELEASE)
#define WORD(at) (*(const volatile uint32_t *)(uintptr_t)(at))
#define FA_LATEST ((uint32_t (*)(void))0xe07fa119u)             /* number of the last photo taken */
#define FA_CARD ((uint32_t (*)(uintptr_t))0xe0801aedu)          /* (job): 0 no card for it */
#define FA_POST ((uint32_t (*)(uintptr_t))0xe03daba9u)          /* (job): to the stage; 0 good */
#define FA_REMOVE ((uint32_t (*)(uint32_t, uint32_t, uint32_t))0xe0a047ebu) /* (file, 0, 0); odd: an error */
#define JOB_OWNER 4u     /* the photo it belongs to; there: */
#define JOB_KIND 0x10u   /* 64 bits: the formats in this file */
#define OWNER_ID 0x3c0u
#define OWNER_FILE 0x3ccu
#define OWNER_DEFECT 0x4dcu
#define OWNER_PARAMS 0xcf0u
#define SAVED 0x74u      /* the tests of E041F27C and E07FDC62 */
#define SHIFTED 0xb8u
#define TWO_CARDS 0xbcu
#define BALANCE 0x910u
#define KINDS 0xd00u
#define DEVELOPED 0x13a8u
#define FA_EVENT ((void (*)(uint32_t))0xe0287cafu)              /* what a switch tells the camera's control */
#define FULL_ON 0x20001000u
#define FULL_OFF 0x20002000u
#define FA_BRACKET ((uint32_t (*)(void))0xe07db6ebu)            /* 1: a focus stack is chosen */
#define SETTINGS_SLOT 0x0001266cu
#define SETTINGS_TABLE 0x3534u /* the settings in use; there: */
#define SETTINGS_DRIVE 0x4c0u
#define SETTINGS_SHUTTER 0xb98u /* 3: electronic */
#define MOVIE 2u         /* focus_bracket_api.lv_state */
#define HELD 128u        /* a power of two */
#define LEAVING 16u      /* a power of two; when all are in use, a photo is developed and deleted later */
#define MOST 40u         /* then the oldest goes: 20 a second for 2 s. The camera has room for 46 C-RAW photos (90), and some are always on their way */
#define LEAST 8u         /* so many may always wait */
#define TIGHT 8u         /* Canon sees room for fewer than this: a quarter of those that wait goes. It knows the size of each format; uncompressed RAW takes the most */
#define EASE 10u         /* ticks before the next change: Canon's number comes every 0.1 s, and a photo takes some time to go */
#define PHOTOS_FIT WORD(WORD(0x171dcu) + 0xdb0u) /* Canon's number of photos left in a burst, as the viewfinder shows it (E07DD334) */
#define FEW 8u           /* photos in memory with which it may fill again: the kept ones are first in ColorReg's list, so nothing behind them can go yet */
#define PAUSE 15u        /* ticks after a full press before it fills again */
#define TAP 50u          /* ticks a tap waits for its photo */
#define PHOTOS_LEFT 0xa0a8u /* Canon's count of photos that are not cleaned up yet */
#define FA_HALF_DOWN (((const volatile uint8_t *)(uintptr_t)WORD(FB_SWITCH_SLOT))[0xdfu] == 1u)
#define AT_ONCE 2u       /* each 20 ms: 100 photos a second, more than the camera takes */
#define NOTED 256u       /* a power of two */
#define LATE 150u        /* ticks after the button in which a photo can still belong to that burst */
#define IDLE 100u        /* ticks without a photo, then the burst is noted: one takes less to develop */
#define NOTES 26u        /* free words behind focus_burst_step's */
#define FA_COUNT ((uint32_t (*)(uintptr_t queue))0xe07ecd77u)
#define FA_PEEK ((uint32_t (*)(uintptr_t queue, uintptr_t *job))0xe07ecd4fu) /* 0: good */
#define FA_PICK ((uint32_t (*)(uintptr_t queue, uintptr_t *job))0xe07ecd3bu)
#define FA_NEXT ((uint32_t (*)(uintptr_t job, uint32_t from))0xe07fa46du) /* "PostNextStage" */
#define FA_NO_BUFFER ((uint32_t (*)(uintptr_t job))0xe07fd36du) /* odd: it never gets one (E08687B6) */
#define FA_BUFFER ((uint64_t (*)(uintptr_t job))0xe0838d43u)    /* its address, 0: not asked for yet */
#define FA_SET_BUFFER ((void (*)(uintptr_t job, uint32_t, uint32_t low, uint32_t high))0xe0838d4fu)
#define FA_ASK_BUFFER ((uint32_t (*)(uintptr_t job, void (*ready)(void *, const uint32_t *), void *))0xe08388d7u) /* odd: an error */
#define FA_FREE_BUFFER ((uint32_t (*)(uint32_t low, uint32_t high))0xe083898fu)
#define FA_NOTE_RAW ((void (*)(uintptr_t job, uint32_t))0xe07fd34fu)    /* the compressed raw data, as E07EC162 does it */
#define FA_NOTE_SECOND ((void (*)(uintptr_t job, uint32_t))0xe07fd387u) /* only if the photo's record says so */
#define FA_NOTE_THIRD ((void (*)(uintptr_t job, uint32_t))0xe07fd3bfu)
#define FA_FREE_IMAGE ((void (*)(uintptr_t job, uint32_t, uint32_t low, uint32_t high))0xe07fe879u) /* one kind of picture; nothing noted: does nothing */
#define FA_SPACE ((uintptr_t (*)(uintptr_t job))0xe07fd893u)       /* the card space set aside for the photo, as E08E0088 asks for it */
#define FA_GIVE_BACK ((void (*)(uintptr_t space, uint32_t bytes))0xe0970dbbu) /* only a message */
#define SPACE_KIND 0xe1700548u /* its first word is what stands here */
#define SPACE_PHOTOS 4u
#define SPACE_FIRST 8u       /* a ring; the part for one file is 8 bytes before, there: */
#define PART_KIND 0xe1700544u
#define PART_CARD 4u
#define PART_BYTES 0x10u
#define CARD_CLUSTER 0x10u
#define OWNER_SECOND 0x420u /* 1: there is a second (E07EC18A) */
#define BUFFER_AT 4u        /* words into what `ready` is told of */
#define CTX_COUNT 0x1a14u /* the photos of the camera's life, "Total shots"; ~0: not known */
#define FA_SEND_COUNT ((void (*)(uint32_t))0xe0c96f85u) /* the same as a property, as E0D073CA does it: only a message */
#define FROM 0x96u          /* as the step that writes files says it (E0103372) */
#define JOB_STEP 0x0cu      /* the next one */
#define OWNER_UNITS 0x3a8u
#define OWNER_STEPS 0x3b4u  /* list of functions, and how many */
#define OWNER_LENGTH 0x3bcu
#define USUAL_STEPS 0xe0d4d210u
#define USUAL_LENGTH 18u
#define FA_START ((uint32_t (*)(uintptr_t queue, uintptr_t stage, uint32_t what, uintptr_t job, uint32_t, uint32_t))0xe07ecbedu) /* 0: good */
#define START 3u            /* "develop this one", as E08684D6 and E07EBE78 send it */
#define NO_MORE 15u         /* ticks: at 5 photos a second the next one is there by then */
#define NEW 8u              /* photos the worker may not have heard of yet */
#define STEP_WAITS 5u       /* the photo waits for ColorReg (step 4), where Canon lets them queue in a burst: nothing is made of it yet */
#define SHORT 8u            /* photos: a burst that goes on by itself after a full buffer is not worth a note */
enum { FREE, ASKED, READY, AGAIN }; /* AGAIN: told of, but Canon had no memory for the message to the next step */
enum { OFF, EMPTY, WAITING, SAVING, REAL, AGAIN_REAL, AGAIN_SAVED, LATER }; /* the R6 Mark III's numbers; ours: the half press has to last a while first */
enum { NONE, WAIT, KEEP, DROP, GONE }; /* GONE: deleted already, not developed */


/* The last one is the R6 Mark III's: its list of waiting photos has 20 places, and when it is full the oldest one goes (there E27B3892). */
#define CANONS 20u
static const struct { char name[24]; uint32_t ticks, half; } times[FB_AHEADS] DATA = {
    {"Disable", 0u, 0u}, {"Full press 0.5 s", 25u, 0u}, {"Full press 1 s", 50u, 0u}, {"Full press 1.5 s", 75u, 0u}, {"Full press 2 s", 100u, 0u},
    {"Half press 0.5 s", 25u, 1u}, {"Half press 1 s", 50u, 1u}, {"Half press 1.5 s", 75u, 1u}, {"Half press 2 s", 100u, 1u}, {"Half, 20 shots", 0x10000000u, 1u}};
static struct { uintptr_t job; uint32_t id; } held[HELD];
static uint32_t head, asked, tail; /* of the first held, the first the worker has not given back, the next free one: they only count up */
static struct { uint32_t id, at, verdict; } photos[NOTED];
static struct { uintptr_t job; uint32_t state, low, high; } leaving[LEAVING]; /* dropped photos, until they have given their buffer back */
static struct { uintptr_t queue, stage, job; uint32_t id, at, on; } pause; /* ColorReg stands still, with this photo at the front, since then */
static uint32_t left, gone;  /* the next place to use, and to empty: they only count up */
static uint32_t opened, closed, first, last, limit, most_kept, half; /* bursts begun and ended; the photos and the choice of the last one */
static uint32_t state, fully, quiet;
static uint32_t running;              /* a burst with the button, or for the half press; PhotoOperator */
static uint32_t since_full, number;   /* the end of the last full press; the last photo before it began */
static const uint8_t delays[FB_WAITS] DATA = {0u, 10u, 25u, 50u}; /* ticks of the half press before it begins */
static uint32_t since_half;           /* the start of a half press that has to last */
static uint32_t given_up;             /* since the half press none has been kept: a full press ends that */
static struct { uintptr_t card; uint32_t space; } spaces[3]; /* the task that counts the photos left */
static uint32_t late, unheard;        /* a tap: Canon hears of its end after one photo; the burst ran already when the button went down */
/* All of them only count up. Photos taken; those not in the count of the camera's life yet; of these, the ones to throw away, those saved after all,
 * and those counted later: what is thrown away is never counted (the R5 Mark II does the same with its own pre-capture). */
static uint32_t exposed, withheld, unwanted, saved, paid;
#if FB_LOG
static uint32_t taken, dropped, refused, most, shots, early, queued; /* for a test: see note() */
#endif

CODE static uint32_t chosen(void)
{
    return FB_AHEAD_FIELD(GET(focus_bracket_state.more));
}

CODE const char *focus_ahead_name(void)
{
    return times[chosen()].name;
}

#define STEP(address, job, from) ((uint32_t (*)(uintptr_t, uint32_t))(address))((job), (from))
#define TO_FILE 0xe03dab7du
#if FB_LOG
/* For a test: how many photos of a burst were dropped before they were developed, how many of them Canon has cleaned up, and how many were developed after
 * the last one. 84 got stuck after dropping, 87 once, 88 not. */
#define OWNER_LEFT 0x3dcu   /* what E07FC6F6 waits for before it frees the photo */
static struct { uint32_t burst, sent, over, since; } one; /* the burst of the photo dropped last */

/* Once for each part that is done with the photo; the last one frees it, so it is read before. */
CODE static uint32_t to_end(uintptr_t job, uint32_t from)
{
    if (!(WORD(WORD(job + JOB_OWNER) + OWNER_LEFT) & ~(from == 0x96u || from == 0x35u ? 1u : from == 0x97u ? 2u : from == 0x0eu ? 8u : 0u)))
        (void)__atomic_fetch_add(&one.over, 1u, __ATOMIC_ACQ_REL);
    return STEP(0xe01033cbu, job, from);
}
#else
#define to_end (uint32_t (*)(uintptr_t, uint32_t))0xe01033cbu
#endif

static uint32_t (*const ending[4])(uintptr_t, uint32_t) DATA = {(uint32_t (*)(uintptr_t, uint32_t))0xe07faac1u, (uint32_t (*)(uintptr_t, uint32_t))TO_FILE, (uint32_t (*)(uintptr_t, uint32_t))0xe0103347u, to_end}; /* told of, file, write, clean up */

CODE static uint32_t change(uint32_t *what, uint32_t from, uint32_t to)
{
    return __atomic_compare_exchange_n(what, &from, to, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
}

/* The mod keeps the burst running although the button is not fully down. */
CODE uint32_t focus_ahead_filling(void)
{
    return GET(state) - EMPTY < 2u;
}

/* For the symbol on the screen, as the R6 Mark III has it (E063F960). */
CODE uint32_t focus_ahead_shown(void)
{
    uint32_t now = GET(state);
    return now - EMPTY < 2u ? 1u : now - AGAIN_REAL < 2u ? 2u : 0u;
}

/* Nothing may look or sound like a photo yet: Canon's white border and the mod's sound. */
CODE uint32_t focus_ahead_quiet(void)
{
    return GET(quiet);
}

/* All that is taken now is from before the full press, or a full press saves only the end anyway: "Pre-capture speed" counts. */
CODE uint32_t focus_ahead_before(void)
{
    uint32_t choice = chosen();
    return times[choice].ticks && (times[choice].half ? focus_ahead_filling() : GET(opened) != GET(closed));
}

/* PhotoOperator, at the end of each exposure, for Canon's own + 1: a photo that may still be thrown away waits. */
CODE void focus_ahead_exposed(void)
{
    PUT(exposed, exposed + 1u);
    if (GET(opened) != GET(closed) && !(GET(half) && GET(fully))) {
        PUT(withheld, withheld + 1u);
        return;
    }
    uint32_t *count = (uint32_t *)(uintptr_t)(WORD(FB_CTX_SLOT) + CTX_COUNT);
    if (GET(*count) != ~0u)
        (void)__atomic_fetch_add(count, 1u, __ATOMIC_ACQ_REL);
}

CODE uint32_t focus_ahead_exposures(void)
{
    return GET(exposed);
}

/* The worker, when the burst is over and each photo has its verdict: the ones that are kept go into the count. */
CODE static void settle(void)
{
    uint32_t owed = GET(withheld) - unwanted + GET(saved) - paid, *count = (uint32_t *)(uintptr_t)(WORD(FB_CTX_SLOT) + CTX_COUNT);
    if ((int32_t)owed <= 0) /* less than 0: one was counted at once and thrown away after all; the next one makes up for it */
        return;
    paid += owed;
    if (GET(*count) != ~0u)
        FA_SEND_COUNT(__atomic_add_fetch(count, owed, __ATOMIC_ACQ_REL));
}

CODE void focus_ahead_burst(uint32_t on)
{
    if (GET(closed) != GET(opened)) {
        PUT(last, FA_LATEST());
        PUT(closed, GET(opened));
        PUT(quiet, 0u);
    }
    PUT(running, on);
    uint32_t choice = chosen(), fill = focus_ahead_filling();
    if (!on || !times[choice].ticks || (times[choice].half && !fill)) /* a real burst: all of it is saved */
        return;
    PUT(first, FA_LATEST() + 1u);
    PUT(limit, times[choice].ticks);
    PUT(most_kept, choice == FB_AHEAD_CANON ? CANONS : MOST);
    PUT(half, fill);
    PUT(opened, GET(opened) + 1u);
}

/* The setting asks for it, and a full press would begin a burst that the mod knows. */
CODE static uint32_t works(void)
{
    if (!times[chosen()].ticks || focus_bracket_api.lv_state() == MOVIE || FA_BRACKET() == 1u)
        return 0u;
    uint32_t settings = WORD(WORD(SETTINGS_SLOT) + SETTINGS_TABLE), drive = WORD(settings + SETTINGS_DRIVE);
    return WORD(settings + SETTINGS_SHUTTER) == 3u && (drive == 4u || drive == 8u || drive == FB_HIGH_SPEED_PLUS);
}

CODE static uint32_t fills(void)
{
    return times[chosen()].half && works();
}

/* GUI task, Canon asks for one of its settings, 1 is "Image review". Where it decides whether a new photo is shown: Off while pre-capture is on, so that the
 * screen stays live. Its menu and all else hear what the user has chosen. */
CODE uint32_t focus_ahead_review(uint32_t what, uint32_t caller)
{
    return what == 1u && (caller == 0xe07c5041u || caller == 0xe07c542fu || caller == 0xe0b140abu || caller == 0xe0b2db79u) && works();
}

/* Canon counts the photos left from the free space of the card less what is set aside for photos on their way, 35 MB for each. For one that is thrown away that
 * comes back, so while nothing is kept the number may rise but not fall. The space itself stays set aside, and a card that is nearly full shows the truth. */
#define SPACE_LEAST 0x200000u /* KB */
CODE void focus_ahead_space(uintptr_t card, uint32_t *space, uint32_t caller)
{
    if (caller != 0xe014ed17u && caller != 0xe014fb1fu)
        return;
    uint32_t i = 0u, now = *space;
    while (i < 2u && spaces[i].card && spaces[i].card != card)
        ++i;
    uint32_t steady = GET(opened) != GET(closed) ? !(GET(half) && GET(fully)) : GET(given_up) && WORD(PHOTOS_LEFT);
    if (steady && spaces[i].card == card && now < spaces[i].space && now > SPACE_LEAST) {
        *space = spaces[i].space;
        return;
    }
    spaces[i].card = card;
    spaces[i].space = now;
}

CODE static uint32_t clock(void)
{
    return GET(focus_bracket_state.ticks);
}

/* Begins to fill, unless the state is another by now. */
CODE static uint32_t fill(uint32_t from)
{
    PUT(fully, 0u);
    PUT(quiet, 1u);
    if (!change(&state, from, EMPTY)) {
        PUT(quiet, 0u);
        return 0u;
    }
    PUT(given_up, 1u);
    FA_EVENT(FULL_ON);
    return 1u;
}

/* The half press: after Canon has heard of it, and before it hears that it is over. */
CODE void focus_ahead_half(uint32_t on)
{
    if (!on) {
        if (__atomic_exchange_n(&state, OFF, __ATOMIC_ACQ_REL) - EMPTY < 2u)
            FA_EVENT(FULL_OFF);
        return;
    }
    if (GET(state) != OFF || !fills())
        return;
    uint32_t wait = delays[FB_WAIT_FIELD(GET(focus_bracket_state.more))];
    if (wait > PAUSE || (wait && !GET(late) && !GET(running))) { /* the worker begins */
        PUT(since_half, clock());
        PUT(state, LATER);
        return;
    }
    if (GET(late) || GET(running)) { /* the last burst is not over yet: the worker begins */
        PUT(since_full, clock());
        PUT(state, AGAIN_REAL);
        return;
    }
    (void)fill(OFF);
}

/* The full press; 0: Canon knows already, or hears of it later. */
CODE uint32_t focus_ahead_full(uint32_t on)
{
    if (on) {
        PUT(quiet, 0u);
        PUT(given_up, 0u);
        if (change(&late, 1u, 0u)) { /* again, before the last tap had its photo: one long press */
            PUT(state, SAVING);
            return 0u;
        }
        PUT(number, FA_LATEST());
        PUT(fully, 1u); /* first: with it the photos that wait are kept */
        if (change(&state, EMPTY, REAL) || change(&state, WAITING, SAVING) || change(&state, EMPTY, REAL)) { /* the worker may make it WAITING, or AGAIN_SAVED */
            PUT(unheard, 1u);
            return 0u;
        }
        PUT(unheard, 0u);
        if (GET(state) != OFF)
            PUT(state, REAL);
        return 1u;
    }
    uint32_t is = GET(state);
    PUT(since_full, clock()); /* first */
    if (is != OFF)
        PUT(state, !FA_HALF_DOWN || !fills() ? OFF : is == SAVING ? AGAIN_SAVED : AGAIN_REAL);
    if (GET(unheard) && FA_LATEST() == GET(number)) {
        PUT(late, 1u);
        return 0u;
    }
    return 1u;
}

/* The worker. */
CODE static void refill(uint32_t is_over)
{
    uint32_t is = GET(state);
    if (GET(late) && (FA_LATEST() != GET(number) || clock() - GET(since_full) > TAP) && change(&late, 1u, 0u))
        FA_EVENT(FULL_OFF);
    if (is == WAITING && !GET(running) && is_over) { /* the camera ended the burst by itself, as with a full memory */
        PUT(since_full, clock());
        if (change(&state, WAITING, AGAIN_SAVED))
            FA_EVENT(FULL_OFF);
        return;
    }
    if (is == LATER) {
        if (GET(late) || GET(running) || !is_over || clock() - GET(since_half) < delays[FB_WAIT_FIELD(GET(focus_bracket_state.more))] || !fills())
            return;
        if (fill(is) && (is = GET(state), is == OFF || is >= AGAIN_REAL))
            FA_EVENT(FULL_OFF);
        return;
    }
    if ((is != AGAIN_REAL && is != AGAIN_SAVED) || GET(late) || GET(running) || !is_over || clock() - GET(since_full) < PAUSE || WORD(PHOTOS_LEFT) > FEW || !fills())
        return;
    if (fill(is) && (is = GET(state), is == OFF || is >= AGAIN_REAL))
        FA_EVENT(FULL_OFF); /* a button was quicker: what it told Canon came before the start */
}

CODE static uint32_t verdict(uint32_t id)
{
    uint32_t i = id % NOTED, is = GET(photos[i].verdict);
    return is != NONE && photos[i].id == id ? is : KEEP;
}

/* One file, on one card, that goes the usual way. */
CODE static uint32_t usual(uintptr_t job, uintptr_t owner)
{
    uintptr_t p = owner + OWNER_PARAMS;
    return (WORD(p + SAVED) & 1u) && WORD(p + SHIFTED) != 5u && WORD(p + TWO_CARDS) - 1u > 1u && WORD(p + BALANCE) != 1u && WORD(p + DEVELOPED) &&
           !WORD(owner + OWNER_DEFECT) && WORD(job + JOB_KIND) == WORD(p + KINDS) && WORD(job + JOB_KIND + 4u) == WORD(p + KINDS + 4u) &&
           WORD(owner + OWNER_FILE) >> 30 && FA_CARD(job);
}

/* The stage's task: a photo's file (job) is ready. 1: Canon's own, 0: held. */
CODE uint32_t focus_ahead_post(uintptr_t job)
{
    uint32_t begin = head, end = tail;
    uintptr_t owner = WORD(job + JOB_OWNER);
    uint32_t id = WORD(owner + OWNER_ID), back = begin != GET(asked) && held[begin % HELD].job == job;
    if (!back) {
        if (begin == end && (verdict(id) != WAIT || !usual(job, owner)) && verdict(id) != DROP)
            return 1u;
        if ((begin != end || verdict(id) == WAIT) && end - begin < HELD) {
            held[end % HELD].job = job;
            held[end % HELD].id = id;
            PUT(tail, end + 1u);
#if FB_LOG
            ++taken;
            if (end + 1u - begin > most)
                most = end + 1u - begin;
#endif
            return 0u;
        }
    }
    if (verdict(id) == DROP) {
        uint32_t may = usual(job, owner), fails = may && (FA_REMOVE(WORD(owner + OWNER_FILE), 0u, 0u) & 1u);
#if FB_LOG
        dropped += may;
        refused += fails;
#endif
        if (!may || fails) { /* then it is saved; with two files the second one finds it kept */
            PUT(photos[id % NOTED].verdict, KEEP);
            PUT(saved, saved + 1u);
        }
    }
    if (back)
        PUT(head, begin + 1u);
    return 1u;
}

/* ImageCodec's task: the raw picture of a dropped photo is decoded. The buffer goes back at once, as a message to this same task (E083898E), which it reads
 * when this one is done: with two buffers, one of them with ColorReg, 20 ms more for each would be too slow for 25 photos a second. */
CODE static void ready(void *place, const uint32_t *told)
{
    uint32_t i = (uint32_t)(uintptr_t)place;
    const volatile uint32_t *buffer = (const volatile uint32_t *)(uintptr_t)told[2];
    uint32_t low = buffer[BUFFER_AT], high = buffer[BUFFER_AT + 1u];
    uintptr_t job = leaving[i].job;
    FA_NOTE_RAW(job, buffer[0]);
    if (buffer[2])
        FA_NOTE_THIRD(job, buffer[2]);
    if (WORD(WORD(job + JOB_OWNER) + OWNER_SECOND) == 1u)
        FA_NOTE_SECOND(job, buffer[1]);
    if ((low | high) && !(FA_FREE_BUFFER(low, high) & 1u))
        low = high = 0u; /* else the worker does it */
    leaving[i].low = low;
    leaving[i].high = high;
    PUT(leaving[i].state, READY);
}

/* The photo is off its list and has its short list of steps. */
CODE static void leave(uintptr_t job)
{
    uint32_t i = left % LEAVING;
    uint64_t has = 0u;
    leaving[i].job = job;
    left = left + 1u;
    if (!(FA_NO_BUFFER(job) & 1u) && !(has = FA_BUFFER(job))) {
        PUT(leaving[i].state, ASKED); /* first: the answer may be quicker */
        (void)FA_ASK_BUFFER(job, ready, (void *)(uintptr_t)i); /* an error is Canon's queue that is full, which stops the camera there (E07F0A16) */
        return;
    }
    if (has)
        FA_SET_BUFFER(job, 0u, 0u, 0u);
    leaving[i].low = (uint32_t)has;
    leaving[i].high = (uint32_t)(has >> 32);
    PUT(leaving[i].state, READY);
}

/* All of it, before Canon ends the photo's record of it. Canon rounds what comes back down to whole clusters of the card, but rounded up when it took it. */
CODE static void give_back(uintptr_t job)
{
    uintptr_t space = FA_SPACE(job), ring = space + SPACE_FIRST;
    if (!space || WORD(space) != WORD(SPACE_KIND) || WORD(space + SPACE_PHOTOS) != 1u || WORD(ring) == ring)
        return;
    uintptr_t part = WORD(ring) - SPACE_FIRST;
    uint32_t bytes = WORD(part + PART_BYTES);
    if (WORD(part) != WORD(PART_KIND) || WORD(part + SPACE_FIRST) != ring || !bytes || bytes == ~0u) /* one file */
        return;
    uint32_t cluster = WORD(WORD(part + PART_CARD) + CARD_CLUSTER);
    FA_GIVE_BACK(space, bytes);
    if (bytes & (cluster - 1u)) /* a power of two */
        FA_GIVE_BACK(space, cluster);
}

/* The worker: in the order they came. */
CODE static void let_go(void)
{
    for (uint32_t n = 0u; n < LEAVING; ++n) {
        uint32_t i = gone % LEAVING, is = GET(leaving[i].state);
        uintptr_t job = leaving[i].job;
        if (is != READY && is != AGAIN)
            return;
        if (is == READY && (leaving[i].low | leaving[i].high)) {
            if (FA_FREE_BUFFER(leaving[i].low, leaving[i].high) & 1u)
                return; /* no memory for the message: in 20 ms */
            leaving[i].low = leaving[i].high = 0u;
        }
        if (is == READY) { /* once: next comes FA_NEXT, and AGAIN if that fails */
            FA_FREE_IMAGE(job, 0u, 0x200000u, 0u);
            FA_FREE_IMAGE(job, 0u, 0x800000u, 0u);
            FA_FREE_IMAGE(job, 0u, 0x20000000u, 0u);
            give_back(job);
        }
        if (is == READY ? FA_NEXT(job, FROM) : STEP(TO_FILE, job, FROM)) { /* 0: on its way, and it may be gone already */
            PUT(leaving[i].state, AGAIN); /* in 20 ms */
            return;
        }
        gone = gone + 1u;
        PUT(leaving[i].state, FREE);
    }
}

/* It could be dropped here: it waits for ColorReg, is one file and goes the usual way. */
CODE static uint32_t untouched(uintptr_t job, uintptr_t owner)
{
    return usual(job, owner) && WORD(owner + OWNER_UNITS) == 1u && WORD(owner + OWNER_STEPS) == USUAL_STEPS && WORD(owner + OWNER_LENGTH) == USUAL_LENGTH &&
           WORD(job + JOB_STEP) == STEP_WAITS;
}

/* The worker hears of a photo up to 20 ms after it is taken. */
CODE static uint32_t waiting(uint32_t id)
{
    uint32_t i = id % NOTED, is = GET(photos[i].verdict);
    if (is != NONE && photos[i].id == id)
        return is == WAIT || is == DROP;
    return GET(opened) != GET(closed) && (int32_t)(id - GET(first)) >= 0 && FA_LATEST() - id < NEW;
}

/* The task of a step before the file, about to take its next photo: from the front of its list, old ones go. The last one always stays: the step before
 * may still be busy with it, and the step must have one to go on with. The photo to go on with; 0: none, or not yet. */
CODE static uintptr_t choose(uintptr_t queue, uintptr_t stage)
{
    uintptr_t job;
#if FB_LOG
    uint32_t waits = FA_COUNT(queue);
    if (GET(opened) != 0u && waits > queued >> 8 && !FA_PEEK(queue, &job) && job)
        queued = waits << 8 | (WORD(WORD(job + JOB_OWNER) + OWNER_STEPS) == USUAL_STEPS ? WORD(job + JOB_STEP) & 0xffu : 0xffu);
#endif
    while (GET(opened) != 0u && FA_COUNT(queue) >= 2u && !FA_PEEK(queue, &job) && job) {
        uintptr_t owner = WORD(job + JOB_OWNER);
        uint32_t id = WORD(owner + OWNER_ID);
        if (verdict(id) != DROP || !untouched(job, owner) || GET(leaving[left % LEAVING].state) != FREE)
            break;
        if (FA_REMOVE(WORD(owner + OWNER_FILE), 0u, 0u) & 1u) {
#if FB_LOG
            PUT(one.since, GET(one.since) + 1u);
#endif
            return job; /* no memory for the message: it is developed, and deleted later */
        }
        PUT(photos[id % NOTED].verdict, GONE);
#if FB_LOG
        PUT(one.burst, GET(opened));
        PUT(one.sent, GET(one.sent) + 1u);
        PUT(one.since, 0u);
#endif
        (void)FA_PICK(queue, &job);
        *(volatile uint32_t *)(owner + OWNER_STEPS) = (uint32_t)(uintptr_t)ending;
        *(volatile uint32_t *)(owner + OWNER_LENGTH) = sizeof ending / sizeof *ending;
        *(volatile uint32_t *)(job + JOB_STEP) = 0u;
#if FB_LOG
        (void)__atomic_fetch_add(&early, 1u, __ATOMIC_RELAXED);
#endif
        leave(job);
    }
    if (!FA_COUNT(queue) || FA_PEEK(queue, &job) || !job)
        return 0u;
    uintptr_t owner = WORD(job + JOB_OWNER);
    uint32_t id = WORD(owner + OWNER_ID);
    if (GET(opened) != 0u && waiting(id) && untouched(job, owner)) {
        if (pause.job != job || pause.id != id)
            pause.at = GET(focus_bracket_state.ticks);
        pause.queue = queue;
        pause.stage = stage;
        pause.job = job;
        pause.id = id;
        PUT(pause.on, 1u); /* last: from here on it may be the worker's */
        return 0u;
    }
#if FB_LOG
    if (GET(one.sent) && WORD(job + JOB_STEP) == STEP_WAITS)
        PUT(one.since, GET(one.since) + 1u);
#endif
    return job;
}

/* A step is done with a photo and Canon would begin the first of its list. 1: not yet. */
CODE uint32_t focus_ahead_next(uintptr_t queue, uintptr_t stage)
{
    return !choose(queue, stage) && FA_COUNT(queue);
}

/* A photo has come to ColorReg's list. The one to begin with now; 0: it has one, or stands still. */
CODE uintptr_t focus_ahead_came(uintptr_t queue, uintptr_t stage)
{
    uint32_t on = 1u;
    if (!__atomic_compare_exchange_n(&pause.on, &on, 0u, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE) && FA_COUNT(queue) != 1u)
        return 0u;
    return choose(queue, stage);
}

/* The worker: ColorReg goes on, with a photo that is kept, or one to drop when no other comes any more to look at it (then it is deleted later). */
CODE static void wake(uint32_t now)
{
    uint32_t on = 1u;
    if (!GET(pause.on))
        return;
    uint32_t is = verdict(pause.id); /* ColorReg may change it while it is read, then the next line fails or it is looked at again */
    if (is == WAIT || (is == DROP && GET(opened) != GET(closed) && now - pause.at <= NO_MORE))
        return;
    if (!__atomic_compare_exchange_n(&pause.on, &on, 0u, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        return;
    if (FA_START(pause.queue, pause.stage, START, pause.job, 0u, 0u))
        PUT(pause.on, 1u); /* no memory for the message: in 20 ms */
#if FB_LOG
    else if (GET(one.sent))
        PUT(one.since, GET(one.since) + 1u);
#endif
}

#if FB_LOG
/* shortcut: for tests in the camera, with the notes of the speed of bursts (tools/burst_log.py), and to go with them: the last two bursts. */
CODE static void note(uint32_t ticks)
{
    if (shots < SHORT) {
        taken = dropped = refused = most = shots = queued = 0u;
        PUT(early, 0u);
        return;
    }
    volatile uint32_t *to = &focus_bracket_state.notes[NOTES];
    for (uint32_t i = 0u; i < 6u; ++i)
        to[32u + i] = to[i];
    to[0] = 0xa4ead000u | chosen();
    to[1] = taken;
    to[2] = dropped | __atomic_exchange_n(&early, 0u, __ATOMIC_RELAXED) << 16;
    to[3] = refused | shots << 16;
    to[4] = most | queued << 16; /* the longest list before a step, and which step (5 ColorReg, 6 PreDevelop, 7 Develop, 8 DistCorrect, 9 Encode) */
    to[5] = (ticks & 0xffffu) | (GET(one.burst) == GET(opened) ? ((GET(one.sent) - GET(one.over)) & 255u) | (GET(one.since) > 255u ? 255u : GET(one.since)) << 8 : 0u) << 16;
    taken = dropped = refused = most = shots = queued = 0u;
    (void)__atomic_fetch_add(&focus_bracket_state.noted, FB_NOTES, __ATOMIC_ACQ_REL);
}
#endif

static uint32_t judged; /* worker only: no burst is on and each photo has its verdict */

/* The verdicts of the burst that is on, or has just ended. */
CODE static uint32_t judge(uint32_t now, uint32_t down)
{
    static uint32_t mine, next, waits, active, stopped, kept, since, till, ended, cap, changed;
    uint32_t open = GET(opened);
    judged = 0u;
    if (open != mine) {
        for (; waits != next; ++waits)
            PUT(photos[waits % NOTED].verdict, KEEP); /* a new burst within 20 ms after the last: none may wait for ever */
        mine = open;
        next = waits = GET(first);
        active = 1u;
        stopped = kept = 0u;
        ended = changed = now;
        cap = GET(most_kept);
    }
    if (!active) {
        if (GET(closed) == mine)
            settle();
        judged = GET(closed) == mine;
        return now - ended;
    }
    uint32_t over = GET(closed) == mine, end = over ? GET(last) : FA_LATEST(), time = GET(limit);
    for (; (int32_t)(end - next) >= 0; ++next) {
        uint32_t i = next % NOTED;
        PUT(photos[i].verdict, NONE);
        photos[i].id = next;
        photos[i].at = now;
        PUT(photos[i].verdict, WAIT);
        if (!stopped)
            till = now;
        if (!over && GET(half))
            (void)change(&state, EMPTY, WAITING);
#if FB_LOG
        ++shots;
#endif
    }
    if (GET(half) && !kept && !stopped && GET(fully)) {
        kept = 1u;
        since = now - time;
    }
    if (!stopped && (over || !(GET(half) && !kept ? focus_ahead_filling() : down))) {
        stopped = 1u;
        ended = now;
        if (!GET(half) && !kept) {
            kept = 1u; /* a burst that ended by itself, too: the last seconds before its last photo */
            since = till - time;
        }
    }
    if (!kept && !stopped) {
        uint32_t room = PHOTOS_FIT, wait = next - waits;
        if (room < TIGHT && wait > LEAST && now - changed >= EASE) {
            cap = wait - wait / 4u < LEAST ? LEAST : wait - wait / 4u;
            changed = now;
        } else if (room > 2u * TIGHT && cap < GET(most_kept) && now - changed >= 2u * EASE) {
            ++cap;
            changed = now;
        }
    }
    for (; waits != next; ++waits) {
        uint32_t i = waits % NOTED, is;
        if (kept)
            is = (int32_t)(photos[i].at - since) > 0 ? KEEP : DROP;
        else if (stopped || (int32_t)(now - photos[i].at) >= (int32_t)time || next - waits > cap)
            is = DROP;
        else
            break;
        unwanted += is == DROP;
        PUT(photos[i].verdict, is);
    }
    if (over || (stopped && now - ended > LATE))
        active = 0u;
    return now - ended;
}

CODE void focus_ahead_step(uint32_t down)
{
    uint32_t ticks = judge(GET(focus_bracket_state.ticks), down), next = asked, end = GET(tail);
    refill(judged);
    let_go();
    wake(GET(focus_bracket_state.ticks));
    for (uint32_t i = 0u; i < AT_ONCE && next != end && verdict(held[next % HELD].id) != WAIT; ++i) {
        PUT(asked, next + 1u); /* first: the stage may be quicker */
        if (FA_POST(held[next % HELD].job)) {
            PUT(asked, next); /* no memory for the message: again in 20 ms */
            break;
        }
        ++next;
    }
#if FB_LOG
    static uint32_t work, since;
    uint32_t now = taken + dropped + shots + GET(early) + GET(head);
    if (now != work || GET(closed) != GET(opened) || GET(head) != end) {
        work = now;
        since = ticks;
    } else if ((taken || shots) && ticks - since > IDLE) {
        note(since);
    }
#else
    (void)ticks;
#endif
}
