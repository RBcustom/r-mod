/* Opt-in --focus-bracket, only in a build with FB_MEMORY: Canon's working memory on the card, to read on a computer (menu line "Save memory").
 *
 * It only reads. SET in the menu starts a wait of 15 s, to go back to live view; then one piece for each tick of the worker goes to B:/R5MEM1.BIN, the next time
 * to 2, at most 4 for each start of the camera. Every page of 4 KB is looked up in the processor's own tables first and left out when it is not there. No
 * registers of the hardware are read: reading those can do something.
 * The file holds everything the camera has in memory, its owner's name too: for the owner's own computer only. tools of the private folder read it. */
#include "crop_store.h"
#include "focus_bracket.h"
#if FB_MEMORY
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define A focus_store_api
#define GET(what) __atomic_load_n(&(what), __ATOMIC_SEQ_CST)
#define PUT(what, value) __atomic_store_n(&(what), (value), __ATOMIC_SEQ_CST)
#define CARD_READY 0xe07e4861u
#define FD_MIN 3
#define ROOM 0x0e4cbc00u /* in the gap of Canon's memory map, behind the tracker's part */
#define PIECE 0x10000u
#define PAGE 0x1000u
#define FILES 4u
#define WAIT_TICKS 750u /* 15 s */
#define ABSENT 0xdeaddeadu
static const struct { uint32_t from, bytes; } focus_memory_areas[] DATA = {
    {0u, 0x12d0000u},          /* Canon's variables and what its tasks have asked for */
    {0x42b80000u, 0xc0000u},   /* areas 0 and 1 of Canon's memory map: next to them the R6 has the settings of the sensor */
    {0x42c40000u, 0x8c0000u}};
#define AREAS (sizeof(focus_memory_areas) / sizeof(focus_memory_areas[0]))
static const char paths[FILES][16] DATA = {"B:/R5MEM1.BIN", "B:/R5MEM2.BIN", "B:/R5MEM3.BIN", "B:/R5MEM4.BIN"}, drive[] DATA = "B:/";
enum { READY, SOON, WRITING, SAVED, FAILED = SAVED + FILES, FULL, NAMES };
static const char names[NAMES][12] DATA = {"Press SET", "In 15 s", "Writing", "Saved 1", "Saved 2", "Saved 3", "Saved 4", "Failed", "4 is all"};
static uint32_t state, asked_at, files, area, at;
static int32_t file;

/* Whether the kernel may read there: the processor's own answer, which never faults. */
CODE static uint32_t there(uint32_t address)
{
#ifdef OBSERVER_FIRMWARE
    uint32_t was, answer;
    __asm__ volatile("mrs %0, cpsr" : "=r"(was));
    __asm__ volatile("cpsid i");
    __asm__ volatile("mcr p15, 0, %1, c7, c8, 0\n\tisb\n\tmrc p15, 0, %0, c7, c4, 0" : "=r"(answer) : "r"(address));
    if (!(was & 0x80u))
        __asm__ volatile("cpsie i");
    return !(answer & 1u);
#else
    return address != 0u;
#endif
}

CODE static void end(uint32_t how)
{
    (void)A.close(file);
    (void)A.flush(drive);
    if (how != FAILED)
        PUT(files, GET(files) + 1u);
    PUT(state, how);
}

/* GUI task: the menu line. */
CODE void focus_memory_ask(void)
{
    uint32_t now = GET(state);
    if (now == SOON || now == WRITING)
        return;
    PUT(asked_at, __atomic_load_n(&focus_bracket_state.ticks, __ATOMIC_ACQUIRE));
    PUT(state, GET(files) == FILES ? FULL : SOON);
}

CODE const char *focus_memory_name(void) { return names[GET(state)]; }

/* Worker, every tick. */
CODE void focus_memory_step(void)
{
    uint32_t now = GET(state);
    if ((now != SOON && now != WRITING) || !A.idle())
        return;
    if (now == SOON) {
        if (__atomic_load_n(&focus_bracket_state.ticks, __ATOMIC_ACQUIRE) - GET(asked_at) < WAIT_TICKS || ((uint32_t (*)(const char *))CARD_READY)(drive) != 1u)
            return;
        (void)A.remove(paths[GET(files)]); /* absent is fine */
        file = A.create(paths[GET(files)]);
        if (file < FD_MIN) {
            PUT(state, FAILED);
            return;
        }
        area = at = 0u;
        PUT(state, WRITING);
        return;
    }
    volatile uint32_t *to = (volatile uint32_t *)(uintptr_t)ROOM;
    for (uint32_t page = 0u; page < PIECE; page += PAGE) {
        uint32_t from = focus_memory_areas[area].from + at + page, here = there(from);
        for (uint32_t i = 0u; i < PAGE; i += 4u)
            *to++ = here ? *(const volatile uint32_t *)(uintptr_t)(from + i) : ABSENT;
    }
    uint32_t phys[2] = {0u, 0u};
    if (A.map(phys, ROOM, PIECE, 0u, 1u)) {
        end(FAILED);
        return;
    }
    int32_t wrote = A.write64(file, 0u, phys[0], phys[1], PIECE);
    (void)A.unmap(ROOM, PIECE, 0u, 1u);
    if (wrote != (int32_t)PIECE) {
        end(FAILED);
        return;
    }
    at += PIECE;
    if (at == focus_memory_areas[area].bytes) {
        at = 0u;
        if (++area == AREAS)
            end(SAVED + GET(files));
    }
}
#endif
