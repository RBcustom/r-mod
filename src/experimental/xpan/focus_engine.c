/* Opt-in --focus-bracket: another program for the detection engine, from the card (menu line "R6 III autofocus").
 *
 * The engine is a small processor of its own. Canon keeps its program in front of model 1 (AREA_1, 0x8000 bytes) and the engine takes it from there each time
 * detection starts (E0A57DA8), then says that it is ready; Canon waits 3 seconds for that and else stops the camera. The program of the R5 knows the network
 * types 0 to 6; the next one, for the same engine, 0 to 9. The models of the learned tracker are types 7 to 9, so a tracker needs the next one.
 *
 * Here nothing else changes: the same models, the same runs. The programs change places only while the engine stands still, just before a start. If the engine
 * does not answer, Canon's own goes back, the engine is started once more, and the other one is not tried again until the camera is next switched on.
 *
 * The program is the user's own file and in no build: B:/R5AF19.BIN, its two parts that are not empty; all words together give MAGIC.
 * focus_tracker.c has what is done with it. */
#include "crop_store.h"
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#define SETTLE() __asm__ volatile("dsb" ::: "memory") /* the area is uncached: what is written is there for the engine */
#else
#define CODE
#define DATA
#define SETTLE() ((void)0)
#endif
#define A focus_store_api
#define CHOSEN focus_models_here()
#define WORD(address) (*(volatile uint32_t *)(uintptr_t)(address))
#define CARD_READY 0xe07e4861u
#define ENGINE_BEGIN 0xe0a8d80fu
#define WAIT 0xe0809f35u
#define STARTED 0xe0a57da1u /* what Canon has the engine call when it is ready: gives READY */
#define READY 0x2f560u /* Canon's semaphore: the engine said that it is ready */
#define DETECTION 0x2f558u /* +0x28: 1 while a run is on, +0x30: 1 while one is asked for */
#define OURS_MS 1000u
#define CANONS_MS 3000u
#define FD_MIN 3
#define AREA_1 0x47059800u
#define PROGRAM_BYTES 0x8000u
#define KEEP (AREA_1 + 0xfc000u) /* the end of the area, behind everything of focus_models.c: Canon's program while the other one is in its place */
#define SECOND_AT 0x7800u        /* in a program: the second part, up to SECOND_END; behind it all is 0xFF, between the parts 0 */
#define SECOND_END 0x7a20u
#define CANON_FIRST 0x3d80u
#define NEXT_FIRST 0x5420u
#define KIND 0x20u /* in a program: the length of its code */
#define CANON_KIND 0x36f0u
#define NEXT_KIND 0x4900u
#define FILE_BYTES 0x5680u
#define MAGIC 0x52354146u

enum { OFF, LOADING, NO_FILE, LOADED, RUNNING, WORKS, REFUSED };
static const char states[7][20] DATA = {"Disable", "Loading", "No file", "At next picture", "R6 III, started", "R6 III, works", "Not accepted"};
static const char drive[] DATA = CROP_STORE_DRIVE;
static const char file_name[] DATA = "B:/R5AF19.BIN";
_Static_assert(CANON_FIRST + SECOND_END - SECOND_AT <= 0x4000u && NEXT_FIRST + SECOND_END - SECOND_AT + 4u <= FILE_BYTES, "both fit");

#define NEXT 0x4e43bc00u /* the file: in the gap of Canon's memory map, right behind the tracker's part (ROOM in focus_tracker.c). Outside the cache: Canon's read stops the camera (Err 70) with any other address */
static uint32_t wanted, state, have; /* have: the file is there, whole; its address outside the cache */

#define GET(what) __atomic_load_n(&(what), __ATOMIC_SEQ_CST)
#define PUT(what, value) __atomic_store_n(&(what), (value), __ATOMIC_SEQ_CST)

/* A program as it is in the engine's place, from its two parts one behind the other. 1: every word is there. */
CODE static uint32_t place(uint32_t parts, uint32_t first)
{
    for (uint32_t look = 0u; look < 2u; ++look) {
        for (uint32_t at = 0u; at < PROGRAM_BYTES; at += 4u) {
            uint32_t word = at < first ? WORD(parts + at) : at < SECOND_AT ? 0u : at < SECOND_END ? WORD(parts + first + at - SECOND_AT) : 0xffffffffu;
            if (!look)
                WORD(AREA_1 + at) = word;
            else if (WORD(AREA_1 + at) != word)
                return 0u;
        }
        SETTLE();
    }
    return 1u;
}

/* Canon's program is in its place: the two parts to KEEP. 0: it is not the one of this firmware; then nothing is changed. */
CODE static uint32_t keep(void)
{
    for (uint32_t at = CANON_FIRST; at < PROGRAM_BYTES; at += 4u)
        if ((at < SECOND_AT && WORD(AREA_1 + at)) || (at >= SECOND_END && WORD(AREA_1 + at) != 0xffffffffu))
            return 0u;
    for (uint32_t look = 0u; look < 2u; ++look) {
        for (uint32_t at = 0u; at < CANON_FIRST + SECOND_END - SECOND_AT; at += 4u) {
            uint32_t word = WORD(AREA_1 + (at < CANON_FIRST ? at : at - CANON_FIRST + SECOND_AT));
            if (!look)
                WORD(KEEP + at) = word;
            else if (WORD(KEEP + at) != word)
                return 0u;
        }
        SETTLE();
    }
    return 1u;
}

/* The file is whole. Looked at again before each use: its place is not in our own part of the memory. */
CODE static uint32_t whole(uint32_t file)
{
    uint32_t all = 0u;
    for (uint32_t at = 0u; at < FILE_BYTES; at += 4u)
        all += WORD(file + at);
    return all == MAGIC && WORD(file + KIND) == NEXT_KIND;
}

/* E0A57DCE, the engine stands still and is about to start with the program at program[0]. Gives what Canon's wait for it gives: 0, it is ready. */
CODE uint32_t focus_engine_start(const uint32_t *program, uint32_t answer)
{
    void (*begin)(const uint32_t *, uint32_t, uint32_t) = (void (*)(const uint32_t *, uint32_t, uint32_t))ENGINE_BEGIN;
    uint32_t (*wait)(uint32_t, uint32_t) = (uint32_t (*)(uint32_t, uint32_t))WAIT;
    uint32_t ours = 0u;
    if (program[0] == AREA_1) {
        uint32_t kind = WORD(AREA_1 + KIND), want = GET(wanted) && GET(have) && GET(state) != REFUSED;
        ours = kind == NEXT_KIND;
        if (want && kind == CANON_KIND && keep()) {
            ours = whole(GET(have)) && place(GET(have), NEXT_FIRST);
            if (!ours) {
                (void)place(KEEP, CANON_FIRST);
                PUT(state, REFUSED);
            }
        } else if (!want && ours) {
            (void)place(KEEP, CANON_FIRST);
            ours = 0u;
        }
    }
    begin(program, answer, 0u);
    if (ours) {
        if (!wait(WORD(READY), OURS_MS)) {
            PUT(state, RUNNING);
            return 0u;
        }
        PUT(state, REFUSED);
        (void)place(KEEP, CANON_FIRST);
        begin(program, answer, 0u);
    }
    return wait(WORD(READY), CANONS_MS);
}

/* E0A57B60: a run of the engine has ended. */
CODE void focus_engine_ended(void)
{
    if (GET(state) == RUNNING)
        PUT(state, WORKS);
}

/* Gives where the file is now, or 0. */
CODE static uint32_t load(void)
{
    int32_t fd = A.open(file_name, 0u);
    if (fd < FD_MIN)
        return 0u;
    int32_t got = A.read_file(fd, (void *)(uintptr_t)NEXT, FILE_BYTES);
    (void)A.close(fd);
    return got == (int32_t)FILE_BYTES && whole(NEXT) ? NEXT : 0u;
}

/* 0: a task that may wait. 1: only the interrupts are off. 2: inside an interrupt, or the tasks may not change. */
CODE uint32_t focus_engine_context(void)
{
    uint32_t mode;
    if ((int32_t)WORD(0x100cu) > 0 || (int32_t)WORD(0x102cu) > 0)
        return 2u;
    __asm__ volatile("mrs %0, cpsr" : "=r"(mode));
    return mode >> 7 & 1u;
}

/* E0A31EE8, Canon's own thread, before a run: nothing of it is set yet (first the picture, then the engine's registers in E0A57C54, then the run in E0A57AB0; a start
 * of the program empties those registers). Is the other program to run from here on, it is started now, as Canon does it at a start of detection, and only while no
 * run is on or asked for. So nobody has to open a menu after the camera is switched on. */
CODE void focus_engine_between(void)
{
    uint32_t want = GET(wanted) && GET(have) && GET(state) != REFUSED, kind = WORD(AREA_1 + KIND);
    if (kind != (want ? CANON_KIND : NEXT_KIND) || WORD(DETECTION + 0x28u) || WORD(DETECTION + 0x30u) || focus_engine_context())
        return;
    volatile uint32_t program[2] = {AREA_1, 0u};
    (void)focus_engine_start((const uint32_t *)program, STARTED);
}

CODE void focus_engine_step(void)
{
#if FB_MEMORY
    focus_memory_step();
#endif
    if (CHOSEN != GET(wanted)) {
        if (GET(state) != REFUSED)
            PUT(state, GET(wanted) ? OFF : LOADING);
        PUT(wanted, !GET(wanted));
    }
    focus_tracker_step(GET(wanted) && GET(have) && GET(state) != REFUSED);
    if (!GET(wanted) || GET(state) != LOADING)
        return;
    if (!GET(have)) {
        if (!A.idle() || ((uint32_t (*)(const char *))CARD_READY)(drive) != 1u)
            return;
        PUT(have, load());
        if (!GET(have)) {
            PUT(state, NO_FILE);
            return;
        }
    }
    PUT(state, LOADED);
}

CODE const char *focus_engine_name(void)
{
    return states[!CHOSEN ? OFF : GET(wanted) ? GET(state) : LOADING]; /* the worker comes a little later than the choice in the menu */
}

/* For the menu: "Enable" when all of it runs, else what is still missing. */
CODE const char *focus_engine_all_name(void)
{
    return !CHOSEN || !focus_models_ready() ? focus_models_name() : !focus_engine_newer() ? focus_engine_name() : !focus_tracker_ready() ? focus_tracker_name() : focus_models_name();
}

CODE uint32_t focus_engine_wanted(void)
{
    return GET(wanted);
}

/* 1: the engine runs the newer program now. */
CODE uint32_t focus_engine_newer(void)
{
    return GET(wanted) && (GET(state) == RUNNING || GET(state) == WORKS);
}
