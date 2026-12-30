/* Opt-in --focus-bracket: the frame rate of Low-speed, the zebra look and the switches after power-off, in B:/R5FPS.CFG on the SD card (512 bytes).
 *
 * The same way as crop_store.c (see crop_store.h for the timing, the idle test and why the read is uncached): worker task,
 * load once as soon as Canon reports the card ready (from 1 s after the start), save half a second after the last change, both
 * only while the camera is idle. A missing, short or damaged file means Canon's own rate and no zebras. A failed save is tried again at the next change only. */
#include "crop_store.h"
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#include "crop_ratio.h"
#include "hw_jpeg_inject.h"
#include "root_native.h"
#if defined(R5_SCREENSHOT) && R5_SCREENSHOT
#include "one_press.h"
#endif
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define A focus_store_api
#define BOOT_TICKS 48u  /* 20 ms each */
#define RETRY_TICKS 16u /* a power of two: between two looks whether the card is ready */
#define NOTES_TICKS 250u /* 5 s: not between two photos of a slow stack */
#define QUIET_TICKS 25u
#define CARD_READY 0xe07e4861u /* Canon's MountCheck(drive), 1: mounted */
#define MAGIC UINT32_C(0x31535046) /* "FPS1" */
#define FD_MIN 3 /* Canon's own files use 0..2 */

static const char path[] DATA = "B:/R5FPS.CFG", drive[] DATA = CROP_STORE_DRIVE;
static uint32_t file[CROP_STORE_BYTES / 4u] __attribute__((aligned(64))); /* magic, rate, ~rate, zebra, ~zebra, options, ~options, extras, ~extras, buttons, ~buttons, front, ~front, noted, notes, more, ~more, custom, ~custom, zeros */
static uint32_t loaded, seen, saved, changed_tick; /* most choices: rate | front << 4 | zebra << 8 | options << 16 */
_Static_assert(FB_RATES < 16u && FB_FRONTS <= 16u && FB_ZEBRAS < 16u, "half a byte each");
#define MORE (14u + FB_NOTES)
static uint32_t seen_extras, saved_extras, seen_buttons, saved_buttons, seen_more, saved_more, seen_custom, saved_custom, seen_noted, saved_noted;
_Static_assert(MORE + 4u <= CROP_STORE_BYTES / 4u, "the notes and what follows them fit");

CODE static uint32_t buttons_valid(uint32_t buttons)
{
    for (uint32_t press = 0u; press < FB_PRESSES; ++press)
        if (fb_job(buttons, press) >= FB_JOBS)
            return 0u;
    return 1u;
}

#if FB_LOG
/* For a test: what Canon chooses the speed of High-speed + by (its record at [0x12644], see focus_wifi_speed_entry). A new entry when the speed, the table,
 * Wi-Fi, the slot or a battery's type changes and after each start; within one, the lowest voltage and the highest resistance. Only read. tools/speed_log.py. */
#define SPEEDS (MORE + 4u)
#define SPEED_KEPT 8u
#define SPEED_MARK 0x53500000u /* "SP", then how many there were */
#define SPEED_KEY 0xff00ffffu
#define RATES_KEPT 16u /* behind them, see rate_step */
#define SPEED_WORDS (2u + 3u * SPEED_KEPT + RATES_KEPT)
static uint32_t speeds[SPEED_WORDS], speed_on, speed_new;
_Static_assert(SPEEDS + SPEED_WORDS <= CROP_STORE_BYTES / 4u, "the speeds fit behind the rest");

CODE static void speed_step(uint32_t now)
{
    uint32_t from = *(const volatile uint32_t *)(uintptr_t)0x12644u;
    if (!from || from & 3u || from >= 0x40000000u) /* not made yet */
        return;
    const volatile uint32_t *is = (const volatile uint32_t *)(uintptr_t)from;
    uint32_t table = is[20] - 0xe16f59d4u, volts = is[4] & 0xffffu, ohms = is[3] / 1000u;
    uint32_t what = (is[21] & 15u) | (table == 0u ? 0u : table == 0x360u ? 1u : table == 0x6c0u ? 2u : 3u) << 4 | (is[18] & 15u) << 8 | (is[5] & 15u) << 12 |
                    (is[12] & 255u) << 16 | (is[6] & 15u) << 24 | (is[9] & 15u) << 28;
    uint32_t lens = (is[13] & 1u) | (is[14] & 1u) << 1 | (is[15] & 1u) << 2 | (is[16] & 1u) << 3 | (is[17] & 1u) << 4 | (is[24] & 15u) << 5;
    if (ohms > 0xffffu)
        ohms = 0xffffu;
    uint32_t count = speeds[0] & 0xffffu;
    if ((speeds[0] & 0xffff0000u) != SPEED_MARK)
        count = 0u;
    uint32_t *at = &speeds[1u + 3u * ((count - 1u) % SPEED_KEPT)];
    if (!speed_on || (at[0] ^ what) & SPEED_KEY) {
        speed_on = 1u;
        at = &speeds[1u + 3u * (count % SPEED_KEPT)];
        at[1] = volts | ohms << 16;
        speeds[0] = SPEED_MARK | ((count + 1u) & 0xffffu);
    } else if (volts < (at[1] & 0xffffu) || ohms > at[1] >> 16) {
        at[1] = (volts < (at[1] & 0xffffu) ? volts : at[1] & 0xffffu) | (ohms > at[1] >> 16 ? ohms : at[1] >> 16) << 16;
    } else {
        return;
    }
    at[0] = what;
    at[2] = (now / 50u) << 16 | lens;
    speed_new = 1u;
}

/* For a test: how many pictures a second the library works on while the autofocus runs (AF-ON), whatever it follows. For each second one of four kinds, under
 * 45, 75, 105 or over it; seconds of the same kind one after the other are one word: seconds << 24 | what is followed << 16 | most << 8 | least. Only read. */
CODE static void rate_step(void)
{
    static uint32_t from, picture, seen_pictures, kind; /* kind: 0 none yet, 1 to 4 */
    uint32_t *head = &speeds[1u + 3u * SPEED_KEPT], settings = *(const volatile uint32_t *)(uintptr_t)0x20f5cu, data = *(const volatile uint32_t *)(uintptr_t)0x20d04u;
    if (!settings || settings & 3u || settings >= 0x40000000u || !data || data & 3u || data >= 0x40000000u || *(const volatile uint32_t *)(uintptr_t)(settings + 0x124u) == 0xf0u) {
        from = 0u; /* it does not run */
        kind = 0u;
        return;
    }
    uint32_t now = ((uint32_t (*)(void))0xe07cee49u)() | 1u, is = *(const volatile uint16_t *)(uintptr_t)0x20c72u;
    if (!from) {
        from = now;
        picture = is;
        seen_pictures = 0u;
        return;
    }
    seen_pictures += (is - picture) & 0xffffu;
    picture = is;
    if (now - from < 1000000u)
        return;
    from = now;
    uint32_t rate = seen_pictures > 255u ? 255u : seen_pictures, was = kind;
    seen_pictures = 0u;
    kind = rate < 45u ? 1u : rate < 75u ? 2u : rate < 105u ? 3u : 4u;
    uint32_t count = (head[0] >> 16) == 0x4654u ? head[0] & 0xffffu : 0u; /* "FT" */
    if (kind != was) {
        head[1u + count % RATES_KEPT] = 255u;
        head[0] = 0x46540000u | ((++count) & 0xffffu);
    }
    uint32_t *at = &head[1u + (count - 1u) % RATES_KEPT], least = *at & 255u, most = *at >> 8 & 255u, seconds = *at >> 24;
    *at = (seconds < 255u ? seconds + 1u : 255u) << 24 | (*(const volatile uint32_t *)(uintptr_t)(data + 0x7d40u) & 255u) << 16 | (rate > most ? rate : most) << 8 | (rate < least ? rate : least);
    speed_new = 1u;
}
#endif

CODE static uint32_t load(void)
{
    int32_t fd = A.open(path, 0u);
    if (fd < FD_MIN)
        return 0u;
    const volatile uint32_t *f = A.uncached(file, CROP_STORE_BYTES);
    int32_t got = A.read_file(fd, (void *)(uintptr_t)f, CROP_STORE_BYTES);
    (void)A.close(fd);
    uint32_t rate = f[1], zebra = f[3], options = f[5] & ~FB_OPTIONS_NEW, job = FB_JOB_FIELD(options, FB_RATE_SHIFT);
    if (got != (int32_t)CROP_STORE_BYTES || f[0] != MAGIC || f[2] != ~rate || rate > FB_RATES)
        return 0u;
    if (f[4] == ~zebra && zebra <= FB_ZEBRAS) /* build 9 stored no zebra, those before 19 no options */
        rate |= zebra << 8;
    if (!(f[5] & FB_OPTIONS_NEW) && job && job < FB_OLD_JOBS) /* an older build's choice stays; its "off" was the default and becomes the new one */
        options = (options & ~(7u << FB_RATE_SHIFT)) | ((job < 2u ? job + FB_OLD_JOBS : job) - 2u) << FB_RATE_SHIFT;
    if (FB_FLASH_FIELD(options) == 3u) /* a test of build 46: "Enable"; its other test, 2, is now the X2T's */
        options = (options & ~(31u << FB_FLASH_SHIFT)) | 1u << FB_FLASH_SHIFT;
    if (f[6] == ~f[5] && options <= 0xffffu && FB_FLASH_FIELD(options) <= FB_FLASH_LAST && FB_JOB_FIELD(options, FB_TRASH_SHIFT) < FB_OLD_JOBS &&
        FB_JOB_FIELD(options, FB_RATE_SHIFT) < FB_OLD_JOBS) {
        job = FB_JOB_FIELD(options, FB_RATE_SHIFT) + FB_JOB_SHUTTER;
        saved_buttons = ((job < FB_OLD_JOBS ? job : job - FB_OLD_JOBS) ^ FB_JOB_SHUTTER) << 8u * FB_PRESS_RATE |
                        (FB_JOB_FIELD(options, FB_TRASH_SHIFT) ^ FB_JOB_SUBJECT) << 8u * FB_PRESS_TRASH;
        rate |= (options & ~(7u << FB_TRASH_SHIFT | 7u << FB_RATE_SHIFT)) << 16;
    }
    if (f[10] == ~f[9] && buttons_valid(f[9])) /* builds before 38 stored none; theirs are in the options */
        saved_buttons = f[9];
    if (f[8] == ~f[7] && FB_FRAMES_FIELD(f[7]) < FB_FRAMES_KINDS && FB_BODY_FIELD(f[7]) < FB_BODY_KINDS && FB_DELAY_FIELD(f[7]) < FB_DELAYS && FB_ZONE_FIELD(f[7], FB_ZONE_WIDTH_SHIFT) < FB_ZONE_WIDTHS &&
        FB_ZONE_FIELD(f[7], FB_ZONE_HEIGHT_SHIFT) < FB_ZONE_HEIGHTS) /* builds before 37 stored none */
        saved_extras = f[7];
    if (f[12] == ~f[11] && f[11] < FB_FRONTS) /* builds before 57 stored none */
        rate |= f[11] << 4;
    if (f[MORE + 1u] == ~f[MORE] && FB_MORE_GOOD(f[MORE])) /* builds before 62 stored none */
        saved_more = f[MORE];
    if (f[MORE + 3u] == ~f[MORE + 2u] && FB_CUSTOM_GOOD(f[MORE + 2u])) /* builds before 114 stored none */
        saved_custom = f[MORE + 2u];
#if FB_LOG
    if ((f[SPEEDS] & 0xffff0000u) == SPEED_MARK && (f[SPEEDS + 1u + 3u * SPEED_KEPT] >> 16 == 0x4654u || !f[SPEEDS + 1u + 3u * SPEED_KEPT]))
        for (uint32_t i = 0u; i < SPEED_WORDS; ++i)
            speeds[i] = f[SPEEDS + i];
#endif
    if (!focus_bracket_state.noted) { /* for a test, see focus_far.c */
        for (uint32_t i = 0u; i < FB_NOTES; ++i)
            focus_bracket_state.notes[i] = f[14u + i];
        seen_noted = saved_noted = f[13];
        __atomic_store_n(&focus_bracket_state.noted, saved_noted, __ATOMIC_RELEASE);
    }
    return rate;
}

CODE static void save(uint32_t all, uint32_t extras, uint32_t buttons)
{
    volatile uint32_t *f = file; /* volatile: no memset is linked */
    for (uint32_t i = 0u; i < CROP_STORE_BYTES / 4u; ++i)
        f[i] = 0u;
    f[0] = MAGIC;
    f[1] = all & 15u;
    f[2] = ~f[1];
    f[3] = all >> 8 & 15u;
    f[4] = ~f[3];
    f[5] = all >> 16 | FB_OPTIONS_NEW;
    f[6] = ~f[5];
    f[7] = extras;
    f[8] = ~extras;
    f[9] = buttons;
    f[10] = ~buttons;
    f[11] = all >> 4 & 15u;
    f[12] = ~f[11];
    f[13] = saved_noted;
    f[MORE] = saved_more;
    f[MORE + 1u] = ~f[MORE];
    f[MORE + 2u] = saved_custom;
    f[MORE + 3u] = ~saved_custom;
    for (uint32_t i = 0u; i < FB_NOTES; ++i)
        f[14u + i] = __atomic_load_n(&focus_bracket_state.notes[i], __ATOMIC_RELAXED);
#if FB_LOG
    for (uint32_t i = 0u; i < SPEED_WORDS; ++i)
        f[SPEEDS + i] = speeds[i];
    speed_new = 0u;
#endif
    (void)A.remove(path); /* absent is fine */
    int32_t fd = A.create(path);
    if (fd < FD_MIN)
        return;
    uint32_t phys[2] = {0u, 0u}, va = (uint32_t)(uintptr_t)file;
    if (A.map(phys, va, CROP_STORE_BYTES, 0u, 1u) == 0) {
        (void)A.write64(fd, 0u, phys[0], phys[1], CROP_STORE_BYTES);
        (void)A.unmap(va, CROP_STORE_BYTES, 0u, 1u);
    }
    (void)A.close(fd);
    (void)A.flush(drive);
}

CODE void focus_store_step(void)
{
    uint32_t now = focus_bracket_state.ticks + 1u, rate = __atomic_load_n(&focus_bracket_state.rate, __ATOMIC_ACQUIRE);
    uint32_t zebra = __atomic_load_n(&focus_bracket_state.zebra, __ATOMIC_ACQUIRE);
    uint32_t options = __atomic_load_n(&focus_bracket_state.options, __ATOMIC_ACQUIRE), front = __atomic_load_n(&focus_bracket_state.front, __ATOMIC_ACQUIRE);
    uint32_t more = __atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE), all = rate | front << 4 | zebra << 8 | options << 16;
    uint32_t extras = __atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE), custom = __atomic_load_n(&focus_bracket_state.custom, __ATOMIC_ACQUIRE);
    uint32_t buttons = __atomic_load_n(&focus_bracket_state.buttons, __ATOMIC_ACQUIRE), noted = __atomic_load_n(&focus_bracket_state.noted, __ATOMIC_ACQUIRE);
    __atomic_store_n(&focus_bracket_state.ticks, now, __ATOMIC_RELEASE); /* nobody else writes it */
    if (!loaded) {
        if (now < BOOT_TICKS || now & (RETRY_TICKS - 1u) || !A.idle() || ((uint32_t (*)(const char *))CARD_READY)(drive) != 1u)
            return;
        loaded = 1u;
        seen = saved = load();
        if (!rate) /* a choice made before this stays, and is saved below */
            __atomic_store_n(&focus_bracket_state.rate, saved & 15u, __ATOMIC_RELEASE);
        if (!front)
            __atomic_store_n(&focus_bracket_state.front, saved >> 4 & 15u, __ATOMIC_RELEASE);
        if (!zebra)
            __atomic_store_n(&focus_bracket_state.zebra, saved >> 8 & 15u, __ATOMIC_RELEASE);
        saved_more = saved_more & FB_MODELS_OFF ? saved_more & ~FB_MODELS : saved_more | FB_MODELS; /* on until it is switched off */
        seen_more = saved_more;
        if (!more)
            __atomic_store_n(&focus_bracket_state.more, saved_more, __ATOMIC_RELEASE);
        else if (!(more & (FB_MODELS | FB_MODELS_OFF)))
            (void)__atomic_or_fetch(&focus_bracket_state.more, saved_more & (FB_MODELS | FB_MODELS_OFF), __ATOMIC_ACQ_REL);
        seen_custom = saved_custom;
        if (!custom)
            __atomic_store_n(&focus_bracket_state.custom, saved_custom, __ATOMIC_RELEASE);
        if (!options)
            __atomic_store_n(&focus_bracket_state.options, saved >> 16, __ATOMIC_RELEASE);
        seen_extras = saved_extras;
        if (!extras)
            __atomic_store_n(&focus_bracket_state.extras, saved_extras, __ATOMIC_RELEASE);
        seen_buttons = saved_buttons;
        if (!buttons)
            __atomic_store_n(&focus_bracket_state.buttons, saved_buttons, __ATOMIC_RELEASE);
        return;
    }
    if (all != seen || extras != seen_extras || buttons != seen_buttons || more != seen_more || custom != seen_custom || noted != seen_noted) {
        seen_noted = noted;
        seen = all;
        seen_extras = extras;
        seen_buttons = buttons;
        seen_more = more;
        seen_custom = custom;
        changed_tick = now;
    }
#if FB_LOG
    uint32_t before = speed_new;
    speed_new = 0u;
    speed_step(now);
    rate_step();
    if (speed_new)
        changed_tick = now;
    speed_new |= before;
#else
    const uint32_t speed_new = 0u;
#endif
    uint32_t same = all == saved && extras == saved_extras && buttons == saved_buttons && more == saved_more && custom == saved_custom;
    if ((same && noted == saved_noted && !speed_new) || now - changed_tick < (same ? NOTES_TICKS : QUIET_TICKS) || !A.idle())
        return;
    saved = all; /* also after a failure: the next change tries again */
    saved_extras = extras;
    saved_buttons = buttons;
    saved_more = more;
    saved_custom = custom;
    saved_noted = noted;
    save(all, extras, buttons);
}

#ifdef OBSERVER_FIRMWARE
CODE static uint32_t word(uint32_t address)
{
    return *(const volatile uint32_t *)(uintptr_t)address;
}
CODE static uint32_t native_idle(void)
{
#if defined(R5_SCREENSHOT) && R5_SCREENSHOT
    uint32_t job = __atomic_load_n(&one_press_state.state, __ATOMIC_ACQUIRE);
    if (job == OP_STARTED || job == OP_ENDING || __atomic_load_n(&inject_guard.capture, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&inject_guard.busy, __ATOMIC_ACQUIRE))
        return 0u;
#endif
    return root_mod_active() && !(word(CROP_RATIO_JOB_MAIN) | word(CROP_RATIO_JOB_SUB) | word(CROP_RATIO_REC_STATE) |
                                  word(CROP_RATIO_DEVELOP));
}
CODE static void *native_uncached(void *buffer, uint32_t bytes)
{
    ((void (*)(void *, uint32_t))INJECT_DCACHE_INVALIDATE)(buffer, bytes);
    return (void *)((uintptr_t)buffer | INJECT_UNCACHED_ALIAS);
}
const struct crop_store_api focus_store_api DATA = {
    native_idle, (int32_t (*)(const char *, uint32_t))INJECT_FIO_OPEN, native_uncached,
    (int32_t (*)(int32_t, void *, uint32_t))INJECT_FIO_READ, (int32_t (*)(int32_t))INJECT_FIO_CLOSE,
    (int32_t (*)(const char *))INJECT_FIO_REMOVE, (int32_t (*)(const char *))INJECT_FIO_CREATE,
    (int32_t (*)(uint32_t *, uint32_t, uint32_t, uint32_t, uint32_t))INJECT_MAP_CPU_BUFFER,
    (int32_t (*)(int32_t, uint32_t, uint32_t, uint32_t, uint32_t))INJECT_FIO_WRITE64,
    (int32_t (*)(uint32_t, uint32_t, uint32_t, uint32_t))INJECT_UNMAP_CPU_BUFFER,
    (int32_t (*)(const char *))INJECT_FIO_FLUSH,
};
#endif
