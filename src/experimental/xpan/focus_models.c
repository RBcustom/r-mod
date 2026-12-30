/* Opt-in --focus-bracket: horses, trains and planes for subject detection, beside all of Canon's own subjects (menu line "R6 III autofocus", on unless switched off; focus_engine.c and focus_tracker.c go with it).
 *
 * At power-on Canon copies its eleven models from flash into two areas of 1 MB (E01049FE; MODELS has their addresses). A model takes 0x1C6B0 to 0x20610 bytes
 * of its place of 0x27000, so without the gaps six more fit. The worker closes them while detection goes on: it copies a model to room nobody uses, says where
 * it is now, and the old place is free as soon as the engine has begun another run or stands still. Then the files from the card go into the room that is left.
 *
 * The detection library asks for a model by the address it was given at the start, always Canon's. Each run of the engine comes through E0A57ABE, one at a time;
 * there that address becomes the place where the model is now, or that of another model: the library knows 11 slots, and takes the results of a slot without a
 * look at the kind in them. Slots come in pairs, the whole subject and the part to focus on: 6 and 7 are also horses, 8 and 9 planes, 10 and 11 trains. While
 * such a slot finds nothing its two models take turns; one that finds something stays, and also stays while the library follows what that slot found.
 * So Canon's own menu chooses: "Animals" with horses, "Vehicles" with trains and planes. A fifth row, "Auto", is Canon's setting "People" and a bit of ours:
 * with that setting the library takes people first and then any other subject its models find; with the bit all models take turns, without it only Canon's.
 * What it takes then, before the autofocus is started too, is in focus_auto.c.
 * ("None" is no Auto: the library then follows only what the user points at. The value 4, which it also knows, is left alone: its table of runs has no column for
 * it, and Canon's face tracking stops the camera at it.)
 *
 * The files are the user's own and in no build: B:/R5AF13.BIN to R5AF18.BIN; all words of one together give MAGIC. Behind the model in R5AF13.BIN is a
 * drawing in Canon's format, the picture for "Auto". It is shown under a number that Canon keeps for a picture it never made; without it, Canon's "AUTO". */
#include "crop_store.h"
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#define SETTLE() __asm__ volatile("dsb" ::: "memory") /* the areas are uncached: what is written is there for the engine */
#else
#define CODE
#define DATA
#define SETTLE() ((void)0)
#endif
#define A focus_store_api
#define CARD_READY 0xe07e4861u
#define FD_MIN 3
#define SWITCHED (__atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE) & FB_MODELS)
#define ENABLED focus_models_here()
#define AREAS ((const volatile uint32_t *)0x8b90u) /* where they are in every start of this firmware: */
#define AREA_1 0x47059800u /* 0x8000 bytes of the engine's program, models 1 to 5 */
#define AREA_2 0x4eed0c00u /* models 6 to 11 */
#define AREA_BYTES 0x100000u
#define CANON_BYTES 0x27000u
#define CANON_MODELS 11u
#define MODELS 18u /* numbers 1 to 18; there is no 12 */
#define FIRST_NEW 13u
#define SMALL 0x1c700u
#define MIDDLE 0x1cf00u
#define LONG 0x20700u
#define MAGIC 0x52354146u
#define CHUNK 0x8000u /* bytes for one tick of the worker */
#define FILES 6u
#define STEPS (CANON_MODELS + FILES)
#define PAIRS 3u
#define SAMPLES 64u
#define ICON_AT 0x20800u /* in the file, and so behind the first place in AREA_1 */
#define ICON_BYTES 1024u
#define DRAWING 0xc9999u /* its first word; the second has its bytes */
#define PICTURE_AUTO 0x40000324u
#define PICTURE_OURS 0x40000924u /* 1000 x 800, as Canon's three subjects */
/* The library's state: what it follows; 0 nothing, 1 a person, 2 slot 4's, 3 to 5 those of 6, 8 and 10. It is set before each picture's runs. */
#define FOLLOWED (*(const volatile uint32_t *)0x20e28u)
/* What the engine found, as copied for the library: a count and records of 14 bytes with the score at 8, twice. */
/* The library's settings; at PRIORITY the subject of the menu: 0 none, 1 people, 2 animals, 3 vehicles. */
#define SETTINGS (*(const volatile uint32_t *)0x20f5cu)
#define PRIORITY 0x1b0u
#define PEOPLE 1u
#define AUTO_ON (ENABLED && __atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE) & FB_AUTO)
/* Canon's page "Subject to detect", layout 0x1DA: 76 bytes, then four rows of 84; ours has a fifth. The tables name its rows, 2 to 6. */
#define LAYOUTS (*(const volatile uint32_t *)0x6900u)
#define LAYOUT 0x1dau
#define LAYOUT_HEAD 38u /* half-words */
#define LAYOUT_ROW 42u
#define ROW_AUTO 6u
#define ROW_PITCH 52u
#define SET_TEXT 0xe07c3275u
#define SET_ITEM 0xe07ca42du
#define TAG_TEXT 0x10c0b00u
#define TAG_PICTURE 0x81c4b00u
#define FOUND_1 0xccb20u
#define FOUND_2 0xccd0cu
#define FOUND_MOST 35u
#define FOUND_BYTES 14u
#define FOUND_SCORE 8u

/* In this order each place is free when its turn comes. Areas: 0 and 1. The files 14 and 18 and the others stay on multiples of 0x400, as Canon's models. */
static const struct { uint8_t model, area; uint16_t size, at; } steps[STEPS] DATA = { /* size and place in units of 0x100 bytes */
    {8u, 0u, MIDDLE >> 8, 0xc20u}, {9u, 1u, SMALL >> 8, 0x555u}, {10u, 0u, MIDDLE >> 8, 0xdf0u}, {11u, 1u, SMALL >> 8, 0x71cu}, {7u, 1u, SMALL >> 8, 0x8e3u},
    {5u, 1u, SMALL >> 8, 0x38eu}, {3u, 1u, SMALL >> 8, 0xaaau}, {2u, 1u, SMALL >> 8, 0xc71u}, {4u, 0u, LONG >> 8, 0x290u}, {6u, 0u, LONG >> 8, 0x4a0u},
    {1u, 1u, SMALL >> 8, 0x1c7u},
    {13u, 0u, 0x210u, 0x080u}, {14u, 1u, SMALL >> 8, 0x000u}, {17u, 0u, 0x1d0u, 0x6b0u}, {18u, 1u, SMALL >> 8, 0xe38u}, {15u, 0u, 0x1d0u, 0x880u}, {16u, 0u, 0x1d0u, 0xa50u}};
/* For a pair of slots, from 6: the other two models, the least scores the library asks of the slot (E20A97D8 + 807C4), and those that suit the other models. */
static const struct { uint8_t model, slot_1, slot_2, slot_part, own_1, own_2, own_part; } others[PAIRS] DATA = {
    {13u, 0x59u, 0x5du, 0x34u, 0x4eu, 0x60u, 0x33u}, {17u, 0x2cu, 0u, 0x39u, 0x53u, 0u, 0x44u}, {15u, 0x5bu, 0u, 0x40u, 0x60u, 0u, 0x53u}};
static const uint16_t rows[6] DATA __attribute__((aligned(4))) = {2u, 3u, 4u, 5u, ROW_AUTO, 0u};
static const uint32_t rows_touch[15] DATA = {2u, 1u, 0u, 3u, 1u, 0u, 4u, 1u, 0u, 5u, 1u, 0u, ROW_AUTO, 1u, 0u};
static const char drive[] DATA = CROP_STORE_DRIVE;
static const char file_name[] DATA = "B:/R5AF1x.BIN";
#define FILE_DIGIT 8u
static const char states[4][12] DATA = {"Disable", "Enable", "Loading", "No files"};

static uint32_t icon[ICON_BYTES / 4u] __attribute__((aligned(32)));
static uint32_t icon_made;
static uint16_t layout[LAYOUT_HEAD + 5u * LAYOUT_ROW] __attribute__((aligned(4)));
static uint32_t place[MODELS + 1u]; /* where a model is now; 0: Canon's place, or not there. The worker writes it; a run only zeros */
static uint32_t sample[MODELS + 1u];
static uint32_t missing; /* not even the first file of the new models is there */
static uint32_t step, copied, leaving, failed; /* worker; leaving: the runs when the last place was left, + 1 */
static uint32_t gone;               /* a run began, and its model was not where it was put */
static uint32_t runs, busy, slot, other; /* the engine's: runs begun, one is going on, its slot, and a bit for each pair whose other models have their turn */
static uint32_t found, given;       /* bits as other: its slot found something last time; the run now going on is one of the other models */

#define GET(what) __atomic_load_n(&(what), __ATOMIC_SEQ_CST)
#define PUT(what, value) __atomic_store_n(&(what), (value), __ATOMIC_SEQ_CST)

CODE static uint32_t canon(uint32_t model)
{
    return model <= 5u ? AREA_1 + 0x8000u + CANON_BYTES * (model - 1u) : AREA_2 + CANON_BYTES * (model - 6u);
}

CODE static uint32_t sum(uint32_t address, uint32_t words, uint32_t stride)
{
    const volatile uint32_t *word = (const volatile uint32_t *)(uintptr_t)address;
    uint32_t all = 0u;
    for (uint32_t i = 0u; i < words; ++i)
        all = (all << 1 | all >> 31) + word[i * stride];
    return all;
}

CODE static uint32_t whole(uint32_t address, uint32_t bytes)
{
    const volatile uint32_t *word = (const volatile uint32_t *)(uintptr_t)address;
    uint32_t all = 0u;
    for (uint32_t i = 0u; i < bytes / 4u; ++i)
        all += word[i];
    return all == MAGIC;
}

CODE static uint32_t samples(uint32_t address)
{
    return sum(address, SAMPLES, SMALL / 4u / SAMPLES);
}

CODE static uint32_t load(uint32_t model, uint32_t address, uint32_t bytes)
{
    char name[sizeof file_name];
    for (uint32_t i = 0u; i < sizeof file_name; ++i)
        ((volatile char *)name)[i] = file_name[i];
    name[FILE_DIGIT] = (char)('0' + model - 10u);
    int32_t fd = A.open(name, 0u);
    if (fd < FD_MIN)
        return 0u;
    int32_t got = A.read_file(fd, (void *)(uintptr_t)address, bytes);
    (void)A.close(fd);
    return got == (int32_t)bytes && whole(address, bytes);
}

CODE const char *focus_models_name(void)
{
    return states[!SWITCHED ? 0u : GET(step) >= STEPS ? 1u : GET(failed) ? 3u : 2u];
}

/* The line is on and there are files: without the first of them all stays as Canon's, the menus too. */
CODE uint32_t focus_models_here(void) { return SWITCHED && !GET(missing); }

CODE uint32_t focus_models_ready(void) { return GET(step) >= STEPS; }

CODE void focus_models_choose(void)
{
    PUT(failed, 0u); /* tries the card again */
    PUT(missing, 0u);
    uint32_t to = SWITCHED ? FB_MODELS_OFF : FB_MODELS;
    (void)__atomic_and_fetch(&focus_bracket_state.more, ~(FB_MODELS | FB_MODELS_OFF), __ATOMIC_SEQ_CST);
    (void)__atomic_or_fetch(&focus_bracket_state.more, to, __ATOMIC_SEQ_CST);
}

/* The picture for "Auto" while that is what Canon's "People" stands for, or 0. */
CODE uint32_t focus_models_auto(void)
{
    return !AUTO_ON ? 0u : GET(icon_made) ? PICTURE_OURS : PICTURE_AUTO;
}

CODE static void set_auto(uint32_t on)
{
    if (on)
        (void)__atomic_or_fetch(&focus_bracket_state.more, FB_AUTO, __ATOMIC_SEQ_CST);
    else
        (void)__atomic_and_fetch(&focus_bracket_state.more, ~FB_AUTO, __ATOMIC_SEQ_CST);
}

CODE uint32_t focus_models_auto_picture(void)
{
    return GET(icon_made) ? PICTURE_OURS : PICTURE_AUTO;
}

CODE static uint32_t limited(uint32_t row) /* 1 people, 2 animals, 3 vehicles, 4 Auto, 0 none; the ticks begin with Auto and end with none */
{
    return FB_CUSTOM_LIMIT(__atomic_load_n(&focus_bracket_state.custom, __ATOMIC_ACQUIRE)) >> (row == 4u ? 0u : row ? row : 4u) & 1u;
}

CODE static uint32_t row_now(uint32_t subject)
{
    return subject == PEOPLE && AUTO_ON ? 4u : subject & 3u;
}

CODE uint32_t focus_models_limited(uint32_t subject)
{
    return limited(row_now(subject));
}

/* The button for the subject: Canon's setting after this one that has a tick in "Limit subject to detect"; Auto comes after vehicles. */
CODE uint32_t focus_models_next(uint32_t subject)
{
    uint32_t now = row_now(subject);
    for (uint32_t i = 0u; i < 5u; ++i) {
        now = fb_step(now, 4u, 0u);
        if (!limited(now) && (now != 4u || ENABLED))
            break;
    }
    set_auto(now == 4u);
    return now == 4u ? PEOPLE : now;
}

/* Any task. Which subject the library follows, by the slot it came from and the model that has its turn there. */
CODE uint32_t focus_models_seen(void)
{
    uint32_t from = FOLLOWED;
    if (!ENABLED || from - 1u >= 5u)
        return 0u;
    return from < 3u ? from : GET(other) >> (from - 3u) & 1u ? from + 1u : from == 3u ? 2u : 3u;
}

/* GUI task, Canon asks for a layout by its number: ours for the page of the subjects, or 0. */
CODE uint32_t focus_models_layout(uint32_t number)
{
    if (number != LAYOUT || !ENABLED)
        return 0u;
    uint32_t all = LAYOUTS;
    const uint16_t *canon_layout = (const uint16_t *)(uintptr_t)(all + ((const uint32_t *)(uintptr_t)all)[LAYOUT]);
    for (uint32_t i = 0u; i < LAYOUT_HEAD + 5u * LAYOUT_ROW; ++i)
        ((volatile uint16_t *)layout)[i] = canon_layout[i < LAYOUT_HEAD + 4u * LAYOUT_ROW ? i : i - LAYOUT_ROW];
    layout[3] = 5u;       /* rows */
    layout[4] = 5u * 8u;  /* properties of all rows */
    layout[LAYOUT_HEAD + 4u * LAYOUT_ROW + 2u] = ROW_AUTO;
    layout[LAYOUT_HEAD + 4u * LAYOUT_ROW + 5u] = (uint16_t)(layout[LAYOUT_HEAD + 3u * LAYOUT_ROW + 5u] + ROW_PITCH);
    return (uint32_t)(uintptr_t)layout;
}

/* The tables for five rows, or 0 for Canon's. */
CODE uint32_t focus_models_rows(uint32_t touch)
{
    return !ENABLED ? 0u : touch ? (uint32_t)(uintptr_t)rows_touch : (uint32_t)(uintptr_t)rows;
}

/* The page's texts and pictures are being set: the fifth row's. */
CODE void focus_models_fifth(uint32_t window)
{
    if (!ENABLED)
        return;
    uint32_t picture = GET(icon_made) ? PICTURE_OURS : PICTURE_AUTO;
    ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))SET_TEXT)(window, TAG_TEXT, FB_TEXT_AUTO, ROW_AUTO);
    ((void (*)(uint32_t, uint32_t, const void *, uint32_t, uint32_t))SET_ITEM)(window, TAG_PICTURE, &picture, 4u, ROW_AUTO);
}

/* The page opens: the row for Canon's setting, which is that of `row`. */
CODE uint32_t focus_models_chosen(uint32_t row)
{
    return row == 2u && AUTO_ON ? ROW_AUTO : row;
}

/* A row was chosen: Canon's setting for it. */
CODE uint32_t focus_models_pick(uint32_t row, uint32_t subject)
{
    if (!ENABLED)
        return subject;
    set_auto(row == ROW_AUTO);
    return row == ROW_AUTO ? PEOPLE : subject;
}

/* At every drawing of any picture: where ours is, or 0. */
CODE uint32_t focus_models_picture(uint32_t picture)
{
    return picture == PICTURE_OURS && GET(icon_made) ? (uint32_t)(uintptr_t)icon : 0u;
}

CODE static void make_icon(uint32_t from)
{
    const volatile uint32_t *drawing = (const volatile uint32_t *)(uintptr_t)from;
    if (GET(icon_made) || drawing[0] != DRAWING || drawing[1] > ICON_BYTES)
        return;
    for (uint32_t i = 0u; i < ICON_BYTES / 4u; ++i)
        ((volatile uint32_t *)icon)[i] = drawing[i];
#ifdef OBSERVER_FIRMWARE
    __asm__ volatile("dsb sy" ::: "memory");
    for (uint32_t line = (uint32_t)(uintptr_t)icon; line < (uint32_t)(uintptr_t)icon + ICON_BYTES; line += 32u)
        __asm__ volatile("mcr p15,0,%0,c7,c10,1" ::"r"(line) : "memory"); /* the picture is not only read by this processor */
    __asm__ volatile("dsb sy" ::: "memory");
#endif
    PUT(icon_made, 1u);
}

CODE static void placed(uint32_t model, uint32_t address)
{
    SETTLE();
    sample[model] = samples(address);
    PUT(place[model], address);
    PUT(step, GET(step) + 1u);
}

CODE void focus_models_step(void)
{
    if (GET(gone)) { /* Canon has copied its models anew, all to their first places: begin again */
        PUT(step, 0u);
        copied = leaving = 0u;
        PUT(failed, 0u);
        PUT(gone, 0u);
    }
    uint32_t now = GET(step);
    if (now >= STEPS || !ENABLED || GET(failed))
        return;
    if (AREAS[0] != AREA_1 || AREAS[1] != AREA_2) {
        PUT(failed, 1u);
        return;
    }
    if (leaving) { /* place was written before this look at busy; a run puts busy before it looks at place */
        if (GET(busy) && GET(runs) + 1u == leaving)
            return;
        leaving = 0u;
    }
    uint32_t model = steps[now].model, bytes = (uint32_t)steps[now].size << 8, to = (steps[now].area ? AREA_2 : AREA_1) + ((uint32_t)steps[now].at << 8);
    if (now >= CANON_MODELS) {
        if (!A.idle() || ((uint32_t (*)(const char *))CARD_READY)(drive) != 1u)
            return;
        if (!load(model, to, bytes)) {
            PUT(failed, 1u);
            PUT(missing, model == FIRST_NEW);
            return;
        }
        if (model == FIRST_NEW)
            make_icon(to + ICON_AT);
        placed(model, to);
        return;
    }
    const volatile uint32_t *from = (const volatile uint32_t *)(uintptr_t)canon(model);
    volatile uint32_t *into = (volatile uint32_t *)(uintptr_t)to;
    uint32_t end = copied + CHUNK < bytes ? copied + CHUNK : bytes;
    for (uint32_t i = copied / 4u; i < end / 4u; ++i)
        into[i] = from[i];
    SETTLE();
    for (uint32_t i = copied / 4u; i < end / 4u; ++i)
        if (into[i] != from[i]) {
            PUT(failed, 1u); /* the model stays where it is */
            copied = 0u;
            return;
        }
    copied = end;
    if (end < bytes)
        return;
    copied = 0u;
    placed(model, to);
    leaving = GET(runs) + 1u;
}

/* Is the model still where it was put? Not if Canon has made its two copies again. */
CODE static uint32_t there(uint32_t model)
{
    uint32_t now = GET(place[model]);
    if (!now || samples(now) == sample[model])
        return now;
    PUT(gone, 1u);
    for (uint32_t i = 1u; i <= MODELS; ++i)
        PUT(place[i], 0u);
    return 0u;
}

CODE static uint32_t address_good(uint32_t address)
{
    return address && !(address & 3u) && address < 0x10000000u;
}

/* May the other models have turns with this subject in Canon's menu? */
CODE static uint32_t turns(void)
{
    uint32_t settings = SETTINGS;
    if (!address_good(settings))
        return 0u;
    uint32_t priority = *(const volatile uint32_t *)(uintptr_t)(settings + PRIORITY);
    return priority == PEOPLE ? AUTO_ON : priority != 0u;
}

/* E0A57ABE, the engine stands still and is about to run with the model at this address of Canon's; gives where to find the model for this run. */
CODE uint32_t focus_models_start(uint32_t address)
{
    PUT(busy, 1u);
    PUT(runs, GET(runs) + 1u);
    PUT(slot, 0u);
    PUT(given, 0u);
    uint32_t model = 1u;
    while (canon(model) != address)
        if (++model > CANON_MODELS)
            return address;
    PUT(slot, model);
    if (model >= 6u) {
        uint32_t pair = (model - 6u) >> 1, part = model & 1u, bit = 1u << pair, turn = GET(other), new = others[pair].model;
        if (!ENABLED || !turns() || !GET(place[new]) || !GET(place[new + 1u]))
            turn &= ~bit;
        else if (!part && !(GET(found) & bit) && FOLLOWED != 3u + pair)
            turn ^= bit;
        PUT(other, turn);
        if (turn & bit) {
            uint32_t now = there(new + part);
            if (now) {
                PUT(given, bit);
                return now;
            }
        }
    }
    uint32_t now = there(model);
    return now ? now : address;
}

/* One list: is there anything the library will take? The scores of the other models first move to the slot's scale: least on least, less becomes 0. */
CODE static uint32_t look(uint32_t list, uint32_t least, uint32_t own)
{
    uint32_t count = *(const volatile uint16_t *)(uintptr_t)list, any = 0u;
    for (uint32_t i = 0u; i < count && i < FOUND_MOST; ++i) {
        volatile uint8_t *at = (volatile uint8_t *)(uintptr_t)(list + 2u + FOUND_BYTES * i + FOUND_SCORE);
        uint32_t score = *at;
        if (own) {
            score = score < own ? 0u : score + least - own;
            if (score > 255u)
                score = 255u;
            *at = (uint8_t)score;
        }
        any |= score >= least;
    }
    return any;
}

/* E0A57B60, the engine is done and its lists are copied; the library has not seen them yet. */
CODE void focus_models_result(void)
{
    uint32_t now = GET(slot);
    if (now >= 6u && ENABLED) {
        uint32_t pair = (now - 6u) >> 1, bit = 1u << pair, new = GET(given);
        if (now & 1u) {
            (void)look(FOUND_1, others[pair].slot_part, new ? others[pair].own_part : 0u);
        } else {
            uint32_t any = look(FOUND_1, others[pair].slot_1, new ? others[pair].own_1 : 0u);
            if (others[pair].slot_2)
                any |= look(FOUND_2, others[pair].slot_2, new ? others[pair].own_2 : 0u);
            PUT(found, any ? GET(found) | bit : GET(found) & ~bit);
        }
    }
    PUT(slot, 0u);
    PUT(busy, 0u);
}
