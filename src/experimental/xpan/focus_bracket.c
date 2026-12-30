/* Opt-in --focus-bracket (focus_bracket.h). */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
_Static_assert(sizeof(uintptr_t) == 4u, "native target pointers are 32-bit");
_Static_assert(__builtin_offsetof(struct focus_bracket_state, options) == 72u && FB_NO_LONG == 4u && FB_FLASH_SHIFT == 11u, "focus_bracket_hooks.S");
#else
#define CODE
#define DATA
#endif
#include "focus-bracket-lists.h" /* generated: fb_words, fb_rows */
_Static_assert(sizeof fb_rows == FB_PHASES * sizeof(struct fb_row), "one row per phase");

struct focus_bracket_state focus_bracket_state;
#define S focus_bracket_state
#define GET(field) __atomic_load_n(&S.field, __ATOMIC_ACQUIRE)
#define PUT(field, value) __atomic_store_n(&S.field, (value), __ATOMIC_RELEASE)

#ifdef OBSERVER_FIRMWARE
const struct focus_bracket_api focus_bracket_api DATA = {
    (uint32_t (*)(void))0xe077138bu,
    (uint32_t (*)(const uint8_t *, uint32_t))0xe077139bu,
    (uint32_t (*)(void))0xe07726b5u,
    (void (*)(uint32_t))0xe0ca211bu,
    (void (*)(uint32_t))0xe0ca2127u,
    (uint32_t (*)(void))0xe07d6929u,
    (void (*)(uint32_t, uint32_t))0xe0b9672du,
    (uint32_t (*)(uint32_t))0xe07c8329u,
    (uint32_t (*)(void))0xe07545f5u,
    (void (*)(const uint32_t *))0xe0819a09u,
};
CODE static const uint8_t *context(void)
{
    return *(const uint8_t *const volatile *)(uintptr_t)FB_CTX_SLOT;
}
CODE static uint32_t ignore_mask(void)
{
    return *(const volatile uint32_t *)(uintptr_t)(*(const volatile uint32_t *)(uintptr_t)FB_WAIT_SLOT + 0x80u);
}
CODE static uint32_t pressed(void)
{
    const uint8_t *control = *(const uint8_t *const volatile *)(uintptr_t)FB_SWITCH_SLOT;
    return control && ((const volatile uint8_t *)control)[FB_SWITCH_SHUTTER] == 1u;
}
#else
extern uint32_t pressed(void);
extern uint32_t ignore_mask(void);
extern const uint8_t *context(void);
#endif

/* The external flash will fire. */
CODE static uint32_t flash_in_use(const uint8_t *ctx)
{
    return ctx[FB_CTX_EXTERNAL] != 0u && focus_bracket_api.firing_mode() != 1u;
}

CODE static uint32_t charged(const uint8_t *ctx)
{
    return (ctx[FB_CTX_CHARGE] & 4u) != 0u;
}

CODE static uint32_t bulb(const uint8_t *ctx)
{
    return *(const int16_t *)(const void *)(ctx + FB_CTX_TV) == FB_TV_BULB;
}

CODE uint32_t focus_bracket_lock(const uint8_t *ctx, uint32_t mode)
{
    return focus_bracket_api.bracketing() && (bulb(ctx) || focus_bracket_api.special(ctx, mode) != FB_SPECIAL);
}

/* Canon can set a non-electronic mode for bulb by itself: leave that alone. */
CODE static uint32_t ours(const uint8_t *ctx, uint32_t id, uint32_t mode)
{
    return id == FB_SEQUENCE && mode != FB_ELECTRONIC && !bulb(ctx);
}

/* The rates, and the text for Low-speed: no longer than Canon's "Low speed continuous". */
static const uint8_t limits[FB_RATES] DATA = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 15};
#define NAME(n) "Low speed max " #n " fps"
static const char names[FB_RATES + 1u][24] DATA = {"Low speed stock fps", NAME(1), NAME(2), NAME(3), NAME(4), NAME(5), NAME(6),
                                                NAME(7), NAME(8), NAME(9), NAME(10), NAME(11), NAME(12), NAME(15)};

/* Time per photo, and the rate for it in thousandths of a photo per second. Canon counts in us with 64 bits (E0C9C2B4). */
static const struct { char name[8]; uint32_t rate; } times[FB_TIMES] DATA = {
    {"Canon", 0u}, {"1 s", 1000u}, {"2 s", 500u}, {"3 s", 333u}, {"5 s", 200u}, {"8 s", 125u}, {"10 s", 100u}, {"15 s", 66u}};

CODE const char *focus_time_name(void)
{
    return times[FB_TIME_FIELD(GET(extras))].name;
}

/* Bursts with the electronic shutter. Canon: 20 frames/s, 29 ms from the look at the button to the next photo; start and readout of a photo take about 19 ms.
 * Is the camera not ready in time, Canon takes the photo later (E0CA3D74). The rate is higher than the name, as the photos with live view take longer.
 * The smooth ones: Canon's other sequence, where normal live view runs from soon after a photo until the look at the button before the next.
 * live: every how many photos live view runs before one; 0: only before the first. */
static const struct { char name[16]; uint32_t rate, settle, live; } bursts[FB_BURSTS] DATA = {
    {"Canon (20 fps)", 0u, 0u, 1u}, {"25 fps", 30000u, 8000u, 2u}, {"30 fps", 36000u, 8000u, 4u}, {"Max, no view", 36000u, 8000u, 0u}, {"5 fps, smooth", 5000u, 50000u, 1u}, {"8 fps, smooth", 8000u, 50000u, 1u}};

/* Before the full press ("Pre-capture speed"), in the same sequence as the burst that follows, so that the next photo after the press is at full speed.
 * Never faster than that burst. Up to 20 frames/s with Canon's own time for live view, before every photo. */
static const struct { char name[16]; uint32_t rate, settle, live; } paces[FB_PACES] DATA = {
    {"As ES burst", 0u, 0u, 0u}, {"5 fps", 5000u, 29000u, 1u}, {"10 fps", 10000u, 29000u, 1u}, {"15 fps", 15000u, 29000u, 1u}, {"20 fps", 20000u, 29000u, 1u}, {"25 fps", 30000u, 8000u, 2u}};

CODE const char *focus_pace_name(void)
{
    return paces[FB_PACE_FIELD(GET(more))].name;
}

CODE const char *focus_burst_name(void)
{
    return bursts[FB_BURST_FIELD(GET(more))].name;
}

/* When each of Canon's 48 steps between two photos of a burst was done: for one photo of each burst, the last two bursts. In place of the notes, each
 * 32 words: kind and number; then 16 bits for each step, from the start of the photo before, in 16 us (0: not seen). The task that ran the step.
 * A step may end inside the end of another, and Canon counts it only after that: so its marks are looked at, not its count.
 * shortcut: for tests in the camera, like focus_note, whose notes would be lost; to be taken out when the speed of bursts is proven. */
struct { uint32_t steps[FB_BURST_COUNT][FB_STEP_WORDS], after[FB_BURST_AFTERS][FB_STEP_WORDS], exit[FB_BURST_EXITS + 2u][FB_STEP_WORDS]; } focus_dark; /* steps first: focus_burst_entry compares with it */
#if FB_LOG
#define FLOW(job, at) (*(volatile uint32_t *)((job) + (at)))
CODE static uint32_t untouched(uintptr_t job)
{
    for (uint32_t i = 0u; i < FB_BURST_COUNT; ++i)
        if (FLOW(job, FB_FLOW_STATE + 24u * i) == FB_FLOW_ENDED)
            return 0u;
    return 1u;
}

CODE void focus_burst_step(uintptr_t job, uint32_t step, uint32_t now)
{
    static uint32_t last, from, photos, bursts;
    static uintptr_t taken;
    uint32_t steps = FLOW(job, FB_FLOW_STEPS);
    if ((steps != FB_BURST_STEPS && steps != (uintptr_t)focus_dark.steps) || step >= FB_BURST_COUNT)
        return;
    uint32_t *to = &focus_bracket_state.notes[32u * (bursts & 1u)];
    if (photos == FB_BURST_PHOTO && !taken && untouched(job)) { /* the first step of this photo's flow */
        taken = job;
        from = last; /* photos overlap: the next one starts before this one is done */
        __atomic_store_n(to, FB_NOTE_BURST << 28 | (bursts & 0xffffu), __ATOMIC_RELAXED);
        for (uint32_t i = 1u; i <= FB_BURST_COUNT / 2u + 1u; ++i)
            __atomic_store_n(&to[i], 0u, __ATOMIC_RELAXED);
    }
    uint16_t *when = (uint16_t *)(void *)(to + 1) + step;
    if (taken == job && !__atomic_load_n(when, __ATOMIC_RELAXED)) { /* Canon uses the flow again for a later photo */
        uint32_t since = (now - from) >> 4;
        __atomic_store_n(when, (uint16_t)(since - 1u < 0xffffu ? since : since ? 0xffffu : 1u), __ATOMIC_RELAXED);
    }
    if (step == FB_BURST_START) {
        photos = now - last > 250000u ? 1u : photos + 1u;
        last = now;
        if (photos == 1u)
            taken = 0u; /* the burst before ended too soon */
        if (photos == FB_BURST_KEEP && taken) {
            taken = 0u;
            ++bursts;
            (void)__atomic_fetch_add(&focus_bracket_state.noted, FB_NOTES, __ATOMIC_ACQ_REL); /* to the card */
        }
    }
}
#endif

CODE static uint32_t continuous(uint32_t drive)
{
    return drive == 4u || drive == FB_LOW_SPEED || drive == 8u || drive == FB_HIGH_SPEED_PLUS;
}

CODE uint32_t focus_bracket_drive(uint32_t drive)
{
    uint32_t rate = GET(rate);
    return drive == FB_LOW_SPEED && rate && limits[rate - 1u] > 3u && focus_bracket_api.low_speed_only() != 1u
               ? FB_HIGH_SPEED_PLUS : drive;
}

/* A burst of the setting's: with the sequence that belongs to it. */
CODE static uint32_t burst_mine(const uint8_t *ctx, uint32_t id, uint32_t mode)
{
    uint32_t drive = *(const uint32_t *)(const void *)(ctx + FB_CTX_DRIVE);
    return id == (FB_BURST_FIELD(GET(more)) >= FB_BURST_SMOOTH ? FB_SMOOTH_SEQUENCE : FB_BURST_SEQUENCE) && mode == FB_ELECTRONIC && continuous(drive) &&
           drive != FB_LOW_SPEED && !(focus_flash_on() && flash_in_use(ctx));
}

CODE static uint32_t burst_kind(const uint8_t *ctx, uint32_t id, uint32_t mode)
{
    return burst_mine(ctx, id, mode) ? FB_BURST_FIELD(GET(more)) : 0u;
}

/* 0: the burst's own speed. */
CODE static uint32_t burst_pace(uint32_t kind)
{
    uint32_t pace = FB_PACE_FIELD(GET(more));
    return pace && focus_ahead_before() && paces[pace].rate < (kind ? bursts[kind].rate : 20000u) ? pace : 0u;
}

CODE static void copy_steps(uint32_t (*to)[FB_STEP_WORDS], uint32_t from, uint32_t count, uint64_t skipped)
{
    for (uint32_t i = 0u; i < count * FB_STEP_WORDS; ++i)
        ((volatile uint32_t *)to)[i] = ((const volatile uint32_t *)(uintptr_t)from)[i];
    for (uint32_t i = 0u; i < count; ++i)
        if (skipped >> i & 1u)
            to[i][0] = FB_STEP_DONE;
}

/* The lists without live view, made as a burst begins: no photo uses them then. */
CODE static void darken(void)
{
    copy_steps(focus_dark.steps, FB_BURST_STEPS, FB_BURST_COUNT, FB_BURST_SKIPPED);
    copy_steps(focus_dark.after, FB_BURST_AFTER, FB_BURST_AFTERS, 3u << FB_BURST_READY);
    copy_steps(focus_dark.exit, FB_BURST_EXIT, FB_BURST_EXITS, 0u);
    copy_steps(&focus_dark.exit[FB_BURST_EXITS], FB_BURST_AFTER + 4u * FB_STEP_WORDS * FB_BURST_READY, 2u, 0u);
    uint32_t *ready = focus_dark.exit[FB_BURST_EXITS], *set = focus_dark.exit[FB_BURST_EXITS + 1u];
    ready[2] = ready[3] = set[3] = ready[5] = set[5] = 0u;
    ready[4] = 1u << (FB_BURST_EXITS + 1u);
    set[2] = 1u << FB_BURST_EXITS;
    set[4] = 1u; /* LvReset */
    focus_dark.exit[0][2] |= 1u << (FB_BURST_EXITS + 1u);
}

/* PhotoOperator task: a photo's own list, then the one after it, which prepares live view or not, as the next photo needs it. */
CODE static const struct fb_row *burst_row(uint32_t id, uint32_t phase)
{
    static uint32_t kind, photos, skip;
    static struct fb_row row;
    if (phase == FB_ENTER) {
        const uint8_t *ctx = context();
        kind = burst_kind(ctx, id, *(const uint32_t *)(const void *)(ctx + FB_CTX_MODE));
        photos = skip = 0u;
        if (kind && kind < FB_BURST_SMOOTH)
            darken();
    }
    if (id != FB_BURST_SEQUENCE || !kind)
        return 0;
    if (phase == FB_AFTER || phase == FB_AFTER2) {
        uint32_t pace = burst_pace(kind), live = pace ? paces[pace].live : bursts[kind].live;
        skip = !live || ++photos < live;
        if (!skip)
            photos = 0u;
    }
    if (!skip || phase == FB_ENTER || phase > FB_EXIT)
        return 0;
    const struct fb_row *canon = &((const struct fb_row *)(uintptr_t)FB_BURST_ROWS)[phase];
    row.name = canon->name;
    row.count = phase == FB_EXIT ? FB_BURST_EXITS + 2u : canon->count;
    row.first = (uint32_t)(uintptr_t)(phase == FB_CONTI ? focus_dark.steps[0] : phase == FB_EXIT ? focus_dark.exit[0] : focus_dark.after[0]);
    if (phase == FB_EXIT)
        photos = skip = 0u; /* live view runs again */
    return &row;
}

CODE const uint32_t *focus_bracket_params(uint32_t id, uint32_t mode, uint32_t third)
{
    const uint8_t *ctx = context();
    uint32_t mine = ours(ctx, id, mode), rate = GET(rate);
    uint32_t drive = *(const uint32_t *)(const void *)(ctx + FB_CTX_DRIVE);
    uint32_t burst = burst_kind(ctx, id, mode);
    if (drive != FB_LOW_SPEED)
        rate = 0u;
    drive = focus_bracket_drive(drive);
    uint32_t silent_flash = mode == FB_ELECTRONIC && focus_flash_on() && flash_in_use(ctx);
    uint32_t slow = id == FB_SEQUENCE && !bulb(ctx) ? times[FB_TIME_FIELD(GET(extras))].rate : 0u;
    uint32_t pace = burst_mine(ctx, id, mode) ? burst_pace(burst) : 0u;
    if (!mine && !rate && !silent_flash && !slow && !burst && !pace)
        return 0;
    const uint32_t *block = focus_bracket_timing(mine ? FB_TIMING : id, mode, third);
    if (!block)
        return 0;
    uint32_t fps = block[0]; /* thousandths; 0 and ~0: this sequence has none */
    if (mine && continuous(drive) && drive != FB_LOW_SPEED)
        fps = focus_bracket_timing(drive == FB_HIGH_SPEED_PLUS ? FB_TIMING_HIGHEST : FB_TIMING_HIGH, mode, third)[0];
    if (rate && fps != UINT32_MAX && fps > limits[rate - 1u] * 1000u)
        fps = limits[rate - 1u] * 1000u;
    if (silent_flash && fps != UINT32_MAX && fps > FB_FLASH_FPS)
        fps = FB_FLASH_FPS;
    if (slow && fps != UINT32_MAX && fps > slow)
        fps = slow;
    if (burst)
        fps = bursts[burst].rate;
    uint32_t settle = burst ? bursts[burst].settle : 0u;
    if (pace) {
        fps = paces[pace].rate;
        if (burst && burst < FB_BURST_SMOOTH) /* the smooth ones keep theirs, and Canon's is the same */
            settle = paces[pace].settle;
    }
    if (fps == block[0])
        return block;
    for (uint32_t i = 1u; i < FB_TIMING_WORDS; ++i)
        __atomic_store_n(&S.timing[i], settle && (i == FB_TIMING_CHECK || i == FB_TIMING_SETTLE) ? settle : block[i], __ATOMIC_RELAXED);
    PUT(timing[0], fps);
    return S.timing;
}

CODE static volatile uint32_t *word(uint32_t address)
{
    return (volatile uint32_t *)(uintptr_t)address;
}

/* Canon's names for Low-speed (0x109a: in shooting mode 0x2D). */
CODE static uint32_t low_name(uint32_t string)
{
    return string == 0x10aau || string == 0x109au;
}

/* The Q screen shows its drive mode item, set to Low-speed. */
CODE static uint32_t q_low_speed(void)
{
    return *word(FB_Q_DIALOG) && *word(FB_Q_ITEM) == FB_Q_ITEM_DRIVE && *word(FB_Q_DRIVE) == FB_LOW_SPEED;
}

CODE static uint32_t q_metering(void)
{
    return *word(FB_Q_DIALOG) && *word(FB_Q_ITEM) == FB_Q_ITEM_METERING;
}

CODE void focus_bracket_rate_step(uint32_t back)
{
    PUT(rate, fb_step(GET(rate), FB_RATES, back));
}

CODE const char *focus_bracket_rate_name(void)
{
    return names[GET(rate)];
}

CODE void focus_bracket_info_key(void)
{
    uint32_t dialog = *word(FB_INFO_DIALOG), line = *word(FB_INFO_LINE);
    if (!dialog || *word(FB_INFO_CLOSING) || line >= *word(FB_INFO_COUNT) || *word(*word(FB_INFO_MODES) + 4u * line) != FB_LOW_SPEED)
        return;
    focus_bracket_rate_step(0u);
    focus_bracket_api.info_name(FB_LOW_SPEED, 0u);
    (void)focus_bracket_api.redraw(dialog);
}

CODE void focus_bracket_key(void)
{
    if (*word(FB_Q_FADE))
        return;
    if (q_low_speed())
        focus_bracket_rate_step(0u);
    else if (q_metering())
        focus_zebra_choose(0u);
    else
        return;
    if (*word(FB_Q_NAME) == FB_TITLE_METERING || low_name(*word(FB_Q_NAME)) || *word(FB_Q_NAME) == FB_TITLE)
        *word(FB_Q_NAME) = 0u;
    ((void (*)(uint32_t))FB_Q_REFRESH)(1u);
}

static const char track_name[] DATA = "Whole area tracking Servo AF";
static const char long_names[][36] DATA = {"Limit subject to detect", "Start/stop whole area AF tracking", "Direct select of sub to detect", "Pre-cont. start delay", "0.2 sec."}; /* from FB_TEXT_LIMIT on */
static const char own_names[][20] DATA = {"Right eye", "Left eye", "Pre-cont. shooting", "Pre-cont. speed", "20 shots", "0.5 sec.", "1.5 sec.", "As burst", "5 fps", "10 fps", "15 fps", "20 fps", "25 fps"}; /* from FB_TEXT_RIGHT on */
CODE const char *focus_bracket_name(uint32_t string)
{
    if (string == FB_TEXT_CLOG2)
        return focus_badge_text();
    if (string == FB_TEXT_TRACK)
        return track_name;
    if (string - FB_TEXT_RIGHT < sizeof own_names / sizeof *own_names)
        return own_names[string - FB_TEXT_RIGHT];
    if (string - FB_TEXT_LIMIT < sizeof long_names / sizeof *long_names)
        return long_names[string - FB_TEXT_LIMIT];
    if (string == FB_TEXT_PEOPLE_ROW) /* straight from Canon's table */
        return ((const char *(*)(uint32_t, uint32_t))0xe026ad39u)(((uint32_t (*)(void))0xe07e14a7u)(), FB_TEXT_PEOPLE);
    if (string == FB_TEXT_PEOPLE && focus_models_auto())
        return ((const char *(*)(uint32_t))0xe0b5d22du)(FB_TEXT_AUTO); /* comes back here, for another string */
    if (string == FB_TITLE_METERING && q_metering())
        return focus_zebra_name();
    return low_name(string) || (string == FB_TITLE && q_low_speed()) ? focus_bracket_rate_name() : 0;
}

CODE const struct fb_row *focus_bracket_row(uint32_t id, uint32_t phase)
{
    if (phase == FB_ENTER) {
        const uint8_t *ctx = context();
        uint32_t mode = *(const uint32_t *)(const void *)(ctx + FB_CTX_MODE), active = ours(ctx, id, mode);
        uint32_t silent = (id == FB_SEQUENCE || id == FB_HIGH_RES) && mode == FB_ELECTRONIC && focus_flash_on(); /* Canon's own lists, and the wait */
        PUT(active, active);
        PUT(hold, pressed());
        /* A flash that never reports "charged" must not stop the burst. */
        PUT(wait, (active || silent) && flash_in_use(ctx) && charged(ctx));
        uint32_t drive = *(const uint32_t *)(const void *)(ctx + FB_CTX_DRIVE);
        focus_ahead_burst((id == FB_BURST_SEQUENCE || burst_kind(ctx, id, mode) >= FB_BURST_SMOOTH) && mode == FB_ELECTRONIC && continuous(drive) && drive != FB_LOW_SPEED &&
                          (pressed() || focus_ahead_filling()));
    }
    if (phase >= FB_EXIT) {
        PUT(wait, 0u);
        focus_ahead_burst(0u);
    }
    const struct fb_row *burst = burst_row(id, phase);
    if (burst)
        return burst;
    if (id != FB_SEQUENCE || phase >= FB_PHASES)
        return 0;
    if (!GET(active))
        return 0;
    return &fb_rows[phase];
}

CODE uint32_t focus_bracket_wait_bits(void)
{
    return GET(wait) ? FB_BUSY_BIT : 0u;
}

CODE uint32_t focus_bracket_let_go(void)
{
    uint32_t far = focus_far_reached();
    if (far != 2u)
        return far;
    return *(const uint32_t *)(const void *)(context() + FB_CTX_SHOTS) == FB_SHOTS_HOLD && GET(hold) && !pressed();
}

CODE uint32_t focus_bracket_busy(uint32_t canon)
{
    const uint8_t *ctx = context();
    if (GET(wait) && flash_in_use(ctx) && !charged(ctx)) {
        PUT(held, canon ? 2u : 1u);
        return 1u;
    }
    PUT(held, 0u);
    PUT(clears, S.clears + 1u); /* only this task writes it */
    return canon;
}

CODE void focus_bracket_step(void)
{
    uint32_t down = pressed();
    focus_ahead_step(down);
    if (down)
        PUT(hold, 1u);
    uint32_t held = GET(held), waiting = GET(wait), clears = GET(clears);
    if (!held || clears != S.seen)
        S.waited = 0u; /* each wait gets the full time */
    else if (S.waited < FB_WAIT_TICKS)
        S.waited++;
    S.seen = clears;
    /* After the burst the busy bit stays until the next flash status: ignore it then, unless Canon wants it. */
    uint32_t want = waiting ? S.waited >= FB_WAIT_TICKS : held == 1u;
    if (want && S.ignoring) {
        if (ignore_mask() & FB_BUSY_BIT) {
            S.ignoring = 2u;
            return;
        }
        if (S.ignoring == 1u)
            return; /* not handled yet */
        /* Canon reset its mask (E0C9C44C): post again, once. */
    } else if (want == S.ignoring)
        return;
    S.ignoring = want;
    (want ? focus_bracket_api.ignore_add : focus_bracket_api.ignore_remove)(FB_BUSY_BIT);
}
