/* Opt-in --focus-bracket: the learned tracker of the next camera (menu line "R6 III autofocus").
 *
 * While the camera follows something it has no name for, Canon's library of the R5 only compares pictures. The next one also learns: a run of the engine with model
 * 21 makes a map of the picture, its middle (5 x 5 places of 16 values) is what the subject looks like; that goes into model 22, which then finds it in the
 * following pictures. Model 20 gives the outline of the thing at a point. They need the newer program of the engine (focus_engine.c).
 *
 * What is found moves the focus, at the two places where the next camera asks for it: where the library says where the thing without a name is now, and where it
 * would go by colour. If the tracker has no answer for this picture, Canon's own way goes on, and the next search begins where that is. The answers do not come as
 * finds: Canon's library sees a run that found nothing, of a kind it does not know (0x16, the number the next camera has for it) and so leaves alone everywhere.
 *
 * The order of the runs is that of the next camera: the tracker, people, one other kind in turn. The first one counts: the library moves the thing it follows when the first run of a picture has ended (4ABFC, there 693BC). Canon's row for this state is people and two of the others.
 * As there: the crop (four thirds as wide as high, its surface five times that of the subject; at the picture's edge it is cut and the rest stays empty), the
 * outline's size when the subject has grown, the choice among the finds, what is not taken (outside the usable part of the picture, or at another distance than the
 * subject), the least size and score. Not as there: the outline takes the place of the other kind in every fifth picture (there it is a fourth run, the R5 has
 * three; five, so that no kind is left out for ever); lost birds are not looked for with it.
 *
 * Its memory is a gap in Canon's map that nothing was ever seen to use (test version 118). It is tested first, and the models in it are summed up all the time:
 * a word that changes ends it all. The files are the user's own and in no build: B:/R5AF20.BIN to 22; all words of one together give MAGIC.
 * Log: only a build with FB_LOG writes B:/R5TRK1.BIN to 4, 8 s after the last run. Every build writes the last one when Canon finds a fault (focus_tracker_caught). */
#include "crop_store.h"
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#define SETTLE() __asm__ volatile("dsb" ::: "memory")
#else
#define CODE
#define DATA
#define SETTLE() ((void)0)
#endif
#define A focus_store_api
#define WORD(address) (*(volatile uint32_t *)(uintptr_t)(address))
#define HALF(address) (*(volatile uint16_t *)(uintptr_t)(address))
#define BYTE(address) (*(volatile uint8_t *)(uintptr_t)(address))
#define GET(what) __atomic_load_n(&(what), __ATOMIC_SEQ_CST)
#define PUT(what, value) __atomic_store_n(&(what), (value), __ATOMIC_SEQ_CST)
#define CARD_READY 0xe07e4861u
#define CLOCK 0xe07cee49u /* us */
#define FD_MIN 3
#define MAGIC 0x52354146u
/* The memory, outside the cache. */
#define ROOM 0x4e3cbc00u
#define MODEL_BYTES 0x1d600u
#define MODEL(n) (ROOM + MODEL_BYTES * ((n) - 20u))
#define MAP (ROOM + 3u * MODEL_BYTES)
#define MAP_BYTES 0x5a00u /* 16 maps of 30 rows of 48; 40 of a row are used, one for 8 pixels */
#define ENDS (ROOM + 0x5dc00u) /* what the engine found, until the library asks: model, time, the run (128 bytes), the list */
#define END_BYTES 0x280u
#define ENDS_KEPT 8u
#define ENDS_READ 4u /* of these at most, so that the engine never writes in one that is being read */
#define ROWS_AT (ROOM + 0x60000u)
#define ROWS 2048u /* of 8 words; the first is the head */
#define ROOM_BYTES 0x70000u
#define CHUNK 0x8000u /* bytes for one tick of the worker */
#define LOOK 0x1a920u /* in model 22 */
#define LOOK_BYTES 6400u
#define CANON_1 0x47061800u
#define NOTHING 1u
/* Canon's detection library, in its memory. */
#define LIBRARY(type, at) ((type)(uintptr_t)((at) | 1u))
#define MAKE 0x4dcfeu   /* what the engine needs, from the library's plan of a run */
#define TIME_OF 0x53762u /* of a picture, ms */
#define SCALED 0x68350u /* a crop from the picture's pixels to those of the places, 640 x 480 */
#define SIZE_OF 0x52a36u /* of the places */
#define TO_PICTURE 0x682dau /* a box with its middle, from the places' pixels to those of the picture */
#define LIMITS 0x511a4u /* first and last column and row of a part of the picture; all of it if there is no part */
#define COMMON 0x5209cu /* of two parts */
#define MIDDLE 0x67c8eu /* a part as a box with its middle */
#define CLIPPED 0x52122u /* what two boxes have in common */
#define MOVED 0x68220u /* a place and size with the camera's movement */
#define DISTANCES 0x5ec14u /* of a picture; 0: none */
#define PARTS_IN 0x69110u /* how many of 100 cells of a box are of which kind; 0: too few are known */
#define PARTS 0x6941eu
#define USABLE 0x1727fcu /* parts of the picture: for boxes; + 0x10: for places */
#define PICTURE HALF(0x20c72u) /* the one that is worked on */
#define ROOT 0x684e0u
#define SINE 0x6855au   /* 1000 x the cosine of whole degrees */
#define FOLLOWING WORD(0x20ce0u) /* the thing without a name: +4 place, +8 size */
#define TURNED HALF(0x20f64u) /* how the camera is held, as Canon's 52F60 gives it; the next half-words but one are settings */
#define WAITING (WORD(WORD(0x20f5cu) + 0x124u) == 0xf0u) /* the autofocus does not run */
#define UPRIGHT(turned) (0x9cu >> 2u * (turned) & 3u) /* as the library counts for its models: 0, 3, 1, 2 */
#define STATE 0x7d24u
#define TARGET 0x7ce0u
/* What the engine needs, as the library hands it over; Canon's copy of it for the run that goes on. */
#define NOW 0x1822c8u
#define FOUND_1 0xccb20u
#define FOUND_2 0xccd0cu
#define FOUND_MOST 35u
#define IN 5u /* one picture of so many is for the outline as well */
#define FOUND_BYTES 14u
#define PREPARED 0x182200u /* the copy for the step that makes the picture for the engine */
_Static_assert(3u * MODEL_BYTES + MAP_BYTES == 0x5dc00u && 0x5dc00u + ENDS_KEPT * END_BYTES <= 0x60000u && END_BYTES >= 0x90u + 2u + FOUND_MOST * FOUND_BYTES && 0x60000u + ROWS * 32u == ROOM_BYTES && ROOM_BYTES % CHUNK == 0u, "it all fits");
/* The engine. */
#define KIND_OF_RUN WORD(0xd24c7138u)
#define EXTRA 0xd24c7190u
#define LEARN 0x1e28ffffu /* 40 x 30 places, and "give the map" */
#define SEARCH_KIND 0x16u
#define LEAST 0x12u
#define COLUMN 17u /* of the map: the middle of the crop is the middle of the subject. 5 of 40 columns and of 30 rows, and one more for a turned camera */
#define ROW 12u
#define FB_SLEEP(ms) ((void (*)(uint32_t))FB_SLEEP_MS)(ms)
#define CANON_MOST 0x100884u /* Canon's own count for malloc (its record at 10086C): the most bytes ever in use */
#define PIECE 512u
#define CAUGHT_ROWS 15u /* the first rows of the log, taken by focus_tracker_caught: with the head just one PIECE, so they are on the card with the first write */
#define CAUGHT_WAIT 100u /* times 20 ms */
#define FILES 4u
#define QUIET 400u /* ticks of 20 ms */

typedef uint32_t (*call_1)(uint32_t);
typedef uint32_t (*call_2)(uint32_t, uint32_t);
typedef uint32_t (*call_3)(uint32_t, uint32_t, uint32_t);
typedef uint32_t (*call_7)(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t);
typedef uint32_t (*call_4)(uint32_t, uint32_t, uint32_t, uint32_t);

enum { OFF, TESTING, BAD, LOADING, NO_FILE, READY, WORKS, CHANGED };
static const char states[8][20] DATA = {"Disable", "Memory test", "Memory not usable", "Loading", "No files", "Ready", "Works", "Memory changed"};
static const char model_name[] DATA = "B:/R5AF20.BIN", drive[] DATA = CROP_STORE_DRIVE;
static const char paths[FILES][16] DATA = {"B:/R5TRK1.BIN", "B:/R5TRK2.BIN", "B:/R5TRK3.BIN", "B:/R5TRK4.BIN"};
static const uint8_t others[4] DATA = {1u, 4u, 2u, 5u}; /* places in Canon's row; with "People" and "Auto" 4, 8, 6, 10, the order of the next camera */
/* Where the 16 values of a place are in the model: groups of eight, in them pairs. */
static const uint8_t places[16] DATA = {0x00, 0x09, 0x12, 0x1b, 0x24, 0x2d, 0x36, 0x3f, 0xc0, 0xc9, 0xd2, 0xdb, 0xe4, 0xed, 0xf6, 0xff};

static uint32_t state, at, wrong, sums[3], summing;
static uint32_t rows, saving;
#if FB_LOG
static uint32_t last_run, files;
#endif
static uint32_t caught; /* 3: being written down; 1: Canon has found a fault, the log is wanted now; 2: it is on the card */
static uint32_t turn, own[6], own_row; /* the library's task */
static uint32_t running, began;        /* the engine's */
static uint32_t came, taken;           /* ends of runs: the engine's, the library's */
static uint32_t now_run, now_found;    /* the one that is looked at */
/* What is known of the subject, as the next camera keeps it: written where the library plans a run and where the engine's answer comes, one after the other. */
static struct {
    uint32_t target, learned, fresh, turned; /* fresh: the look has to go into model 22 */
    uint32_t image, place, size, found, score;
    uint32_t searches, outline_image, outline;
    uint32_t first, grown;
    uint32_t in_crop;       /* its size in the crop's pixels, 320 x 240, when it was learned */
    uint32_t kind;          /* of the thing */
    uint32_t crop, crop_size; /* of the search */
} it;
static struct { uint32_t image, at; } cut[4]; /* where in the engine's picture a crop begins that the picture's edge has cut */

CODE static uint32_t divided(uint32_t a, uint32_t b) /* no divide instruction here */
{
    uint32_t q = 0u, r = 0u;
    if (!b)
        return 0u;
    for (uint32_t i = 32u; i--;) {
        r = r << 1 | (a >> i & 1u);
        if (r >= b) {
            r -= b;
            q |= 1u << i;
        }
    }
    return q;
}

CODE static uint32_t low(uint32_t pair) { return pair & 0xffffu; }
CODE static uint32_t pair(uint32_t x, uint32_t y) { return (x & 0xffffu) | y << 16; }
CODE static uint32_t clock(void) { return ((uint32_t (*)(void))CLOCK)(); }

/* Any task. */
CODE static void write_down(uint32_t kind, uint32_t image, uint32_t a, uint32_t b, uint32_t c, uint32_t d, uint32_t e, uint32_t f)
{
    uint32_t n = __atomic_fetch_add(&rows, 1u, __ATOMIC_ACQ_REL);
    if (GET(saving) || n >= ROWS - 1u) /* full: the rest is not kept, the beginning matters most */
        return;
    volatile uint32_t *row = &WORD(ROWS_AT + 32u * (n + 1u));
    const uint32_t is[8] = {clock(), kind | image << 16, a, b, c, d, e, f};
    for (uint32_t i = 0u; i < 8u; ++i)
        row[i] = is[i];
}

CODE static uint32_t usable(void)
{
    return (GET(state) == READY || GET(state) == WORKS) && focus_engine_newer();
}

/* The library asks for the row of runs, two pictures of three; place: 3 x picture + run. 0: as Canon. */
CODE uint32_t focus_tracker_row(uint32_t canon, uint32_t following, uint32_t place)
{
    if (place == 0u || place == 3u) {
        own_row = following == 6u && usable();
        if (own_row) {
            own[place] = WORD(canon + 4u * others[(turn + 1u) & 3u]); /* the tracker takes its place; if it has nothing to do this is looked for */
            own[place + 1u] = WORD(canon + 4u * place);
            own[place + 2u] = WORD(canon + 4u * others[turn & 3u]);
            ++turn;
        }
    }
    return own_row ? (uint32_t)(uintptr_t)own : 0u;
}

CODE static uint32_t followed(void)
{
    uint32_t data = WORD(0x20d04u);
    return WORD(data + STATE) == 2u ? WORD(data + TARGET) : 0u;
}

/* The crop around the subject: x and y of its middle, width and height. */
CODE static uint32_t crop_size(uint32_t image)
{
    uint32_t w = low(it.size), h = it.size >> 16, all = w * h, first = low(it.first) * (it.first >> 16);
    if (it.outline && image) {
        uint32_t since = LIBRARY(call_1, TIME_OF)(it.image) - LIBRARY(call_1, TIME_OF)(it.outline_image);
        if (it.image == it.outline_image || since < 200u) {
            it.grown |= all && first && divided(100u * all, first) >= 196u;
            if (it.grown) {
                w = low(it.outline);
                h = it.outline >> 16;
            }
        }
    }
    uint32_t side = LIBRARY(call_1, ROOT)(15u * w * h >> 2);
    side = side < 60u ? 60u : side;
    uint32_t over = side - 3u * divided(side, 3u);
    side = side - over + (over > 1u ? 3u : 0u);
    return pair(4u * divided(side, 3u), side);
}

CODE static uint32_t rounded(uint32_t a, uint32_t b)
{
    return divided(2u * a + b, 2u * b);
}

/* The crop around a place, in the picture's pixels, and where it goes in the engine's 320 x 240: all of it, unless the edge of the picture cuts it. */
CODE static void make_crop(uint32_t to, uint32_t place, uint32_t size)
{
    volatile uint32_t all = 0u;
    volatile uint16_t box[4];
    uint32_t lost[2], left[2], start[2], length[2];
    (void)LIBRARY(call_2, SIZE_OF)((uint32_t)(uintptr_t)&all, WORD(to + 0x1cu));
    for (uint32_t i = 0u; i < 2u; ++i) {
        int32_t middle = (int32_t)(place >> 16u * i & 0xffffu), long_ = (int32_t)(size >> 16u * i & 0xffffu), end = (int32_t)(all >> 16u * i & 0xffffu);
        int32_t first = middle - (long_ >> 1), last = middle + ((long_ - 1) >> 1);
        lost[i] = first < 0 ? (uint32_t)-first : 0u;
        first = first < 0 ? 0 : first;
        int32_t after = end > last ? 0 : last - end; /* one less than there is, as there */
        last = end > last ? last : end - 1;
        left[i] = (uint32_t)(long_ - after) - lost[i];
        box[2u + i] = (uint16_t)(last - first + 1);
        box[i] = (uint16_t)(first + (box[2u + i] >> 1));
    }
    (void)LIBRARY(call_4, TO_PICTURE)((uint32_t)(uintptr_t)box, (uint32_t)(uintptr_t)box, pair(WORD(to + 0x14u), WORD(to + 0x18u)), all);
    for (uint32_t i = 0u; i < 2u; ++i) {
        uint32_t end = low(WORD(to + 0x14u + 4u * i));
        start[i] = box[i] < box[2u + i] >> 1 ? 0u : (uint32_t)(box[i] - (box[2u + i] >> 1));
        length[i] = box[2u + i];
        if (!i) {
            start[0] = ((start[0] & 1u) + (start[0] >> 1)) << 1;
            length[0] &= ~1u;
        }
        if (start[i] + length[i] > end)
            length[i] = end - start[i];
    }
    if (!low(length[0]) || !low(length[1]))
        return; /* Canon's stays */
    uint32_t x = divided(320u * lost[0], low(size)), y = divided(240u * lost[1], size >> 16);
    uint32_t w = divided(320u * left[0], low(size)) & ~1u, h = divided(240u * left[1], size >> 16);
    x = ((x & 1u) + (x >> 1)) << 1;
    WORD(to + 0x68u) = 1u;
    WORD(to + 0x6cu) = pair(start[0], start[1]);
    WORD(to + 0x70u) = pair(length[0], length[1]);
    WORD(to + 0x74u) = w + x > 320u ? 320u - x : w;
    WORD(to + 0x78u) = h + y > 240u ? 240u - y : h;
    uint32_t n = HALF(to) & 3u;
    cut[n].image = HALF(to);
    cut[n].at = pair(x, y);
}

CODE static uint32_t begins(uint32_t image)
{
    return cut[image & 3u].image == image ? cut[image & 3u].at : 0u;
}

/* E0A721EE, Canon makes the engine's picture: to: x and y there of what it takes from the camera's. It says top left, or the middle; only a run of ours is changed. */
CODE void focus_tracker_put(uint32_t to)
{
    uint32_t model = WORD(PREPARED + 0x5cu), at_ = begins(HALF(PREPARED));
    if ((model != MODEL(21u) && model != MODEL(22u)) || WORD(PREPARED + 0x68u) != 1u)
        return;
    WORD(to) = low(at_);
    WORD(to + 4u) = at_ >> 16;
}

/* 4775A, the library has planned a run (run: its number at +2, kind +4, crop +8 to +0x14) and has it made into what the engine needs. */
CODE void focus_tracker_plan(uint32_t to, uint32_t run)
{
    if (usable())
        focus_tracker_take();
    uint32_t number = BYTE(run + 2u), thing = FOLLOWING, image = HALF(run), turned = TURNED & 3u, model;
    uint32_t target = own_row && (number == 0u || number == 2u) && usable() ? followed() : 0u;
    uint32_t same = target && thing && it.target == target && it.kind == WORD(thing) && (!it.learned || it.turned == turned);
    if (!target || !thing || !low(WORD(thing + 8u)) || !(WORD(thing + 8u) >> 16) || (number == 2u && (!same || !it.learned || it.found != 2u || ++it.searches < IN))) {
        (void)LIBRARY(call_2, MAKE)(to, run);
        return;
    }
    uint32_t place = WORD(thing + 4u), size = WORD(thing + 8u), crop = 0u, crop_is = 0u;
    if (number == 2u) {
        model = 20u;
        it.searches = 0u;
    } else {
        if (!same) {
            for (uint32_t i = 0u; i < sizeof it / 4u; ++i)
                ((volatile uint32_t *)&it)[i] = 0u;
            it.target = target;
            it.kind = WORD(thing);
        }
        if (!it.learned || it.found != 2u || it.score <= LEAST) { /* else it is where it was found last */
            it.place = place;
            it.size = size;
            it.image = image;
        }
        model = it.learned ? 22u : 21u;
        it.crop = crop = it.place;
        it.crop_size = crop_is = crop_size(it.learned ? image : 0u);
    }
    WORD(run + 8u) = model == 20u ? 0u : 9u; /* 9 as the next camera; the library asks for 0 and 8 only */
    WORD(run + 0xcu) = crop;
    WORD(run + 0x10u) = crop_is;
    WORD(run + 0x14u) = 100u;
    (void)LIBRARY(call_2, MAKE)(to, run);
    WORD(run + 4u) = SEARCH_KIND; /* Canon's list of the plans */
    WORD(to + 0x5cu) = MODEL(model);
    WORD(to + 0x60u) = MAP;
    WORD(to + 0x64u) = model == 21u ? 2u : 0u; /* 2: no lists */
    WORD(to + 0x7cu) = (WORD(to + 0x7cu) & ~0xffu) | SEARCH_KIND;
    if (model != 20u)
        make_crop(to, crop, crop_is);
    if (model == 21u) {
        volatile uint32_t all = 0u;
        volatile uint16_t box[6];
        (void)LIBRARY(call_2, SIZE_OF)((uint32_t)(uintptr_t)&all, WORD(to + 0x1cu));
        (void)LIBRARY(call_4, SCALED)((uint32_t)(uintptr_t)box, to + 0x68u, pair(WORD(to + 0x14u), WORD(to + 0x18u)), all);
        it.in_crop = pair(rounded(low(it.size) * WORD(to + 0x74u), box[4]), rounded((it.size >> 16) * WORD(to + 0x78u), box[5]));
        uint32_t settings = WORD(0x20f5cu);
        write_down(0x92u, image, WORD(settings + 0x1acu), WORD(settings + 0x1f0u), WORD(settings + 0x1f8u), WORD(settings + 0x100u), WORD(USABLE + 4u), WORD(USABLE + 0x14u));
    }
#if FB_LOG
    PUT(last_run, GET(focus_bracket_state.ticks));
#endif
    write_down(model, image, place, size, crop, crop_is, it.in_crop, (target & 0xffffu) | turned << 16 | WAITING << 18 | (low(begins(image)) >> 2 & 127u) << 19 | begins(image) >> 18 << 26); /* the last two: where the crop goes, by 4 */
}

/* The look from the map into model 22, turned back if the camera was held upright. */
CODE static void learn_look(void)
{
    uint32_t t = UPRIGHT(it.turned);
    for (uint32_t c = 0u; c < 16u; ++c) {
        uint32_t base = places[c] & 7u, group = MODEL(22u) + LOOK + 200u * (places[c] >> 3);
        for (uint32_t i = 0u, q = 0u, r = 0u; i < 25u; ++i) {
            uint32_t column = COLUMN + (t == 0u ? r : t == 1u ? 5u - q : t == 2u ? 5u - r : q);
            uint32_t row = ROW + (t == 0u ? q : t == 1u ? r : t == 2u ? 5u - q : 5u - r);
            uint32_t value = BYTE(MAP + 1440u * c + 48u * row + column);
            uint32_t to = i < 16u ? 48u * (base >> 1) + 16u * (base & 1u) + i : i < 24u ? 48u * (base >> 1) + 8u * (base & 1u) + i + 16u : 192u + base;
            BYTE(group + to) = (uint8_t)(value > 0x7fu ? 0x7fu : value);
            if (++r == 5u) {
                r = 0u;
                ++q;
            }
        }
    }
    SETTLE();
}

/* E0A57ABE, before the engine starts; all of Canon's is set. run: what it was given. */
CODE uint32_t focus_tracker_start(uint32_t run)
{
    uint32_t address = WORD(run + 0x5cu);
    running = address == MODEL(20u) ? 20u : address == MODEL(21u) ? 21u : address == MODEL(22u) ? 22u : 0u;
    if (!running)
        return address;
    if (!usable()) { /* planned before the menu line went off or the engine began anew: Canon's model 1, and still nothing for the library */
        running = NOTHING;
        return CANON_1;
    }
    if (running == 21u) {
        KIND_OF_RUN = LEARN;
    } else {
        uint32_t extra = it.in_crop;
        if (running == 20u) /* the point, in the pixels of the whole picture */
            extra = pair((low(it.place) + 1u) >> 1, ((it.place >> 16) + 1u) >> 1);
        else if (it.fresh)
            learn_look();
        WORD(EXTRA) = extra;
        WORD(EXTRA + 4u) = WORD(EXTRA + 8u) = WORD(EXTRA + 12u) = 0u;
    }
    began = clock();
    return address;
}

CODE static uint32_t mean(uint32_t w, uint32_t h) /* a size as one number, as Canon: near the root of its surface */
{
    w += h >> 1;
    h += w >> 1;
    return w * h <= 3u ? 1u : LIBRARY(call_1, ROOT)(w * h);
}

CODE static uint32_t ratio(uint32_t a, uint32_t b) /* 100 or more */
{
    return !a || !b ? 10000u : a > b ? divided(100u * a, b) : divided(100u * b, a);
}

/* 0 at the edge, 1000 in the middle. */
CODE static uint32_t near(int32_t from_edge, uint32_t length)
{
    int32_t other = (int32_t)length - from_edge - 1;
    int32_t d = from_edge < other ? from_edge : other;
    return d <= 0 ? 0u : 1000u - LIBRARY(call_1, SINE)(divided(180u * (uint32_t)d, length - 1u));
}

/* a x b / c to the nearest whole number, a of either sign. */
CODE static int32_t share(int32_t a, uint32_t b, uint32_t c)
{
    return a < 0 ? -(int32_t)rounded((uint32_t)-a * b, c) : (int32_t)rounded((uint32_t)a * b, c);
}

/* From the engine's picture to the camera's: to: place and size. 0: it is outside. */
CODE static uint32_t where(volatile uint32_t to[2], uint32_t x, uint32_t y, uint32_t w, uint32_t h)
{
    volatile uint32_t all = 0u;
    volatile uint16_t box[6];
    (void)LIBRARY(call_2, SIZE_OF)((uint32_t)(uintptr_t)&all, WORD(now_run + 0x1cu));
    if (WORD(now_run + 0x68u) != 1u) {
        uint32_t times = low(all) > 320u ? 2u : 1u;
        to[0] = pair(times * x, times * y);
        to[1] = pair(times * w, times * h);
        return 1u;
    }
    uint32_t from = begins(HALF(now_run)), wide = WORD(now_run + 0x74u), high = WORD(now_run + 0x78u);
    if (!wide || !high)
        return 0u;
    (void)LIBRARY(call_4, SCALED)((uint32_t)(uintptr_t)box, now_run + 0x68u, pair(WORD(now_run + 0x14u), WORD(now_run + 0x18u)), all);
    int32_t left = box[2] + share((int32_t)(x - low(from)), box[4], wide), up = box[3] + share((int32_t)(y - (from >> 16)), box[5], high);
    if (left < 0 || up < 0)
        return 0u;
    to[0] = pair((uint32_t)left, (uint32_t)up);
    to[1] = pair(rounded(w * box[4], wide), rounded(h * box[5], high));
    return 1u;
}

CODE static uint32_t find_at(volatile uint32_t to[2], uint32_t find) /* the finds begin at half a word */
{
    return where(to, HALF(find), HALF(find + 2u), HALF(find + 4u), HALF(find + 6u));
}

/* Is a place in the part of the picture that may be used? all: the picture's size. */
CODE static uint32_t inside(uint32_t place, uint32_t all)
{
    volatile uint16_t ends[4];
    (void)LIBRARY(call_4, LIMITS)((uint32_t)(uintptr_t)ends, low(all), all >> 16, USABLE + 0x10u);
    return low(place) >= ends[0] && low(place) <= ends[1] && place >> 16 >= ends[2] && place >> 16 <= ends[3];
}

/* The cell of the distance map for a pixel. */
CODE static int32_t cell(uint32_t pixel, uint32_t from, uint32_t length)
{
    int32_t d = (int32_t)(16u * pixel) - (int32_t)from;
    return d >= 0 ? (int32_t)divided((uint32_t)d, length) : -(int32_t)divided((uint32_t)-d + length - 1u, length);
}

/* Is what a box shows at another distance than the subject? Its cells are counted, the edge left out: at least 7 of 10 of those that are known, and enough known. */
CODE static uint32_t elsewhere(uint32_t image, uint32_t place, uint32_t size)
{
    uint32_t map = LIBRARY(call_1, DISTANCES)(image), twice = 0u, in = 0u, out = 0u, unknown = 0u;
    if (!map || BYTE(map + 0x10u) != 1u || !HALF(map + 0x16u) || !HALF(map + 0x18u))
        return 0u;
    int32_t first[2], last[2], middle[2], cells[2] = {BYTE(map + 0x1au), BYTE(map + 0x1bu)};
    for (uint32_t i = 0u; i < 2u; ++i) {
        uint32_t m = place >> 16u * i & 0xffffu, l = size >> 16u * i & 0xffffu, start = m < l >> 1 ? 0u : m - (l >> 1), from = HALF(map + 0x12u + 2u * i), length = HALF(map + 0x16u + 2u * i);
        first[i] = cell(start, from, length) + 1;
        last[i] = cell(low(l ? start + l - 1u : start), from, length) - 1;
        middle[i] = cell(low(start + (l >> 1)), from, length);
        int32_t n = last[i] - first[i] + 1;
        if (n < 3 || n > 5) {
            first[i] = middle[i] - (n < 3 ? 1 : 2);
            last[i] = middle[i] + (n < 3 ? 1 : 2);
            twice |= n < 3;
        }
        if (cells[i] - 1 < first[i])
            return 0u;
    }
    if (last[0] < 0 || last[1] < 0)
        return 0u;
    int32_t subject = (int16_t)HALF(map + 0x20u), most = subject + (int16_t)HALF(map + 0x22u), least = subject + (int16_t)HALF(map + 0x24u);
    for (int32_t y = first[1]; y <= last[1]; ++y)
        for (int32_t x = first[0]; x <= last[0]; ++x) {
            uint32_t counts = twice && x == middle[0] && y == middle[1] ? 2u : 1u, at_ = 0u, kind = 0u;
            if (x >= 0 && y >= 0 && x < cells[0] && y < cells[1]) {
                at_ = WORD(map + 0x34u) + 4u * (uint32_t)(y * cells[0] + x);
                kind = BYTE(at_ + 2u);
            }
            if (kind != 3u && kind != 4u)
                unknown += counts;
            else if ((int16_t)HALF(at_) >= least || (int16_t)HALF(at_) <= most)
                out += counts;
            else
                in += counts;
        }
    return in + out && 50u * (in + out + unknown) > 100u * unknown && divided(100u * out, in + out) >= 70u; /* 50: for a thing without a name */
}

/* The same question for an outline, with the inner 80 of 100 of the box and Canon's own counting. */
CODE static uint32_t beyond(uint32_t image, uint32_t place, uint32_t size)
{
    uint32_t map = LIBRARY(call_1, DISTANCES)(image), w = divided(80u * low(size), 100u), h = divided(80u * (size >> 16), 100u);
    volatile uint16_t is[10];
    volatile uint32_t few = 0u;
    if (!map || BYTE(map + 0x10u) != 1u)
        return 0u;
    uint32_t x = low(place), y = place >> 16, from = pair(x < w >> 1 ? 0u : x - (w >> 1), y < h >> 1 ? 0u : y - (h >> 1));
    if (LIBRARY(call_7, PARTS_IN)((uint32_t)(uintptr_t)is, 0u, (uint32_t)(uintptr_t)&few, from, pair(w, h), map + 4u, 0u))
        return low((uint32_t)is[0] + is[1] + is[6]) > 80u;
    if (!LIBRARY(call_4, PARTS)((uint32_t)(uintptr_t)is, from, pair(w, h), map + 4u))
        return 0u;
    return !is[2] && !is[3] && !is[4] && low((uint32_t)is[5] + is[7] + is[8]) != 100u;
}

CODE static uint32_t picture_size(void)
{
    volatile uint32_t all = 0u;
    (void)LIBRARY(call_2, SIZE_OF)((uint32_t)(uintptr_t)&all, WORD(now_run + 0x1cu));
    return all;
}

/* Model 20: the size of what is at the point, from the three finds nearest to it, each as much as its score; from one if there is only one. 0: none. */
CODE static uint32_t outline(uint32_t count)
{
    uint32_t nearest[3] = {0u, 0u, 0u}, far[3] = {0xffffu, 0xffffu, 0xffffu};
    uint32_t x = (low(it.place) + 1u) >> 1, y = ((it.place >> 16) + 1u) >> 1, all_of = picture_size(), most = WORD(WORD(0x20f5cu) + 0x100u);
    volatile uint32_t box[2];
    if (count == 1u) /* as there: the only one is taken as it is */
        return find_at(box, now_found + 2u) ? box[1] : 0u;
    for (uint32_t i = 0u; i < count; ++i) {
        uint32_t find = now_found + 2u + FOUND_BYTES * i;
        if (!find_at(box, find) || !BYTE(find + 8u) || low(box[1]) < 16u || box[1] >> 16 < 16u || low(box[1]) > low(most) || box[1] >> 16 > most >> 16 || !inside(box[0], all_of) || beyond(HALF(now_run), box[0], box[1]))
            continue;
        int32_t dx = (int32_t)(x - 4u - 8u * BYTE(find + 0xbu)), dy = (int32_t)(y - 4u - 8u * BYTE(find + 0xcu)); /* a byte further than in model 22's */
        uint32_t away = (uint32_t)(dx * dx + dy * dy) >> 2 & 0xffffu;
        for (uint32_t j = 0u; j < 3u; ++j)
            if (far[j] > away) {
                for (uint32_t k = 2u; k > j; --k) {
                    far[k] = far[k - 1u];
                    nearest[k] = nearest[k - 1u];
                }
                far[j] = away;
                nearest[j] = find;
                break;
            }
    }
    if (!nearest[2])
        return 0u;
    uint32_t all = 0u, w = 0u, h = 0u;
    for (uint32_t j = 0u; j < 3u; ++j) {
        uint32_t score = BYTE(nearest[j] + 8u);
        all += score;
        w += score * HALF(nearest[j] + 4u);
        h += score * HALF(nearest[j] + 6u);
    }
    return where(box, x, y, rounded(w, all), rounded(h, all)) ? box[1] : 0u;
}

/* E0A57B60, the engine is done; the library has not seen its lists. They are put aside until it asks: what is made of them needs the distances, which are the library's. */
CODE void focus_tracker_ended(void)
{
    uint32_t model = running, count = HALF(FOUND_1), to = ENDS + END_BYTES * (GET(came) % ENDS_KEPT);
    if (!model)
        return;
    running = 0u;
    if (model != NOTHING) {
        count = count > FOUND_MOST ? FOUND_MOST : count;
        WORD(to) = model;
        WORD(to + 4u) = clock() - began;
        for (uint32_t i = 0u; i < 0x80u; i += 4u)
            WORD(to + 0x10u + i) = WORD(NOW + i);
        HALF(to + 0x90u) = (uint16_t)count;
        for (uint32_t i = 0u; i < FOUND_BYTES * count; i += 2u)
            HALF(to + 0x92u + i) = HALF(FOUND_1 + 2u + i);
        SETTLE();
        PUT(came, GET(came) + 1u);
        if (GET(state) == READY)
            PUT(state, WORKS);
    }
    HALF(FOUND_1) = HALF(FOUND_2) = 0u; /* for the library: nothing */
}

/* One end of a run. */
CODE static void take(uint32_t from)
{
    now_run = from + 0x10u;
    now_found = from + 0x90u;
    uint32_t model = WORD(from), took = WORD(from + 4u), image = HALF(now_run), count = HALF(now_found), best = 0u, most = 0u, best_like = 0u, all = picture_size(), far = 0u;
    volatile uint32_t box[2], spot[2];
    if (model == 21u) {
        it.turned = TURNED & 3u;
        it.learned = it.fresh = 1u;
        /* The middle of the map's first four layers: is there anything in it? */
        uint32_t part = MAP + 48u * (ROW + 2u) + ((COLUMN + 2u) & ~3u);
        write_down(0x80u | model, image, took, WORD(part), WORD(part + 1440u), WORD(part + 2880u), WORD(part + 4320u), 0u);
        return;
    }
    if (model == 20u) {
        uint32_t size = outline(count);
        if (size) {
            uint32_t wide = (low(it.outline) + low(size)) >> 1; /* the new height is taken with this width, not with the old height: so it is there */
            it.outline = low(it.outline) && it.outline >> 16 ? pair(wide, (wide + (size >> 16)) >> 1) : size;
            it.outline_image = image;
        }
        write_down(0x80u | model, image, took, it.place, size, count, 0u, it.outline);
        return;
    }
    for (uint32_t i = 0u; i < count; ++i) {
        uint32_t find = now_found + 2u + FOUND_BYTES * i, score = BYTE(find + 8u);
        if (!find_at(box, find) || !inside(box[0], all))
            continue;
        if (elsewhere(image, box[0], box[1])) {
            ++far;
            continue;
        }
        uint32_t w = low(box[1]), h = box[1] >> 16, w_was = low(it.size), h_was = it.size >> 16;
        uint32_t off = divided(5u * (ratio(mean(w, h), mean(w_was, h_was)) * ratio(h * w_was, w * h_was) - 10000u), 100u);
        uint32_t like = off >= 5000u ? 5000u : 10000u - off;
        if (!where(spot, 4u + 8u * BYTE(find + 0xau), 4u + 8u * BYTE(find + 0xbu), 0u, 0u))
            continue;
        uint32_t cw = low(it.crop_size), ch = it.crop_size >> 16;
        uint32_t middle = divided(near((int32_t)(low(spot[0]) + (cw >> 1)) - (int32_t)low(it.crop), cw) * 255u, 1000u);
        middle = divided(middle * near((int32_t)((spot[0] >> 16) + (ch >> 1)) - (int32_t)(it.crop >> 16), ch), 1000u);
        uint32_t value = divided(divided(score * like, 10000u) * 75u + middle * 25u, 100u); /* 25: for a thing without a name */
        if (!best || value > most) {
            best = i + 1u;
            most = value;
            best_like = like;
        }
    }
    uint32_t place = 0u, size = 0u, score = 0u;
    if (best) {
        uint32_t find = now_found + 2u + FOUND_BYTES * (best - 1u);
        score = BYTE(find + 8u);
        (void)find_at(box, find);
        place = box[0];
        size = box[1];
        uint32_t new = divided(best_like * 38u * score, 2550000u), old = 100u - new;
        uint32_t w = divided(low(size) * new + low(it.size) * old, 100u), h = divided((size >> 16) * new + (it.size >> 16) * old, 100u);
        uint32_t settings = WORD(0x20f5cu), w_most = HALF(settings + 0x100u), h_most = HALF(settings + 0x102u); /* the largest thing that Canon follows */
        w = w > w_most ? w_most : w;
        h = h > h_most ? h_most : h;
        if (score > LEAST && !it.first)
            it.first = it.size; /* from before this find, as there */
        it.place = place;
        it.size = pair(w < 16u ? 16u : w, h < 16u ? 16u : h);
        it.image = image;
        it.score = score;
        it.found = 2u;
        it.fresh = 0u;
    } else {
        it.found = 1u; /* the next search is where Canon follows it */
    }
    write_down(0x80u | model, image, took, place, size, count | best << 8 | score << 16, best_like | most << 16, it.size | far << 28);
}

/* The library's task: all that came since. */
CODE void focus_tracker_take(void)
{
    uint32_t to = GET(came);
    if (to - taken > ENDS_READ)
        taken = to - ENDS_READ;
    for (; taken != to; ++taken)
        take(ENDS + END_BYTES * (taken % ENDS_KEPT));
}

/* What the tracker says for a picture; to: the box, its score. As the next camera: found in this very picture, its middle in the usable part, enough of it in the picture. */
CODE static uint32_t answer(uint32_t image, uint32_t thing, volatile uint32_t to[3])
{
    if (!usable() || !thing || !it.learned || it.image != image || it.target != followed() || it.kind != WORD(thing) || it.found != 2u || it.score <= LEAST)
        return 0u;
    volatile uint32_t all[3] = {0u, 0u, 0u}, part[2] = {0u, 0u}, box[2] = {it.place, it.size};
    (void)LIBRARY(call_2, SIZE_OF)((uint32_t)(uintptr_t)&all[1], now_run ? WORD(now_run + 0x1cu) : 0u);
    if (!inside(box[0], all[1]))
        return 0u;
    uint32_t whole = !low(WORD(USABLE + 4u)) || !(WORD(USABLE + 4u) >> 16); /* no part is said */
    (void)LIBRARY(call_3, COMMON)((uint32_t)(uintptr_t)part, (uint32_t)(uintptr_t)all, whole ? (uint32_t)(uintptr_t)all : USABLE);
    part[0] = (part[0] + 0x30003u) & 0xfffcfffcu;
    part[1] &= 0xfffcfffcu;
    volatile uint32_t middle[2];
    (void)LIBRARY(call_2, MIDDLE)((uint32_t)(uintptr_t)middle, (uint32_t)(uintptr_t)part);
    (void)LIBRARY(call_3, CLIPPED)((uint32_t)(uintptr_t)to, (uint32_t)(uintptr_t)box, (uint32_t)(uintptr_t)middle);
    to[2] = it.score;
    return low(to[1]) >= 16u && to[1] >> 16 >= 16u;
}

/* 48684, the library has moved the thing without a name with the camera (motion: whether it is known, .., .., scale) and asks for its state. */
CODE uint32_t focus_tracker_follow(uint32_t motion)
{
    uint32_t thing = FOLLOWING, image = PICTURE, data = WORD(0x20d04u);
    volatile uint32_t is[3] = {0u, 0u, 0u};
    if (!usable())
        return WORD(thing + 0x58u);
    focus_tracker_take();
    if (!it.learned)
        return WORD(thing + 0x58u);
    uint32_t mine = answer(image, thing, is), canon = WORD(thing + 4u);
    if (mine) {
        WORD(thing + 0x58u) = 3u;
        WORD(thing + 4u) = is[0];
        WORD(thing + 8u) = is[1];
        HALF(thing + 0x72u) = 100u;
        if (WORD(motion)) {
            (void)LIBRARY(call_4, MOVED)(thing + 0xcu, thing + 4u, motion, WORD(motion + 0xcu));
        } else {
            WORD(thing + 0xcu) = is[0];
            WORD(thing + 0x10u) = is[1];
        }
    } else if (it.target == followed() && it.kind == WORD(thing) && it.turned == (TURNED & 3u)) { /* the next search is where Canon follows it */
        it.place = canon;
        it.size = WORD(thing + 8u);
        it.image = image;
        it.found = it.score = 0u;
    }
    /* With the library's times: how long it holds, and since when. */
    write_down(0x90u | mine, image, canon, WORD(thing + 4u), WORD(thing + 8u), WORD(data + 0x7d40u) | WORD(data + 0x7d30u) << 8 | WORD(thing + 0x58u) << 16 | WORD(thing) << 24, WORD(data + 0x7cf8u), WORD(data + 0x7d44u) << 16 | HALF(data + 0x7d48u));
    return WORD(thing + 0x58u);
}

/* 4AE00, the library would look by colour in a picture. 1: no need, this is the answer. */
CODE uint32_t focus_tracker_colour(uint32_t image, uint32_t to)
{
    volatile uint32_t is[3];
    if (usable())
        focus_tracker_take();
    if (!answer(image, FOLLOWING, is))
        return 0u;
    WORD(to) = 3u; /* as Canon's own answer (47E5E): 3, how sure, the box right behind it. The next camera has a 6 and another order, this one's readers do not */
    HALF(to + 4u) = 100u;
    HALF(to + 6u) = (uint16_t)is[0];
    HALF(to + 8u) = (uint16_t)(is[0] >> 16);
    HALF(to + 10u) = (uint16_t)is[1];
    HALF(to + 12u) = (uint16_t)(is[1] >> 16);
    return 1u;
}

CODE static uint32_t pattern(uint32_t address, uint32_t inverse)
{
    uint32_t word = address * 0x9e3779b1u;
    return inverse ? ~word : word;
}

/* All is written before the first word is read back; then the same with every bit the other way. */
CODE static void test(void)
{
    uint32_t phase = 0u, from = at, to;
    for (; from >= ROOM_BYTES; from -= ROOM_BYTES)
        ++phase;
    from += ROOM;
    to = from + CHUNK;
    for (uint32_t a = from; a < to; a += 4u) {
        uint32_t word = pattern(a, phase >> 1);
        if (!(phase & 1u))
            WORD(a) = word;
        else if (WORD(a) != word)
            ++wrong;
    }
    SETTLE();
    at += CHUNK;
    if (at < 4u * ROOM_BYTES)
        return;
    at = 0u;
    PUT(state, wrong ? BAD : LOADING);
}

CODE static uint32_t sum(uint32_t n)
{
    uint32_t all = 0u;
    for (uint32_t a = MODEL(n); a < MODEL(n) + MODEL_BYTES; a += 4u)
        if (n != 22u || a - MODEL(n) - LOOK >= LOOK_BYTES)
            all += WORD(a);
    return all;
}

CODE static void load(void)
{
    char name[sizeof model_name];
    if (!A.idle() || ((uint32_t (*)(const char *))CARD_READY)(drive) != 1u)
        return;
    for (uint32_t i = 0u; i < sizeof model_name; ++i)
        ((volatile char *)name)[i] = model_name[i];
    name[8] = (char)('0' + at);
    int32_t fd = A.open(name, 0u), got = 0;
    if (fd >= FD_MIN) {
        got = A.read_file(fd, (void *)(uintptr_t)MODEL(20u + at), MODEL_BYTES);
        (void)A.close(fd);
    }
    uint32_t all = 0u;
    for (uint32_t a = MODEL(20u + at); a < MODEL(20u + at) + MODEL_BYTES; a += 4u)
        all += WORD(a);
    if (got != (int32_t)MODEL_BYTES || all != MAGIC) {
        PUT(state, NO_FILE);
        return;
    }
    sums[at] = sum(20u + at);
    if (++at == 3u) {
        at = 0u;
        SETTLE();
        PUT(state, READY);
    }
}

CODE static void save(uint32_t which)
{
#if FB_LOG
    static uint32_t piece[PIECE / 4u] __attribute__((aligned(64)));
#else
    int16_t *piece = focus_sound_pcm; /* only after a fault, and in the task that makes the sounds */
#endif
    volatile uint32_t *head = &WORD(ROWS_AT);
    const uint32_t is[8] = {0x344b5254u, GET(rows), clock(), which, wrong, GET(state), WORD(CANON_MOST), 150u}; /* "TRK4" */
    for (uint32_t i = 0u; i < 8u; ++i)
        head[i] = is[i];
    (void)A.remove(paths[which]); /* absent is fine */
    int32_t fd = A.create(paths[which]);
    if (fd < FD_MIN)
        return;
    for (uint32_t from = 0u; from < (FB_LOG ? ROWS * 32u : PIECE); from += PIECE) {
        uint32_t phys[2] = {0u, 0u}, va = (uint32_t)(uintptr_t)piece;
        for (uint32_t i = 0u; i < PIECE / 4u; ++i)
            ((volatile uint32_t *)piece)[i] = head[from / 4u + i];
        if (A.map(phys, va, PIECE, 0u, 1u))
            break;
        int32_t wrote = A.write64(fd, 0u, phys[0], phys[1], PIECE);
        (void)A.unmap(va, PIECE, 0u, 1u);
        if (wrote != (int32_t)PIECE)
            break;
    }
    (void)A.close(fd);
    (void)A.flush(drive);
}

/* E093AAA4, any task: Canon has found a fault (its text, its line) and is about to stop the camera (Err 70). Where it was goes on the card first, before
 * the log; then Canon goes on. Only once, and only while the tracker runs. at: r0 to r8 and lr as they came, then the caller's stack. */
CODE uint32_t focus_tracker_caught(uint32_t number, uint32_t text, uint32_t line, const volatile uint32_t *at)
{
#if FB_GATE
    if (focus_gate_plays(text, line))
        return 1u;
#endif
    if (!usable() || __atomic_exchange_n(&caught, 3u, __ATOMIC_SEQ_CST))
        return 0u;
    volatile uint32_t *row = &WORD(ROWS_AT + 32u);
    uint32_t n = 0u;
    const uint32_t is[8] = {clock(), 0xeeu | PICTURE << 16, number, text, line, at[9], (uint32_t)(uintptr_t)at, GET(rows)};
    for (; n < 8u; ++n)
        row[n] = is[n];
    for (; n < 8u * CAUGHT_ROWS; ++n)
        row[n] = 0u;
    n = 8u;
    for (uint32_t i = 10u; i < 266u && n < 8u * (CAUGHT_ROWS - 1u); ++i) /* what looks like a way back: odd, in the library or in Canon's program */
        if ((at[i] & 1u) && (at[i] - 0x426e8u < 0xbb870u || at[i] - 0xe0000000u < 0x2000000u))
            row[n++] = at[i];
#if FB_GATE
    focus_gate_report(row + 8u * (CAUGHT_ROWS - 1u));
#endif
    PUT(caught, 1u);
    uint32_t context = focus_engine_context();
    if (context == 2u)
        return 0u; /* nobody can wait here: Canon stops the camera at once */
    if (context) /* with the interrupts off the wait would never end */
        __asm__ volatile("cpsie i");
    for (n = 0u; n < CAUGHT_WAIT && GET(caught) == 1u; ++n)
        FB_SLEEP(20u);
    if (context)
        __asm__ volatile("cpsid i");
    return 0u;
}

/* Worker, every tick; wanted: the menu line is on. */
CODE void focus_tracker_step(uint32_t wanted)
{
    uint32_t now = GET(state);
    if (GET(caught) == 1u && A.idle()) {
        PUT(saving, 1u);
        save(FILES - 1u);
        PUT(caught, 2u);
    }
    if (GET(caught))
        return;
    if (!wanted) {
        if (now != BAD && now != CHANGED)
            PUT(state, OFF); /* the memory is still tested */
        return;
    }
    if (now == OFF) {
        at = 0u;
        summing = 0u;
        PUT(state, sums[2] ? READY : TESTING);
    } else if (now == TESTING) {
        test();
    } else if (now == LOADING) {
        load();
    } else if (now == READY || now == WORKS) {
        uint32_t n = summing++ & 127u; /* each model every 2.6 s */
        if (n < 3u && sum(20u + n) != sums[n]) {
            write_down(0xffu, 0u, n, sums[n], sum(20u + n), 0u, 0u, 0u);
            PUT(state, CHANGED);
        }
    }
#if FB_LOG
    if (!GET(rows) || GET(files) == FILES || GET(focus_bracket_state.ticks) - GET(last_run) < QUIET || !A.idle())
        return;
    PUT(saving, 1u);
    save(GET(files));
    PUT(files, GET(files) + 1u);
    PUT(rows, 0u);
    PUT(saving, 0u);
#endif
}

CODE uint32_t focus_tracker_ready(void) { return usable(); }

CODE const char *focus_tracker_name(void)
{
    uint32_t now = GET(state), ended = now == BAD || now == CHANGED; /* the worker comes a little later than the choice in the menu */
    return states[ended ? now : !focus_engine_wanted() ? OFF : now == OFF ? LOADING : now];
}
