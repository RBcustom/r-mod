/* Opt-in --focus-bracket, only in a build with FB_GATE: the whole height of the sensor in a 4K movie mode (menu line "Open gate 4.1K"; off at each start).
 *
 * Test: live view and recording. 4K DCI (4K-D) at 29.97p, 25p or 23.98p with Movie digital IS off; every other movie setting is left as it is. The clip is 4096 x 2704.
 * Canon's player takes 4096 only with 2160 lines: focus_gate_play_entry and focus_gate_plays let these through; all else in it goes by the real size and has memory for 8K. Level and bit rate in the clip are those of Canon's 4K.
 *
 * Canon's 4K reads 4112 x 2168 of the sensor's 4112 x 2736. The camera has a sensor mode that reads all of it, MODE, for a kind of photo live view. Where Canon
 * has chosen the mode for a movie (E06E5A3A) that one takes the place of the 4K mode; Canon compares it with the last one and starts the sensor anew by itself,
 * on the way in and on the way out. From there on the mode says for each picture (E034B098) with which records it is developed, so a picture never gets the
 * records of another mode.
 *
 * The records are not in the source: they are made from Canon's own in the ROM. The developer's has two bands, and all its other heights follow from those by
 * the rules in heights(); these have to give Canon's own record first, word for word, else nothing is changed. The small pictures for the autofocus and the
 * subjects keep their size and show the middle of the frame: Canon's places for them have no room for more.
 * How the parts hang together was learned from simoneluconi's open gate for the R6 (magiclantern-eosr); the numbers and the code are the R5's own. */
#include "focus_bracket.h"
#if FB_GATE
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#define SETTLE() __asm__ volatile("dsb" ::: "memory")
#else
#define CODE
#define DATA
#define SETTLE() ((void)0)
#endif
#define GET(what) __atomic_load_n(&(what), __ATOMIC_SEQ_CST)
#define PUT(what, value) __atomic_store_n(&(what), (value), __ATOMIC_SEQ_CST)
#define WORD(address) (*(volatile uint32_t *)(uintptr_t)(address))
#define HALF(address) (*(volatile uint16_t *)(uintptr_t)(address))

#define SCREENS 0x105c4u /* where the record of the movie's resizer for the screens is: +0x18, +0x1c the size it takes; +0x108 one of the last picture's settings, used only to see a change */
#define SHAPE 0x2648cu        /* Canon's table in RAM of where the picture stands on each screen: for the back screen, and SHAPE_NEXT on each time for the two kinds of viewfinder */
#define SHAPE_ROM 0xe20cfc64u /* what Canon fills it with at the start */
#define SHAPE_NEXT 0x210u
#define SHAPE_DCI 0xf0u       /* the row of 4K DCI and 8K DCI; the first row is the one of 3:2 photos */
#define SHAPE_WORDS 12u
#define LIVE_VIEW 0xa37cu     /* where the state of live view is; +0xE9C the core in use */
#define CHOOSE_AGAIN 0xe06ed9f1u /* Canon's service command lv_90fps_off: chooses the sensor mode, and if it is another one sends live view the event (8) that a change of the movie size sends */
#define MOVIE_CORE 2u
#define MODE_4K 0x1bu
#define MODE 0xdu
#define JOB 7u /* 4K DCI without digital IS */
#define SIZE_DCI 3u
#define STATE_IS 0x724u /* digital IS: 0 off, 1 on, 2 enhanced. Not +0x6F8 (size) or +0x708 (made of size and IS): on a change Canon writes those after it has chosen the mode (E06EA13C) */
#define STATE_ROW 0x6f4u /* the row of the timing in use for the movie core; it says how many lines the sensor reads: 560 x 4 for 4K, 700 x 4 for the whole height */
#define ROWS 0xe0f2d324u  /* Canon's row for each mode; it looks it up only when a movie setting changes (E06EA152), not in CHOOSE_AGAIN */
#define MODES 0x44u
#define TIMING 0xadc4u /* where the sensor's timing is: blocks of 20 rows, 16 halfwords each, the sixteenth of a second in the column; then as many words */
#define TIMING_BLOCK 0x280u
#define TIMING_WORDS 0x1180u
#define TIMING_ROW_4K 5u /* the row of MODE is 0 */
#define TIMING_KNOWN 2u  /* 29.97p: the only column that Canon has for the whole height */

#define DEVELOP_AT 0x41b8cu /* Canon's tables in RAM, at JOB */
#define DEVELOP 0xe2065888u
#define DEVELOP_WORDS 324u
#define AFTER_AT 0x308b0u
#define AFTER 0xe1d57d5cu
#define AFTER_WORDS 60u
#define SHRINK 0xe1d57834u
#define SHRINK_WORDS 30u
#define READER_ROW 0xe204e454u
#define READER_ROW_WORDS 18u
#define READER 0xe204eeb8u
#define READER_PHOTO 0xe204f0f0u /* the whole height, but shrunk by two at the end */
#define READER_WORDS 71u
#define SIDE 0xe204fe38u
#define SIDE_WORDS 23u
#define SIDE_2 0xe2050198u
#define SIDE_2_WORDS 32u
#define BAND 11u /* the developer's bands, words 11 and 12; both together are the picture's height */
#define OVER 40u /* the first band is this much more than half, the second as much less */
#define HALF_4K 1080u
#define RINGS 0x260e4u /* where Canon's two rings of pictures for the encoder (CodecMgr) are; made when recording starts, gone soon after it ends */
#define RING_SIZE 0x1bc0u
#define RING_PICTURES 0x13u /* its kind */
#define HALF_ALL 1352u /* 2704 lines: Canon needs a few more than it gives, and has 2736; 8 over a multiple of 16, as 1080 */

enum { OFF, READY, REFUSED };
static uint32_t develop[DEVELOP_WORDS], after[AFTER_WORDS], shrink[SHRINK_WORDS], row[READER_ROW_WORDS], reader[READER_WORDS], side[SIDE_WORDS], side_2[SIDE_2_WORDS];
static uint32_t made, chosen, asked, on, other, pictures; /* other: why the last movie mode was left as it is, 1 to 5; 0, none chosen yet since the switch. asked: Canon's last movie mode has become MODE. on: the last picture is one of it */

CODE static void copy(uint32_t *to, uint32_t from, uint32_t words)
{
    for (uint32_t i = 0u; i < words; ++i)
        to[i] = WORD(from + 4u * i);
}

/* Where the heights are in the developer's record, for the first and the second band, and what each is made of: 8 lines of the band and more (R), a half of that
 * (S), an eighth of the second S (E), or the band itself (B), and what is added. */
enum { B, R, L, S, E, ROWS_R, ROWS_S };
static const struct { uint16_t at[2]; uint8_t of, more[2]; } fields[] DATA = {
    {{0x128u, 0x130u}, B, {23u, 23u}}, {{0x150u, 0x158u}, B, {23u, 23u}}, {{0x180u, 0x190u}, B, {22u, 24u}}, {{0x1a0u, 0x1a8u}, B, {21u, 21u}},
    {{0x1c0u, 0x1c8u}, B, {21u, 21u}}, {{0x1f0u, 0x200u}, B, {21u, 21u}}, {{0x2b8u, 0x2c8u}, B, {35u, 51u}}, {{0x210u, 0x218u}, R, {0u, 0u}},
    {{0x248u, 0x250u}, R, {0u, 0u}}, {{0x268u, 0x270u}, R, {0u, 0u}}, {{0x2e4u, 0x2ecu}, R, {0u, 0u}}, {{0x314u, 0x324u}, R, {0u, 0u}},
    {{0x3a4u, 0x3b4u}, R, {4u, 8u}}, {{0x90u, 0x98u}, R, {0u, 0u}}, {{0x374u, 0x37cu}, L, {0u, 0u}}, {{0x334u, 0x33cu}, S, {0u, 0u}},
    {{0x354u, 0x35cu}, S, {0u, 0u}}, {{0x3d0u, 0x3d8u}, S, {0u, 0u}}, {{0x400u, 0x410u}, S, {0u, 0u}}, {{0x470u, 0x480u}, S, {8u, 8u}},
    {{0xccu, 0xd4u}, S, {0u, 0u}}, {{0x420u, 0x428u}, E, {0u, 0u}}, {{0x74u, 0x7cu}, ROWS_R, {22u, 22u}}, {{0xb0u, 0xb8u}, ROWS_S, {20u, 20u}},
    {{0x288u, 0x290u}, ROWS_R + 2u, {7u, 7u}}};
#define FIRST_LESS 0x498u /* the first S less 8 */

/* Puts the heights for these bands in the record (write), or says whether it has them already. */
CODE static uint32_t heights(uint32_t *record, uint32_t first, uint32_t second, uint32_t write)
{
    uint32_t band[2] = {first, second}, s_1 = (((second + 37u) / 8u + 4u) | 1u) / 2u, same = 1u;
    uint32_t pitch_r = record[0x68u / 4u] + record[0x84u / 4u], pitch_s = record[0xa4u / 4u] + record[0xc0u / 4u];
    for (uint32_t n = 0u; n < 2u; ++n) {
        uint32_t r = (band[n] + 37u) / 8u, l = (r + 4u) | 1u, s = l / 2u;
        for (uint32_t i = 0u; i < sizeof fields / sizeof fields[0]; ++i) {
            uint32_t of = fields[i].of, value = of == B ? band[n] : of == R ? r : of == L ? l : of == S ? s : of == E ? s_1 / 8u : of == ROWS_R ? pitch_r * r : of == ROWS_S ? pitch_s * s : 8u * r;
            value += fields[i].more[n];
            if (of == ROWS_R || of == ROWS_S)
                value = 0u - value;
            uint32_t *at = &record[fields[i].at[n] / 4u];
            if (write)
                *at = value;
            same &= *at == value;
        }
        if (write)
            record[BAND + n] = band[n];
        same &= record[BAND + n] == band[n];
        if (!n) {
            if (write)
                record[FIRST_LESS / 4u] = s - 8u;
            same &= record[FIRST_LESS / 4u] == s - 8u;
        }
    }
    return same;
}

/* A height in a record, only if it was the expected one. */
CODE static uint32_t put(uint32_t *record, uint32_t at, uint32_t was, uint32_t value)
{
    uint32_t same = record[at / 4u] == was;
    record[at / 4u] = value;
    return same;
}

static const uint8_t reader_heights[] DATA = {0x1cu, 0x24u, 0x2cu, 0x34u, 0x3cu, 0x4cu, 0x58u, 0x60u, 0x64u, 0x74u, 0x7cu, 0x94u, 0xa4u, 0xb4u};

/* The records, from Canon's. 0: one of them is not what it has to be. */
CODE static uint32_t make(void)
{
    uint32_t good = WORD(DEVELOP_AT) == DEVELOP && WORD(AFTER_AT) == AFTER;
    for (uint32_t screen = 0u; screen < 3u * SHAPE_NEXT; screen += SHAPE_NEXT)
        for (uint32_t i = 0u; i < 4u * SHAPE_WORDS; i += 4u)
            good &= WORD(SHAPE + SHAPE_DCI + screen + i) == WORD(SHAPE_ROM + SHAPE_DCI + screen + i);
    copy(develop, DEVELOP, DEVELOP_WORDS);
    copy(after, AFTER, AFTER_WORDS);
    copy(shrink, SHRINK, SHRINK_WORDS);
    copy(row, READER_ROW, READER_ROW_WORDS);
    copy(reader, READER, READER_WORDS);
    copy(side, SIDE, SIDE_WORDS);
    copy(side_2, SIDE_2, SIDE_2_WORDS);
    good &= heights(develop, HALF_4K + OVER, HALF_4K - OVER, 0u) && heights(develop, HALF_ALL + OVER, HALF_ALL - OVER, 1u);

    good &= put(after, 0x38u, HALF_4K, HALF_ALL) & put(after, 0x40u, HALF_4K, HALF_ALL) & put(after, 0x5cu, 2u * HALF_4K, 2u * HALF_ALL);
    good &= put(after, 0x68u, 2u * HALF_4K - 1u, 2u * HALF_ALL - 1u) & put(after, 0x88u, 2u * HALF_4K - 1u, 2u * HALF_ALL - 1u);
    good &= put(after, 0xacu, SHRINK, (uint32_t)(uintptr_t)shrink) & put(shrink, 0xcu, 2u * HALF_4K, 2u * HALF_ALL);

    uint32_t was = reader[0x60u / 4u], all = WORD(READER_PHOTO + 0x60u), middle = (all - was) / 2u; /* 2168, 2736 */
    good &= all > was && all >= 2u * HALF_ALL + 8u && !(middle & 3u);
    for (uint32_t i = 0u; i < sizeof reader_heights; ++i)
        reader[reader_heights[i] / 4u] = WORD(READER_PHOTO + reader_heights[i]);
    good &= put(reader, 0xdcu, was, all) & put(reader, 0xecu, was, all);
    good &= put(side, 0x10u, 4u, 4u + middle) & put(side_2, 0x18u, 0u, middle) & put(side_2, 0x20u, was - 1u, was - 1u + middle);
    good &= put(row, 0x2cu, READER, (uint32_t)(uintptr_t)reader) & put(row, 0x30u, SIDE, (uint32_t)(uintptr_t)side) & put(row, 0x44u, SIDE_2, (uint32_t)(uintptr_t)side_2);
    return good;
}

/* The sensor's timing for the whole height in this column. Canon has it for 29.97p; the others have only more lines in a picture, as the 4K mode's own row. */
CODE static uint32_t timing(uint32_t column)
{
    uint32_t at = WORD(TIMING);
    if (at - 0x42b80000u >= 0xc0000u - TIMING_WORDS - 0x500u || (at & 3u) || column < TIMING_KNOWN || column > 4u)
        return 0u;
    for (uint32_t block = 0u; block < 7u; ++block) {
        volatile uint16_t *whole = &HALF(at + block * TIMING_BLOCK), *four_k = &HALF(at + block * TIMING_BLOCK + 32u * TIMING_ROW_4K);
        uint32_t lines = block == 0u || block == 3u, known = whole[TIMING_KNOWN], value = lines ? four_k[column] : known;
        if (!known || !value || (lines && (known != four_k[TIMING_KNOWN] || value < known)) || (whole[column] && whole[column] != value))
            return 0u;
    }
    volatile uint32_t *words = &WORD(at + TIMING_WORDS);
    if (!words[TIMING_KNOWN] || (words[column] && words[column] != words[TIMING_KNOWN]))
        return 0u;
    for (uint32_t block = 0u; block < 7u; ++block) {
        volatile uint16_t *whole = &HALF(at + block * TIMING_BLOCK), *four_k = &HALF(at + block * TIMING_BLOCK + 32u * TIMING_ROW_4K);
        whole[column] = block == 0u || block == 3u ? four_k[column] : whole[TIMING_KNOWN];
    }
    words[column] = words[TIMING_KNOWN];
    SETTLE();
    return 1u;
}

/* The shape on the screens for 17:9 movies: that of photos, or Canon's own. The sensor starts anew after this, and then Canon reads where the picture stands (E06E4AEC); the resizer reads it when
 * the height changes (resize_anew). HDMI keeps the shape of the movie. */
CODE static void shapes(uint32_t whole)
{
    for (uint32_t screen = 0u; screen < 3u * SHAPE_NEXT; screen += SHAPE_NEXT)
        copy((uint32_t *)(uintptr_t)(SHAPE + SHAPE_DCI + screen), SHAPE_ROM + screen + (whole ? 0u : SHAPE_DCI), SHAPE_WORDS);
}

/* The row of the timing goes with the mode; back from the whole height it is Canon's own for the mode. Row 0 is the whole height's; any other is left as it is. */
CODE static void timing_row(uint32_t state, uint32_t mode)
{
    if (mode < MODES && (mode == MODE || !WORD(state + STATE_ROW)))
        WORD(state + STATE_ROW) = WORD(ROWS + 4u * mode);
}

/* E06E5A3A: Canon has chosen the mode of the sensor for a core; movie: what it looked it up by, [0] pictures a second x 100, [2] size, [8] the timing's column. */
CODE void focus_gate_mode(uint32_t state, uint32_t *mode, uint32_t core, const uint32_t *movie)
{
    if (core != MOVIE_CORE)
        return;
    if (!GET(chosen) || GET(made) != READY) {
        PUT(asked, 0u);
        if (GET(made) == READY) {
            shapes(0u);
            timing_row(state, *mode);
        }
        return;
    }
    uint32_t why = *mode != MODE_4K ? 1u : movie[2] != SIZE_DCI ? 2u : (movie[3] | movie[4] | movie[5]) ? 3u : WORD(state + STATE_IS) ? 4u : !timing(movie[8]) ? 5u : 0u, want = !why;
    PUT(other, why);
    PUT(asked, want);
    shapes(want);
    if (want)
        *mode = MODE;
    timing_row(state, *mode);
}

/* The resizer still has the other height: let Canon find one of its settings changed, so that it takes the size anew (focus_gate_shown). Looked at for every picture, so one that comes too early does no harm. */
CODE static void resize_anew(uint32_t whole)
{
    uint32_t record = WORD(SCREENS);
    if (record && !(record & 3u) && record < 0x10000000u && WORD(record + 0x18u) == 4096u && WORD(record + 0x1cu) == 2u * (whole ? HALF_4K : HALF_ALL))
        WORD(record + 0x108u) = 0xffffffffu;
}

/* E034B098: the next picture, with these settings of live view. */
CODE void focus_gate_picture(const uint32_t *settings)
{
    uint32_t want = GET(made) == READY && settings[1] == 1u && settings[0x53cu / 4u] == MODE;
    pictures += want;
    resize_anew(want);
    if (want == GET(on))
        return;
    WORD(DEVELOP_AT) = want ? (uint32_t)(uintptr_t)develop : DEVELOP;
    WORD(AFTER_AT) = want ? (uint32_t)(uintptr_t)after : AFTER;
    PUT(on, want);
}

/* E0587FD8: the raw reader's row for a job; 0, Canon's own. */
CODE const uint32_t *focus_gate_reader(uint32_t job)
{
    return GET(on) && job == JOB ? row : 0;
}

/* E07F63FA: the size of the developed picture, and of the one that is shown. 0: Canon's own. */
CODE uint32_t focus_gate_size(uint32_t job, uint32_t *size)
{
    if (!GET(on) || job != JOB)
        return 0u;
    size[0] = size[2] = 4096u;
    size[1] = size[3] = 2u * HALF_ALL;
    return 1u;
}

/* E037D448 has given the part of a movie picture that the resizer for the screens takes, by its width: always 2160 lines for 3840 and 4096. The two words before the width are the size of the whole
 * picture. The resizer reads it as 2 x 2 parts of half that size; Canon compares both with those of the last picture and sets it up anew by itself. Not for a magnified view, which does not come here. */
CODE void focus_gate_shown(uint32_t *width, uint32_t *height)
{
    if (!GET(on) || width[-2] != 4096u || width[-1] != 2u * HALF_4K)
        return;
    width[-1] = 2u * HALF_ALL;
    if (*height == 2u * HALF_4K)
        *height = 2u * HALF_ALL;
}

/* E05007A2: the ring gets its places for pictures of this size; gives the height. Canon makes it when recording starts, after it has asked for the size of the movie. */
CODE uint32_t focus_gate_ring(uint32_t width, uint32_t height)
{
    return GET(asked) && width == 4096u && height == 2u * HALF_4K ? 2u * HALF_ALL : height;
}

/* A recording gets the whole height: there is no ring for 4K DCI yet (it will be made with that height) or it has places that are high enough. */
CODE static uint32_t recordable(void)
{
    uint32_t ring = WORD(RINGS);
    for (uint32_t i = 0u; ring && i < 2u; ++i, ring += RING_SIZE)
        if (WORD(ring + 8u) == RING_PICTURES && HALF(ring + 0xfcu) == 4096u)
            return HALF(ring + 0xfeu) == 2u * HALF_ALL;
    return GET(asked);
}

/* E038D098 has given the size of a movie by its number: for the encoder and for the file, both when recording starts. A ring that is still there from a recording of 4K keeps Canon's 2160 lines. */
CODE void focus_gate_movie(uint32_t *width, uint32_t *height)
{
    if (GET(on) && *width == 4096u && *height == 2u * HALF_4K && recordable())
        *height = 2u * HALF_ALL;
}

/* E03833F6 has given the size of what the raw reader makes: by its path, for photos, which is shrunk by two. */
CODE void focus_gate_raw(uint32_t *width, uint32_t *height)
{
    if (!GET(on) || !*width)
        return;
    *width = reader[0xd8u / 4u];
    *height = reader[0xdcu / 4u];
}

/* E08EE79E: which part of the sensor the exposure is measured on; 1 is 4K, 4 the whole height. */
CODE uint32_t focus_gate_measure(uint32_t kind)
{
    return kind == 1u && GET(asked) ? 4u : kind;
}

/* E0CF51DA: does the correction with the sensor's dark border (LvBathtubCorrect) take its setup for photos with this mode? Canon counts MODE to the photo modes; that
 * setup writes through a memory channel that the movie's developing uses, and Canon stops the camera (Err 70). 1: take the 4K one. */
CODE uint32_t focus_gate_no_photo(uint32_t mode)
{
    return GET(on) && mode == MODE;
}

/* E093AAA4: is this the player's fault for a width of 4096 with other than 2160 lines (E08E5EB4)? Then Canon's program goes on and gives the number of 4K DCI, by which the player only chooses how
 * its resizer works. Clips get there after E08E1C26, so it is 4096 x 2704. */
CODE uint32_t focus_gate_plays(uint32_t text, uint32_t line)
{
    return text == 0xe08e1760u && line == 0x1373u;
}

CODE void focus_gate_report(volatile uint32_t *row)
{
    const uint32_t is[8] = {0x45544147u, GET(chosen), GET(asked), GET(on), GET(other), GET(pictures), WORD(DEVELOP_AT), WORD(AFTER_AT)}; /* "GATE" */
    for (uint32_t i = 0u; i < 8u; ++i)
        row[i] = is[i];
}

CODE void focus_gate_choose(void)
{
    if (!GET(chosen) && GET(made) == OFF)
        PUT(made, make() ? READY : REFUSED);
    PUT(other, 0u);
    PUT(chosen, !GET(chosen) && GET(made) == READY);
    uint32_t state = WORD(LIVE_VIEW);
    if (GET(made) == READY && state && WORD(state + 0xe9cu) == MOVIE_CORE)
        ((void (*)(void))(uintptr_t)CHOOSE_AGAIN)();
}

/* How far it got: "Wait for movie" until Canon chooses a movie mode. */
static const char names[11][16] DATA = {"Disable", "Not possible", "Running", "No picture yet", "Wait for movie", "Other mode 1", "Other mode 2", "Other mode 3", "Other mode 4", "Other mode 5", "Only live view"}; /* the last: running, but a recording would have 2160 lines */
CODE const char *focus_gate_name(void)
{
    return names[GET(made) == REFUSED ? 1u : !GET(chosen) ? 0u : GET(asked) ? (!GET(on) ? 3u : recordable() ? 2u : 10u) : 4u + GET(other)];
}
#endif
