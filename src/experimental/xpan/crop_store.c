/* Opt-in --crop-ratio camera: the presets after power-off (crop_store.h). */
#include "crop_store.h"
#include "crop_ratio.h"
#ifdef OBSERVER_FIRMWARE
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
#define A crop_store_api
#define FD_MIN 3 /* Canon's own files use 0..2 */

static const char path[] DATA = CROP_STORE_PATH, drive[] DATA = CROP_STORE_DRIVE;
static uint32_t file[CROP_STORE_BYTES / 4u] __attribute__((aligned(64)));
#ifdef CROP_RATIO_HOST
const uint32_t *const crop_store_host_file = file;
#endif
static uint32_t ticks, loaded, started, valid, changed_tick;
static struct crop_settings seen, saved, now_set; /* the newest, the stored and the just read presets */

CODE static uint32_t same(const struct crop_settings *a, const struct crop_settings *b)
{
    for (uint32_t i = 0u; i < CROP_SETTINGS_WORDS; ++i)
        if (((const volatile uint32_t *)a)[i] != ((const volatile uint32_t *)b)[i])
            return 0u;
    return 1u;
}
CODE static void copy(struct crop_settings *to, const struct crop_settings *from)
{
    for (uint32_t i = 0u; i < CROP_SETTINGS_WORDS; ++i) /* volatile: no memcpy is linked */
        ((volatile uint32_t *)to)[i] = ((const volatile uint32_t *)from)[i];
}

CODE static uint32_t sum(const volatile uint32_t *f)
{
    uint32_t s = UINT32_C(0x52353231);
    for (uint32_t i = 0u; i < CROP_STORE_BYTES / 4u - 1u; ++i)
        s = (s << 5 | s >> 27) ^ f[i];
    return s;
}

CODE static void load(void)
{
    int32_t fd = A.open(path, 0u);
    if (fd < FD_MIN)
        return;
    const volatile uint32_t *f = A.uncached(file, CROP_STORE_BYTES);
    int32_t got = A.read_file(fd, (void *)(uintptr_t)f, CROP_STORE_BYTES);
    (void)A.close(fd);
    if (got != (int32_t)CROP_STORE_BYTES || f[0] != CROP_STORE_MAGIC || f[1] != CROP_STORE_VERSION ||
        f[CROP_STORE_BYTES / 4u - 1u] != sum(f))
        return;
    copy(&saved, (const struct crop_settings *)(uintptr_t)&f[CROP_STORE_AT]);
    valid = crop_ratio_settings_ok(&saved);
}

CODE static void save(const struct crop_settings *s)
{
    volatile uint32_t *f = file; /* volatile: no memset is linked */
    for (uint32_t i = 0u; i < CROP_STORE_BYTES / 4u; ++i)
        f[i] = 0u;
    f[0] = CROP_STORE_MAGIC;
    f[1] = CROP_STORE_VERSION;
    copy((struct crop_settings *)&file[CROP_STORE_AT], s);
    f[CROP_STORE_BYTES / 4u - 1u] = sum(f);
    (void)A.remove(path); /* absent is fine */
    int32_t fd = A.create(path);
    if (fd < FD_MIN)
        return;
    uint32_t phys[2] = {0u, 0u}, va = (uint32_t)(uintptr_t)file;
    if (A.map(phys, va, CROP_STORE_BYTES, 0u, 1u) == 0) {
        (void)A.write64(fd, 0u, phys[0], phys[1], CROP_STORE_BYTES); /* a short file is not ours at the next start */
        (void)A.unmap(va, CROP_STORE_BYTES, 0u, 1u);
    }
    (void)A.close(fd);
    (void)A.flush(drive);
}

CODE void crop_store_step(void)
{
    uint32_t now = ++ticks;
    if (!loaded) {
        if (now < CROP_STORE_BOOT_TICKS || !A.idle())
            return;
        loaded = 1u;
        load();
        if (!valid)
            copy(&saved, &crop_ratio_defaults); /* no file means this */
    }
    if (!started && !(started = crop_ratio_start(&saved))) /* a busy camera must not lose them */
        return;
    if (!crop_ratio_settings(&now_set))
        return;
    if (!same(&now_set, &seen)) {
        copy(&seen, &now_set);
        changed_tick = now;
    }
    if (same(&seen, &saved) || now - changed_tick < CROP_STORE_QUIET_TICKS || !A.idle())
        return;
    copy(&saved, &seen); /* also after a failure: the next change tries again */
    save(&seen);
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
const struct crop_store_api crop_store_api DATA = {
    native_idle, (int32_t (*)(const char *, uint32_t))INJECT_FIO_OPEN, native_uncached,
    (int32_t (*)(int32_t, void *, uint32_t))INJECT_FIO_READ, (int32_t (*)(int32_t))INJECT_FIO_CLOSE,
    (int32_t (*)(const char *))INJECT_FIO_REMOVE, (int32_t (*)(const char *))INJECT_FIO_CREATE,
    (int32_t (*)(uint32_t *, uint32_t, uint32_t, uint32_t, uint32_t))INJECT_MAP_CPU_BUFFER,
    (int32_t (*)(int32_t, uint32_t, uint32_t, uint32_t, uint32_t))INJECT_FIO_WRITE64,
    (int32_t (*)(uint32_t, uint32_t, uint32_t, uint32_t))INJECT_UNMAP_CPU_BUFFER,
    (int32_t (*)(const char *))INJECT_FIO_FLUSH,
};
#endif
