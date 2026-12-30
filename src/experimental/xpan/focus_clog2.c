/* Opt-in --focus-bracket: C-Log2, by its name in Canon's menu, in place of C-Log3 (see focus_bracket.h, "C-Log2"). */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define BLOCK 0x2112cu        /* Canon's C-Log3 block, from the start of its colour data */
#define BLOCK_WORDS (0xe88u / 4u)
#define CURVES 10u
#define POINTS 25u
#define CURVE_WORDS 33u
#define BLACK (0xc08u / 4u)     /* the black level, x 2, in a row of three words per curve: 0 in Canon's normal pictures, 256 in C-Log3 */
static const uint16_t sets[2] DATA = {0xc4u / 4u, 0x6d4u / 4u}; /* the curves for colour and for brightness, the same in Canon's block */
/* The knee before each curve: where it bends (of 16384), the slope below and the slope above that, x 256. Canon begins every picture with the first row. */
static const uint16_t knees[2] DATA = {0x730u + 0x328u, 0x730u + 0x4ccu};
static const uint32_t straight[3] DATA = {0x800u, 0x100u, 0x100u};
static const uint32_t bent[3] DATA = {0x30c00u, 0x300u, 0x89u}; /* shadows x 3, so that the 25 points are enough for them; the end stays the end */
#include "focus_clog2_curves.h"

#define CHOSEN (__atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE) & FB_CLOG2)
static uint32_t refused; /* the knee was not as in Canon's own settings: nothing is changed then */
static uint32_t in_use; /* the last colours Canon set up for C-Log3 are ours: files made now are C-Log2 */
static uint32_t filled;
static uint32_t block[BLOCK_WORDS];

CODE uint32_t focus_clog2_shown(void)
{
    return CHOSEN && !__atomic_load_n(&refused, __ATOMIC_ACQUIRE);
}

/* GUI task, as every other change of state.more. */
CODE static void choose(uint32_t on)
{
    uint32_t more = __atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE);
    __atomic_store_n(&focus_bracket_state.more, on ? more | FB_CLOG2 : more & ~FB_CLOG2, __ATOMIC_RELEASE);
}

/* Canon's list for "Canon Log": a record of 12 words, with the functions that read and set the property, and one of 51: the list's number, then 10 rows of
 * {text, 0, value, function: may it be chosen, 0}. It keeps the place of each in its tables, and every reader multiplies that by the size of a record, in 32
 * bits. So a place can be given that leads to a copy of ours. The property itself only ever gets Canon's own values: without the card C-Log2 is C-Log3. */
#define LIST_ID 0x15u
#define LIST_AT ((volatile uint32_t *)(uintptr_t)0x3e6a0u) /* word 1: place of the first record, 2: of the second */
#define RECORDS 0xe2038b1cu
#define LISTS 0xe203944cu
#define RECORD_WORDS 12u
#define LIST_WORDS 51u
#define THIRD 0xaaaaaaabu       /* 1/3 and 1/51, multiplied in 32 bits */
#define FIFTY_FIRST 0xfafafafbu
#define LOG3 3u
#define LOG2 4u /* only in our list */
#define ROW(n) (1u + 5u * (n))
static uint32_t record_room[RECORD_WORDS + 3u] __attribute__((aligned(16)));
#define record (record_room + 3) /* a multiple of 16 away from Canon's table */
static uint32_t list[LIST_WORDS];
static const uint32_t texts[6] DATA = {0u, 0x13u, 2u, 0x268du, LOG3, FB_TEXT_CLOG2};

CODE static uint32_t log_get(void)
{
    uint32_t log = ((uint32_t (*)(void))0xe07dd3e7u)();
    return log == LOG3 && CHOSEN ? LOG2 : log;
}

CODE static uint32_t log_set(uint32_t log)
{
    choose(log == LOG2);
    ((void (*)(uint32_t))0xe07dd3d7u)(log == LOG2 ? LOG3 : log);
    return 0u;
}

CODE void focus_clog2_list(uint32_t id)
{
    if (id != LIST_ID)
        return;
    const volatile uint32_t *from = (const volatile uint32_t *)(uintptr_t)(RECORDS + 4u * RECORD_WORDS * LIST_AT[1]);
    const volatile uint32_t *rows = (const volatile uint32_t *)(uintptr_t)(LISTS + 4u * LIST_WORDS * LIST_AT[2]);
    if (from[0] != LIST_ID || rows[0] != LIST_ID || rows[ROW(2u) + 2u] != LOG3 || rows[ROW(3u) + 3u])
        return;
    volatile uint32_t *to = record;
    for (uint32_t i = 0u; i < RECORD_WORDS; ++i)
        to[i] = from[i];
    to[7] = (uint32_t)(uintptr_t)log_get;
    to[8] = (uint32_t)(uintptr_t)log_set;
    to = list;
    for (uint32_t i = 0u; i < LIST_WORDS; ++i)
        to[i] = rows[i];
    to[ROW(3u)] = FB_TEXT_CLOG2;
    to[ROW(3u) + 2u] = LOG2;
    to[ROW(3u) + 3u] = rows[ROW(2u) + 3u];
    LIST_AT[1] = ((uint32_t)(uintptr_t)record - RECORDS) / 16u * THIRD;
    LIST_AT[2] = ((uint32_t)(uintptr_t)list - LISTS) / 4u * FIFTY_FIRST;
}

/* What Canon's page of the log settings writes beside "Canon Log". */
CODE const uint32_t *focus_clog2_texts(void)
{
    return CHOSEN ? texts : (const uint32_t *)(uintptr_t)0xe1fe3a00u;
}

/* The number of the log in the file's information: ExifTool's CanonLogVersion, 2 is C-Log2. */
CODE uint32_t focus_clog2_label(uint32_t log)
{
    return log == LOG3 && __atomic_load_n(&in_use, __ATOMIC_ACQUIRE) ? 2u : 0u;
}

CODE static void fill(uint32_t rom_block)
{
    const volatile uint32_t *rom = (const volatile uint32_t *)(uintptr_t)rom_block;
    volatile uint32_t *copy = block; /* volatile: no memcpy is linked */
    for (uint32_t i = 0u; i < BLOCK_WORDS; ++i)
        copy[i] = rom[i];
    for (uint32_t n = 0u; n < CURVES; ++n) {
        copy[BLACK + 3u * n] = 95u * 2u; /* black in Canon's C-Log2 formula, of 1023 */
        for (uint32_t s = 0u; s < 2u; ++s) {
            const uint16_t *from = curves[n];
            volatile uint32_t *to = copy + sets[s] + CURVE_WORDS * n;
            for (uint32_t i = 0u; i < POINTS; ++i)
                to[i] = from[i];
            to[26] = (to[26] & 0xffff0000u) | from[POINTS];
            to[27] = from[POINTS + 1u] | (uint32_t)from[POINTS + 2u] << 16;
            to[28] = from[POINTS + 3u];
            to[29] = from[POINTS + 4u] | (uint32_t)from[POINTS + 5u] << 16;
            to[30] = from[POINTS + 6u];
            to[31] = from[POINTS + 7u] | (uint32_t)from[POINTS + 8u] << 16;
            to[32] = from[POINTS + 9u];
        }
    }
}

/* Canon adds BLOCK to what this returns, and copies one curve of that block, with its other values, to the settings for the image chip, which
 * begin in picture. It has just begun those with its defaults and sets no knee after this. */
CODE uint32_t focus_clog2_base(uint32_t base, uintptr_t picture)
{
    uint32_t odd = 0u;
    __atomic_store_n(&in_use, 0u, __ATOMIC_RELEASE);
    if (!CHOSEN)
        return base;
    for (uint32_t i = 0u; i < 3u; ++i)
        odd |= (((const volatile uint32_t *)(picture + knees[0]))[i] ^ straight[i]) | (((const volatile uint32_t *)(picture + knees[1]))[i] ^ straight[i]);
    __atomic_store_n(&refused, !!odd, __ATOMIC_RELEASE);
    if (odd)
        return base;
    for (uint32_t i = 0u; i < 3u; ++i)
        ((volatile uint32_t *)(picture + knees[0]))[i] = ((volatile uint32_t *)(picture + knees[1]))[i] = bent[i];
    if (!__atomic_load_n(&filled, __ATOMIC_ACQUIRE)) {
        fill(base + BLOCK);
        __atomic_store_n(&filled, 1u, __ATOMIC_RELEASE);
    }
    __atomic_store_n(&in_use, 1u, __ATOMIC_RELEASE);
    return (uint32_t)(uintptr_t)block - BLOCK;
}
