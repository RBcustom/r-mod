/* Opt-in --focus-bracket: a sound for each photo with the electronic shutter (see focus_bracket.h, "Shutter sound"). Worker task only.
 * Made and played as r-mod's screenshot click is: tone_gen.c, the tests before it of rec_tone.c, Canon's SE_BeepStart. */
#include "focus_bracket.h"
#include "rec_tone.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define MOST 8u           /* more at once is not photos */
#define TRIES 4u          /* ticks of 20 ms a sound waits for Canon's own, such as the AF beep; later than that it would not fit the photo */
#define APART 2u          /* ticks: Canon's sound task may not have begun with the last one yet */
#define OVER 10u          /* ticks after which the last one has surely ended: only then is another made in its place */
#define SAMPLES 2144u     /* the longest, 44 ms, and up to a multiple of 16 */
#define P(hz, amplitude, decay) {TONE_PHASE_INC(hz), amplitude, decay}
#define SOUNDS (FB_SOUNDS - 1u)

static const struct tone_segment segments[] DATA = {
    {TONE_SAMPLES_MS(8), 3u, 4u, 5u, 0u, {P(1600, 12000u, 500u), P(3200, 12000u, 683u), P(4800, 8000u, 1000u)}}, /* as a shutter that opens */
    {TONE_SAMPLES_MS(22), 0u, 0u, 0u, 0u, {{0u, 0u, 0u}}},
    {TONE_SAMPLES_MS(14), 2u, 4u, 6u, 0u, {P(1200, 16000u, 300u), P(2400, 16000u, 400u)}},                      /* and closes */
    {TONE_SAMPLES_MS(8), 2u, 4u, 5u, 0u, {P(3200, 18000u, 683u), P(4800, 12000u, 1000u)}},                      /* click */
    {TONE_SAMPLES_MS(40), 1u, 6u, 6u, 0u, {P(2000, 24000u, 0u)}}};                                             /* beep */
static const struct { uint8_t first, count; } sounds[SOUNDS] DATA = {{0u, 3u}, {3u, 1u}, {4u, 1u}};
#define pcm focus_sound_pcm
int16_t focus_sound_pcm[SAMPLES] __attribute__((aligned(64))); /* the chosen one; once Canon has found a fault, focus_tracker.c writes its note from here */
/* Canon's record of a sound: 1, samples, bytes, ..., 5, ..., 48 kHz, 16 bits, one channel (tools/audio_profile.py) */
static uint32_t record[16] __attribute__((aligned(32)));

/* When a sound is chosen, and never while the last one may still play. */
CODE static uint32_t make(uint32_t i)
{
    uint32_t samples = tone_gen_fill(pcm, SAMPLES, &segments[sounds[i].first], sounds[i].count);
    if (!samples)
        return 0u;
    volatile uint32_t *to = record;
    to[0] = 1u;
    to[1] = (uint32_t)(uintptr_t)pcm;
    to[2] = 2u * samples;
    to[5] = 5u;
    to[9] = TONE_RATE_HZ / 1000u;
    to[10] = 16u;
    to[11] = 1u;
    rec_tone_api.clean(pcm, 2u * samples);
    rec_tone_api.clean(record, sizeof record);
    return i + 1u;
}

CODE void focus_sound_step(void)
{
    static uint32_t made, seen, tries, rest, plays; /* made: the sound that is in the buffer */
    uint32_t chosen = FB_SOUND_FIELD(__atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE)), ctx = rec_tone_api.read(FB_CTX_SLOT);
    uint32_t count = focus_ahead_exposures(), more = count - seen;
    seen = count;
    if (rest)
        --rest;
    if (plays)
        --plays;
    if (!chosen) {
        tries = 0u;
        return;
    }
    if (made != chosen && !plays)
        made = make(chosen - 1u);
    if (more - 1u < MOST)
        tries = focus_ahead_quiet() ? 0u : rec_tone_api.read(ctx + FB_CTX_MODE) == FB_ELECTRONIC ? TRIES : 0u;
    if (!tries || rest || made != chosen)
        return;
    --tries;
    struct rec_tone_attempt attempt;
    if (rec_tone_preflight(&attempt, REC_TONE_STOP_ACTRL_MASK) != REC_TONE_PF_OK) /* that mask: not while a movie is recorded */
        return;
    (void)rec_tone_api.beep_start(REC_TONE_SE_ID, record);
    tries = 0u;
    rest = APART;
    plays = OVER;
}
