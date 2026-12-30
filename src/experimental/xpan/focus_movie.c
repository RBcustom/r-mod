/* Opt-in --focus-bracket: movies past 30 minutes (see focus_bracket.h, "Movies past 30 min").
 * Canon's MP4 writer keeps its lists in memory, made for 30 minutes at 59.94p, and two of them are smaller than what it compares with. So the movie goes on
 * in a new file before they are full, the way Canon's own does at 4 GB on a card of up to 32 GB: the recorder asks, the writer changes at a whole group of
 * pictures while the recording goes on. For larger cards Canon has no limit of size, and the writer passes over that kind of request, but not over the flag
 * next to it. Should that ever fail, the counts are watched, and the movie ends the way it does at 29:59 before a list or the file's header is full.
 * The limits and where to find them were worked out by WhiteAvocad0 (r-mod issue 12), sedirk (canon-r5-video-firmware) and simoneluconi (magiclantern-eosr);
 * each was read again in the 2.2.1 code. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define TICKS __atomic_load_n(&focus_bracket_state.ticks, __ATOMIC_ACQUIRE)
#define CANON_MS 1799000u    /* 29:59; with a high frame rate Canon's own is 7:29, and stays */
#define LONGEST_MS 35999000u /* 9:59:59 */
#define RAW_MS 7199000u      /* 1:59:59: twice what goes on a card of 1 TB, and Canon's sums hold for longer */
#define SHOWN_MS 3599000u    /* 59:59 */
#define FILE_SECONDS 1680u   /* 28 minutes: at 59.94p the lists have 2 more, and Canon's player takes 30 */
#define FM_PARAM 0xe07d8645u /* (to[8]): of the movie being made; [5] how it is packed */
#define FM_DIVIDE 0xe08089f0u /* ARM code, 64 bits */
#define FM_FILES 0x22a68u      /* files of the last movie, until the message about them is chosen */
#define ALL_I 1u
#define IPB 3u
#define RAW 7u
#define MP4 1u
#define CRX 2u
#define CRX_PICTURES 0x68u /* of the whole movie; the pictures a second are the next one divided by the one after it */
#define CRX_RATE 0x4580u
#define CRX_SCALE 0x4584u
#define CRX_LISTS_2 0x1a08u /* memory of the RAW library for the second file, 0 none */
#define POOLS 0x17b30u     /* Canon's memory for recording; at +0x124 the writers' pool: +4 used, +8 size (294 MB) */
#define POOL_WRITERS 0x124u
#define LISTS_ROOM 0x4000000u /* 64 MB must be left: a second file's lists take 12, and only small things come after them */
#define CRX_AHEAD 1000u    /* the change is asked for some pictures before it comes */
#define CRX_PASSED 1770u   /* seconds in a file, 29:30: the change did not come. Its lists are for 108,000 pictures, 30 minutes at 59.94p */
#define REC_BREAK 0x2394u    /* a byte: 1 a new file was asked for, until the last one is closed */
#define REC_WRITER 0x24d0u
#define WORD(at) (*(volatile uint32_t *)(at))
#define FRESH 250u           /* ticks, 5 s: the writer has said something */
#define PLAYER_FRAMES 36000u /* the player takes 30 minutes at each of its rates (E08E1B9A); this many pass at every one of them */
#define MOST_FRAMES 108000u
#define PARAM_SOUND 0x3cu
#define AAC 0x6134706du /* only then the count of sound at 0x58 is one of rows */
#define FILE_SOUND 0x58u
#define AAC_ROWS 85500u /* room for 86,400 (E0612410), though Canon compares with 108,000 */
#define HEADER_BYTES ((4096u - 512u - 128u) * 1024u) /* of 4 MB: half a MB for all that is not a list, 128 KB for the last rows */

/* The counts in the writer's record of a file, the bytes of a row in the header, and the rows at which to stop: 900 (15 s at 59.94p) before the end. */
static const struct { uint8_t at, bytes; uint16_t hundreds; } lists[] DATA = {
    {0x60u, 4u, 1071u}, {0x64u, 8u, 1071u}, {0x68u, 4u, 1071u}, {0x70u, 1u, 1071u}, /* frames: size, place, key frames, dependence */
    {0x6cu, 8u, 711u}, /* order of the frames: room for 72,000 (E0612458), compared with 108,000 */
    {0x48u, 8u, 1071u}, {0x4cu, 8u, 1071u}, {0x50u, 8u, 1071u}, {0x54u, 8u, 1071u}, {0x44u, 8u, 1071u}, /* place of the sound, four tracks, and time code */
    {0x5cu, 12u, 40u}, /* pieces of sound: room for 4,096, two each second */
    {0x40u, 8u, 4u}};  /* room for 475 (E061248E) */

static uint32_t seen_at, full_at, on_at; /* ticks, 0 never */
static uint32_t mine;       /* a file of the movie ended because of the mod: Canon says at its end that 4 GB were the reason */
static uintptr_t split[2]; /* for each of two recorders the writer that is to change; the writer's task only */
static uintptr_t raw[2];   /* the same task: the RAW writer of each, and the picture its file began with */
static uint32_t begin[2];

/* GUI task: the longest movie, 0 for Canon's own. RAW has another writer; an MP4 made with it, on the other card, is divided by itself. */
CODE static uint32_t movie_on(void)
{
    uint32_t param[8];
    if (!(__atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE) & FB_MOVIE))
        return 0u;
    ((void (*)(uint32_t *))FM_PARAM)(param);
    return param[5] == ALL_I || param[5] == IPB ? LONGEST_MS : param[5] == RAW ? RAW_MS : 0u;
}

/* Task of the writer, for each piece of picture and sound, before Canon adds it. */
CODE void focus_movie_sample(uintptr_t param, uintptr_t file)
{
    uint32_t now = TICKS | 1u, bytes = 0u, full = 0u;
    if (!param || !file)
        return;
    for (uint32_t i = 0u; i < sizeof lists / sizeof *lists; ++i) {
        uint32_t rows = *(const volatile uint32_t *)(file + lists[i].at);
        full |= rows >= 100u * lists[i].hundreds;
        bytes += rows * lists[i].bytes; /* no overflow that matters: such a count is full by itself */
    }
    if (*(const volatile uint32_t *)(param + PARAM_SOUND) == AAC) {
        uint32_t rows = *(const volatile uint32_t *)(file + FILE_SOUND);
        full |= rows >= AAC_ROWS;
        bytes += 4u * rows;
    }
    if (full || bytes >= HEADER_BYTES) /* with two cards there are two files; either one ends the movie */
        __atomic_store_n(&full_at, now, __ATOMIC_RELEASE);
    __atomic_store_n(&seen_at, now, __ATOMIC_RELEASE);
}

/* GUI task, each second of a movie. Canon stops when the time is exactly the limit. */
CODE uint32_t focus_movie_limit(uint32_t limit, uint32_t elapsed)
{
    uint32_t now = TICKS, seen = __atomic_load_n(&seen_at, __ATOMIC_ACQUIRE), full = __atomic_load_n(&full_at, __ATOMIC_ACQUIRE), longest;
    if (limit != CANON_MS || !(longest = movie_on()))
        return limit;
    __atomic_store_n(&on_at, now | 1u, __ATOMIC_RELEASE);
    if (elapsed < CANON_MS)
        return limit;
    if (elapsed >= longest || !seen || now + 1u - seen > FRESH || (full && now + 1u - full <= FRESH)) /* + 1: seen may be odd by one */
        return elapsed;
    return 0u; /* go on */
}

/* GUI task, for the time shown before a movie, which has no place for hours. Card and heat still count as Canon's code does. */
CODE uint32_t focus_movie_left(uint32_t limit)
{
    return limit == CANON_MS && movie_on() ? SHOWN_MS : limit;
}

/* The same for a RAW writer: is the file 28 minutes long? A new movie counts from 0 again. */
CODE static uint32_t raw_split(uintptr_t priv, uint32_t card)
{
    uint32_t pictures = WORD(priv + CRX_PICTURES), rate = WORD(priv + CRX_RATE), time, now = TICKS | 1u;
    if (raw[card] != priv || pictures + CRX_AHEAD < begin[card])
        begin[card] = 0u;
    raw[card] = priv;
    time = (pictures > begin[card] ? pictures - begin[card] : 0u) * WORD(priv + CRX_SCALE); /* below 1.1e8, as the movie ends when no new file comes */
    if (time >= CRX_PASSED * rate)
        __atomic_store_n(&full_at, now, __ATOMIC_RELEASE);
    __atomic_store_n(&seen_at, now, __ATOMIC_RELEASE);
    return rate && WORD(priv + CRX_LISTS_2) && time >= FILE_SECONDS * rate;
}

/* The writer's task, after each write of a recorder: is it time for a new file? (E036FA98) Asked once: Canon's request clears its count of bytes too. */
CODE uint32_t focus_movie_split(uintptr_t recorder)
{
    uintptr_t writer = WORD(recorder + REC_WRITER), priv, param, file;
    uint32_t card = *(const volatile uint8_t *)recorder & 1u, breaking = *(const volatile uint8_t *)(recorder + REC_BREAK), on = __atomic_load_n(&on_at, __ATOMIC_ACQUIRE), slot, long_enough = 0u;
    if (!writer || (WORD(writer) != MP4 && WORD(writer) != CRX) || !(priv = WORD(writer + 0x20u)))
        return 0u;
    if (WORD(writer) == CRX)
        long_enough = raw_split(priv, card);
    if (breaking)
        return breaking == 1u && split[card] == priv;
    split[card] = 0u;
    if (!on || TICKS + 1u - on > FRESH)
        return 0u;
    if (WORD(writer) == MP4) {
        slot = WORD(priv + 0x154u) & 1u;
        param = WORD(priv + 0x134u + 4u * slot);
        file = WORD(priv + 0x13cu + 4u * slot);
        long_enough = param && file && WORD(param + 0x20u) && WORD(param + 0x24u)
                      && WORD(file + 0x60u) * WORD(param + 0x24u) >= FILE_SECONDS * WORD(param + 0x20u); /* 28 minutes: both below 1.1e8 */
    }
    if (!long_enough)
        return 0u;
    split[card] = priv;
    __atomic_store_n(&mine, 1u, __ATOMIC_RELEASE);
    return 1u;
}

/* The start of a RAW movie, after Canon has made the lists of file round (0 first); 1: once more, for the next one (E06236AE). All else in Canon's RAW
 * writer is there for two files in turn, but its loop here goes round once, as no card that takes RAW ever needs a new file: a change then stops the camera. */
CODE uint32_t focus_movie_raw_lists(uintptr_t priv, uint32_t round)
{
    uintptr_t pool = WORD(WORD(POOLS) + POOL_WRITERS);
    uint32_t room = pool ? WORD(pool + 8u) - WORD(pool + 4u) : 0u;
    if (round)
        return 0u;
    WORD(priv + CRX_LISTS_2) = 0u; /* may be left from a movie before */
    return (__atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE) & FB_MOVIE) && room >= LISTS_ROOM && room <= 0x40000000u;
}

/* The same task: the request reaches the writer (E0614D7E). For a card without a limit of size the second flag counts, set after the picture it is for. */
CODE void focus_movie_break(uintptr_t priv, uint32_t kind, uint32_t picture)
{
    for (uint32_t i = 0u; i < 2u; ++i)
        if (kind == 1u && split[i] == priv) {
            split[i] = 0u;
            if (WORD(priv + 0x94u)) {
                WORD(priv + 0x6ecu) = picture;
                __atomic_store_n((uint32_t *)(priv + 0x6c4u), 1u, __ATOMIC_RELEASE);
            }
        }
}

/* The same for a RAW writer (E0627312): the same flags, set after the picture and the next file's name. */
CODE void focus_movie_raw_break(uintptr_t priv, uint32_t kind, uint32_t picture)
{
    for (uint32_t i = 0u; i < 2u; ++i) {
        if (raw[i] == priv)
            begin[i] = picture;
        if (kind == 1u && split[i] == priv) {
            split[i] = 0u;
            if (WORD(priv + 0x80u))
                __atomic_store_n((uint32_t *)(priv + 0x48f0u), 1u, __ATOMIC_RELEASE);
        }
    }
}

/* GUI task, before Canon looks how many files the movie that just ended has (E07AFB4C): from two on it says "exceeded the 4 GB limit", once. */
CODE void focus_movie_told(void)
{
    if (WORD(FM_FILES) >= 2u && __atomic_exchange_n(&mine, 0u, __ATOMIC_ACQ_REL))
        WORD(FM_FILES) = 0u;
}

/* The writer's sum of the sound that belongs to n groups of pictures, in tenths of a sample: past 32 bits after 2:29:07 in Canon's (E061025C, E0610CB8). */
CODE uint32_t focus_movie_sound(uint32_t each, uint32_t n, uint32_t pictures)
{
    return (uint32_t)((uint64_t (*)(uint64_t, uint64_t))FM_DIVIDE)((uint64_t)(each * pictures) * n, 10u);
}

/* The player's check of a movie's length: one that this made is not too long. */
CODE uint32_t focus_movie_frames(uint32_t frames)
{
    return frames > PLAYER_FRAMES && frames <= MOST_FRAMES ? PLAYER_FRAMES : frames;
}
