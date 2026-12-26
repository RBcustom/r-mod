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

CODE const uint32_t *focus_bracket_params(uint32_t id, uint32_t mode, uint32_t third)
{
    const uint8_t *ctx = context();
    uint32_t mine = ours(ctx, id, mode), rate = GET(rate);
    uint32_t drive = *(const uint32_t *)(const void *)(ctx + FB_CTX_DRIVE);
    if (drive != FB_LOW_SPEED)
        rate = 0u;
    drive = focus_bracket_drive(drive);
    uint32_t silent_flash = mode == FB_ELECTRONIC && focus_flash_on() && flash_in_use(ctx);
    uint32_t slow = id == FB_SEQUENCE && !bulb(ctx) ? times[FB_TIME_FIELD(GET(extras))].rate : 0u;
    if (!mine && !rate && !silent_flash && !slow)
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
    if (fps == block[0])
        return block;
    for (uint32_t i = 1u; i < FB_TIMING_WORDS; ++i)
        __atomic_store_n(&S.timing[i], block[i], __ATOMIC_RELAXED);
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

CODE const char *focus_bracket_name(uint32_t string)
{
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
    }
    if (phase >= FB_EXIT)
        PUT(wait, 0u);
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
    if (pressed())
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
