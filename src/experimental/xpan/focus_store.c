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
static uint32_t file[CROP_STORE_BYTES / 4u] __attribute__((aligned(64))); /* magic, rate, ~rate, zebra, ~zebra, options, ~options, extras, ~extras, buttons, ~buttons, front, ~front, noted, notes, zeros */
static uint32_t loaded, seen, saved, changed_tick; /* all choices: rate | front << 4 | zebra << 8 | options << 16 */
_Static_assert(FB_RATES < 16u && FB_FRONTS <= 16u, "half a byte each");
static uint32_t seen_extras, saved_extras, seen_buttons, saved_buttons, seen_noted, saved_noted;
_Static_assert(14u + FB_NOTES <= CROP_STORE_BYTES / 4u, "the notes fit");

CODE static uint32_t buttons_valid(uint32_t buttons)
{
    for (uint32_t press = 0u; press < FB_PRESSES; ++press)
        if (fb_job(buttons, press) >= FB_JOBS)
            return 0u;
    return 1u;
}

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
    if (f[8] == ~f[7] && f[7] < FB_EXTRAS_END && FB_FRAMES_FIELD(f[7]) < FB_FRAMES_KINDS && FB_BODY_FIELD(f[7]) < FB_BODY_KINDS && FB_DELAY_FIELD(f[7]) < FB_DELAYS && FB_ZONE_FIELD(f[7], FB_ZONE_WIDTH_SHIFT) < FB_ZONE_WIDTHS &&
        FB_ZONE_FIELD(f[7], FB_ZONE_HEIGHT_SHIFT) < FB_ZONE_HEIGHTS) /* builds before 37 stored none */
        saved_extras = f[7];
    if (f[12] == ~f[11] && f[11] < FB_FRONTS) /* builds before 57 stored none */
        rate |= f[11] << 4;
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
    f[3] = all >> 8 & 0xffu;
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
    for (uint32_t i = 0u; i < FB_NOTES; ++i)
        f[14u + i] = __atomic_load_n(&focus_bracket_state.notes[i], __ATOMIC_RELAXED);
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
    uint32_t options = __atomic_load_n(&focus_bracket_state.options, __ATOMIC_ACQUIRE), front = __atomic_load_n(&focus_bracket_state.front, __ATOMIC_ACQUIRE), all = rate | front << 4 | zebra << 8 | options << 16;
    uint32_t extras = __atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE);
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
            __atomic_store_n(&focus_bracket_state.zebra, saved >> 8 & 0xffu, __ATOMIC_RELEASE);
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
    if (all != seen || extras != seen_extras || buttons != seen_buttons || noted != seen_noted) {
        seen_noted = noted;
        seen = all;
        seen_extras = extras;
        seen_buttons = buttons;
        changed_tick = now;
    }
    uint32_t same = all == saved && extras == saved_extras && buttons == saved_buttons;
    if ((same && noted == saved_noted) || now - changed_tick < (same ? NOTES_TICKS : QUIET_TICKS) || !A.idle())
        return;
    saved = all; /* also after a failure: the next change tries again */
    saved_extras = extras;
    saved_buttons = buttons;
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
