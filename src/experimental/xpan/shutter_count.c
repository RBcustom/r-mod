/* Issue #42, opt-in --shutter-count (shutter_count.h). Read-only; no division (no libgcc is linked). */
#include "shutter_count.h"
#ifdef OBSERVER_FIRMWARE
#include "root_native.h"
#endif
#if defined(R5_SCREENSHOT) && R5_SCREENSHOT
#include "hw_jpeg_inject.h"
#include "one_press.h"
#endif
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
_Static_assert(sizeof(uintptr_t) == 4u, "native target pointers are 32-bit");
#define POINTER_OK(p) ((uint32_t)(uintptr_t)(p) >= SC_RAM_MIN && (uint32_t)(uintptr_t)(p) <= SC_RAM_END - 4u)
#else
#define CODE
#define DATA
#define POINTER_OK(p) ((p) != 0)
#endif
#if !defined(R5_SHUTTER_COUNT) || (R5_SHUTTER_COUNT != 1 && R5_SHUTTER_COUNT != 2)
#error "R5_SHUTTER_COUNT selects 1 (total) or 2 (total and mechanical)"
#endif
#define LINES ((uint32_t)R5_SHUTTER_COUNT)

struct shutter_count_state shutter_count_state;
#define S shutter_count_state

static const uint32_t pow10[10] DATA = {1000000000u, 100000000u, 10000000u, 1000000u, 100000u, 10000u, 1000u, 100u, 10u, 1u};
struct line {
    uint32_t id, property, english, max_chars;
    char label[24];
};
static const struct line lines[R5_SHUTTER_COUNT] DATA = {
    {SC_ID_TOTAL, SC_PROP_RELEASE, SC_ENGLISH_TOTAL, SC_MAX_TOTAL, SC_LABEL_TOTAL},
#if R5_SHUTTER_COUNT == 2
    {SC_ID_MECH, SC_PROP_MECHA, SC_ENGLISH_MECH, SC_MAX_MECH, SC_LABEL_MECH},
#endif
};
_Static_assert(sizeof(struct shutter_count_state) == 220u, "tools/shutter_count.py STATE_BYTES");
_Static_assert(SC_MAX_TOTAL < SC_TEXT_BYTES && SC_MAX_MECH < SC_TEXT_BYTES, "the last byte is never written");
_Static_assert(sizeof(SC_LABEL_TOTAL) - 1u + 10u <= SC_MAX_TOTAL, "any value fits without separators");
_Static_assert(sizeof(SC_LABEL_MECH) - 1u + 10u <= SC_MAX_MECH, "any value fits without separators");

#ifdef OBSERVER_FIRMWARE
CODE static uint32_t native_read(uint32_t address)
{
    return *(const volatile uint32_t *)(uintptr_t)address;
}
const struct shutter_count_api shutter_count_api DATA = {
    native_read, (int32_t (*)(uint32_t, const uint8_t **, uint32_t *))SC_PROP_GET, root_mod_active,
};
#endif

/* label + value with thousands separators; plain digits when that is longer than max_chars; an empty string when
 * even that is. Writes at most max_chars + 1 bytes. */
CODE uint32_t shutter_count_format(char *out, const char *label, uint32_t value, uint32_t max_chars)
{
    char digit[10];
    uint32_t n = 0u, labels = 0u, at = 0u;
    for (uint32_t i = 0u; i < 10u; ++i) {
        uint32_t d = 0u;
        while (value >= pow10[i]) {
            value -= pow10[i];
            ++d;
        }
        if (d || n || i == 9u)
            digit[n++] = (char)('0' + d);
    }
    while (label[labels])
        ++labels;
    uint32_t commas = n > 9u ? 3u : n > 6u ? 2u : n > 3u ? 1u : 0u;
    uint32_t grouped = labels + n + commas <= max_chars;
    if (!grouped && labels + n > max_chars) {
        out[0] = '\0';
        return 0u;
    }
    for (uint32_t i = 0u; i < labels; ++i)
        out[at++] = label[i];
    for (uint32_t i = 0u; i < n; ++i) {
        uint32_t left = n - i; /* digits still to write, this one included */
        if (grouped && i && (left == 3u || left == 6u || left == 9u))
            out[at++] = ',';
        out[at++] = digit[i];
    }
    out[at] = '\0';
    return at;
}

/* The mod is active and PropertyMgr present: the getter may be called. */
CODE static uint32_t ready(void)
{
    return shutter_count_api.active() && shutter_count_api.read(SC_PROPMGR_SLOT) != 0u;
}

/* For the worker's own reads: Canon is not recording, no capture job, no develop, no screenshot in progress. */
CODE static uint32_t idle(void)
{
    if (!ready())
        return 0u;
    if (shutter_count_api.read(SC_REC_STATE) | shutter_count_api.read(SC_JOB_MAIN) |
        shutter_count_api.read(SC_JOB_SUB) | shutter_count_api.read(SC_DEVELOP_STATE))
        return 0u;
#if defined(R5_SCREENSHOT) && R5_SCREENSHOT
    uint32_t job = __atomic_load_n(&one_press_state.state, __ATOMIC_ACQUIRE);
    if (job == OP_STARTED || job == OP_ENDING)
        return 0u;
    if (__atomic_load_n(&inject_guard.capture, __ATOMIC_ACQUIRE) | __atomic_load_n(&inject_guard.busy, __ATOMIC_ACQUIRE))
        return 0u;
#endif
    return 1u;
}

/* The mechanical counter first: a photo between the two reads then can't look like a change without a photo. */
CODE static void poll(void)
{
    uint32_t got = 0u, raw[SC_LINES] = {0u, 0u};
    for (uint32_t i = LINES; i-- > 0u;) {
        const uint8_t *p = 0;
        uint32_t length = 0u;
        /* On a nonzero result the getter leaves uninitialised words in p and length. */
        if (shutter_count_api.get(lines[i].property, &p, &length) != 0 || length < 4u || !POINTER_OK(p))
            continue; /* the last good value stays */
        const volatile uint8_t *b = p;
        uint32_t v = b[0];
        v |= (uint32_t)b[1] << 8;
        v |= (uint32_t)b[2] << 16;
        v |= (uint32_t)b[3] << 24;
        raw[i] = v;
        got |= 1u << i;
    }
#if R5_SHUTTER_COUNT == 2
    /* Canon's mechanical counter leaves out the last photo until the next start (shutter_count.h). The base follows
     * it until the first photo after the start; once it has moved past the base, one photo is missing. */
    if (got == 3u && (!S.based || raw[SC_TOTAL] == S.base_total)) {
        S.based = 1u;
        S.base_total = raw[SC_TOTAL];
        S.base_mech = raw[SC_MECH];
    }
    if (S.based && raw[SC_MECH] != S.base_mech)
        ++raw[SC_MECH];
#endif
    for (uint32_t i = 0u; i < LINES; ++i)
        if (got & (1u << i))
            S.value[i] = raw[i];
    S.seen |= got;
}

CODE static void publish(uint32_t now, uint32_t asked)
{
    uint32_t active = __atomic_load_n(&S.active, __ATOMIC_RELAXED), changed = S.seen != S.shown_seen;
    for (uint32_t i = 0u; i < LINES; ++i)
        changed |= S.value[i] != S.shown[i];
    if (!changed || (!asked && active && now - S.publish_tick < SC_PUBLISH_TICKS))
        return;
    uint32_t next = active == 1u ? 1u : 0u;
    for (uint32_t i = 0u; i < LINES; ++i) {
        char *t = S.text[next][i];
        if (S.seen & (1u << i))
            (void)shutter_count_format(t, lines[i].label, S.value[i], lines[i].max_chars);
        else
            t[0] = '\0';
        S.shown[i] = S.value[i];
    }
    S.shown_seen = S.seen;
    S.publish_tick = now;
    __atomic_store_n(&S.active, next + 1u, __ATOMIC_SEQ_CST);
}

/* Two tasks come here. The one that finds the other inside leaves with what is already published. */
CODE static void refresh(uint32_t now, uint32_t read, uint32_t asked)
{
    if (__atomic_exchange_n(&S.busy, 1u, __ATOMIC_ACQUIRE))
        return;
    if (read) {
        S.polled = 1u;
        S.poll_tick = now;
        poll();
    }
    publish(now, asked);
    __atomic_store_n(&S.busy, 0u, __ATOMIC_RELEASE);
}

CODE void shutter_count_step(void)
{
    uint32_t now = S.ticks;
    __atomic_store_n(&S.ticks, now + 1u, __ATOMIC_RELAXED);
    refresh(now, now >= SC_BOOT_TICKS && (!S.polled || now - S.poll_tick >= SC_POLL_TICKS) && idle(), 0u);
}

/* In Canon's GUI task, each time it builds a menu page with one of the two items. Canon copies the text at once and
 * keeps that copy until the page is built again, so the counters are read here, not only by the worker. */
CODE uintptr_t shutter_count_text(uint32_t id, uintptr_t canon)
{
    for (uint32_t i = 0u; i < LINES; ++i) {
        if (id != lines[i].id)
            continue;
        if (canon != lines[i].english)
            return canon;
        uint32_t now = __atomic_load_n(&S.ticks, __ATOMIC_RELAXED);
        if ((S.seen != (1u << LINES) - 1u || now - S.poll_tick >= SC_ASK_TICKS) && ready())
            refresh(now, 1u, 1u);
        uint32_t active = __atomic_load_n(&S.active, __ATOMIC_SEQ_CST);
        if ((active != 1u && active != 2u) || !S.text[active - 1u][i][0])
            return canon;
        return (uintptr_t)S.text[active - 1u][i];
    }
    return canon;
}
