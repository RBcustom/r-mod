/* Opt-in --crop-ratio camera (crop_ratio.h). No division (no libgcc is linked). */
#include "crop_ratio.h"
#include "crop_icon.h"
#include "frame_memory.h"
#include "frame-row/frame_row_constants.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
_Static_assert(sizeof(uintptr_t) == 4u, "native target pointers are 32-bit");
#else
#define CODE
#define DATA
#endif
_Static_assert(XPAN_FRAME_ROW_CASE_COUNT == CROP_RATIO_ROWS, "every live view row has a projection");
_Static_assert(!(XPAN_LARGE_HEIGHT % CROP_RATIO_STEP), "XPan's own height is one of the heights");

#define TOP(h) ((XPAN_LARGE_FULL_HEIGHT - (h)) / 2u)
#define PREVIEW_ROWS(h) ((h) * 15u / 64u & ~7u)
#define ROI(h) {XPAN_LARGE_WIDTH, 1u, 1u, 1u, 1u, 0u, 0u, 1u, 0u, TOP(h), XPAN_LARGE_WIDTH, (h)}
/* The same numbers a build without the option uses (jpeg_crop.c, preview_fix.c). */
static const struct crop_geometry xpan DATA = {
    .height = XPAN_LARGE_HEIGHT,
    .jpeg = {XPAN_LARGE_WIDTH, XPAN_LARGE_WIDTH, XPAN_LARGE_HEIGHT, 0u, 0u, 512u, 512u, 512u, 15u, 8u, 8u, 8u,
             XPAN_LARGE_HEIGHT / 8u - 1u, 1920u, 15u, 16u, 1u, 1u, 4u, 4u},
    .roi_a = ROI(XPAN_LARGE_HEIGHT),
    .roi_b = ROI(XPAN_LARGE_HEIGHT),
    .preview = {240u, 240u, 240u, 7u, 8u, 8u, 8u, PREVIEW_ROWS(XPAN_LARGE_HEIGHT) / 8u - 1u, 1920u,
                PREVIEW_ROWS(XPAN_LARGE_HEIGHT)},
};
#if CROP_RATIO_SWITCH
/* Canon's own 16:9. Nothing else in it is used: the hooks hand Canon its own records then (crop_ratio_off). */
static const struct crop_geometry stock DATA = {.height = XPAN_STOCK_LARGE_HEIGHT};
#define FIRST stock
#else
#define FIRST xpan
#endif
/* 2.71, 2.99, 4.00, 2.00, 2.39 */
const struct crop_settings crop_ratio_defaults DATA = {
    0u, {{XPAN_LARGE_HEIGHT, "XPan"}, {2736u, ""}, {2048u, ""}, {4096u, ""}, {3424u, ""}}};

static struct crop_geometry slots[2];
static uint32_t next_slot;                  /* in change() only */
static const struct crop_geometry *active; /* 0: FIRST */
static struct crop_settings settings;       /* valid once ready */
static uint32_t ready;
static uint32_t shot;                       /* height of the newest developed photo; 0: none yet */

#ifdef CROP_RATIO_HOST
extern uint32_t crop_ratio_host_read(uint32_t address);
extern void crop_ratio_host_write(uint32_t address, uint32_t value);
extern void crop_ratio_host_refresh(uint32_t argument);
#define read_word crop_ratio_host_read
#define write_word crop_ratio_host_write
#define refresh crop_ratio_host_refresh
#define irq_off() 0u
#define irq_restore(state) ((void)(state))
#else
CODE static uint32_t read_word(uint32_t address)
{
    return *(const volatile uint32_t *)(uintptr_t)address;
}
CODE static void write_word(uint32_t address, uint32_t value)
{
    *(volatile uint32_t *)(uintptr_t)address = value;
}
#define refresh(argument) ((void (*)(uint32_t))CROP_RATIO_REFRESH)(argument)
CODE static inline uint32_t irq_off(void)
{
    uint32_t state;
    __asm__ volatile("mrs %0, cpsr\n cpsid i" : "=r"(state)::"memory", "cc");
    return state;
}
CODE static inline void irq_restore(uint32_t state)
{
    if (!(state & 0x80u))
        __asm__ volatile("cpsie i" ::: "memory", "cc");
}
#endif

CODE uint32_t crop_ratio_divide(uint32_t n, uint32_t d)
{
    uint32_t q = 0u, r = 0u;
    for (uint32_t bit = 32u; bit-- > 0u;) {
        r = r << 1 | (n >> bit & 1u);
        if (r >= d) {
            r -= d;
            q |= 1u << bit;
        }
    }
    return q;
}

CODE const struct crop_geometry *crop_ratio_active(void)
{
    const struct crop_geometry *g = __atomic_load_n(&active, __ATOMIC_ACQUIRE);
    return g ? g : &FIRST;
}

CODE uint32_t crop_ratio_off(void)
{
#if CROP_RATIO_SWITCH
    return crop_ratio_active() == &stock;
#else
    return 0u;
#endif
}

CODE const uint32_t *crop_ratio_row(uint32_t index)
{
    const struct crop_geometry *g = crop_ratio_active();
#if CROP_RATIO_SWITCH
    if (g == &stock)
        return xpan_frame_row_cases[index].original;
#endif
    return g == &xpan ? xpan_frame_row_cases[index].projected : g->rows[index];
}

CODE const uint32_t *crop_ratio_original(uint32_t index)
{
    return xpan_frame_row_cases[index].original;
}

CODE void crop_ratio_mark_shot(void)
{
    __atomic_store_n(&shot, crop_ratio_active()->height, __ATOMIC_RELEASE);
}

CODE uint32_t crop_ratio_shot_height(void)
{
    uint32_t height = __atomic_load_n(&shot, __ATOMIC_ACQUIRE);
    return height ? height : XPAN_LARGE_HEIGHT;
}

CODE uint32_t crop_ratio_height_ok(uint32_t height)
{
    return height >= CROP_RATIO_MIN_HEIGHT && height <= CROP_RATIO_MAX_HEIGHT && !(height & (CROP_RATIO_STEP - 1u));
}

CODE static const struct crop_settings *current(void)
{
    return __atomic_load_n(&ready, __ATOMIC_ACQUIRE) ? &settings : &crop_ratio_defaults;
}

CODE uint32_t crop_ratio_selected(void)
{
    return current()->selected;
}

CODE static uint32_t hundredths(uint32_t height)
{
    return crop_ratio_divide(XPAN_LARGE_WIDTH * 100u + height / 2u, height);
}

CODE const char *crop_ratio_label(void)
{
    static const char unnamed[] DATA = "Crop", after[] DATA = ":1";
    static char out[CROP_RATIO_LABEL_BYTES];
    volatile char *to = out; /* volatile: no memcpy is linked */
    const struct crop_settings *s = current();
    const struct crop_preset *p = &s->preset[s->selected];
    const char *name = p->name[0] ? p->name : unnamed;
    uint32_t at = 0u, value = hundredths(p->height), tens = crop_ratio_divide(value, 10u);
    uint32_t ones = crop_ratio_divide(tens, 10u);
    for (; at < CROP_RATIO_NAME_LETTERS && name[at]; ++at)
        to[at] = name[at];
    to[at++] = ' ';
    to[at++] = (char)('0' + ones);
    to[at++] = '.';
    to[at++] = (char)('0' + (tens - ones * 10u));
    to[at++] = (char)('0' + (value - tens * 10u));
    for (uint32_t i = 0u; after[i]; ++i)
        to[at++] = after[i];
    to[at] = '\0';
    return out;
}

CODE static void build(struct crop_geometry *g, uint32_t height)
{
    volatile uint32_t *to = (volatile uint32_t *)g; /* volatile: no memcpy is linked */
    for (uint32_t i = 0u; i < sizeof(*g) / 4u; ++i)
        to[i] = ((const volatile uint32_t *)&xpan)[i];
    g->height = g->jpeg[2] = g->roi_a[11] = g->roi_b[11] = height;
    g->jpeg[12] = height / 8u - 1u;
    g->roi_a[9] = g->roi_b[9] = TOP(height);
    g->preview[9] = PREVIEW_ROWS(height);
    g->preview[7] = g->preview[9] / 8u - 1u;
    for (uint32_t i = 0u; i < CROP_RATIO_ROWS; ++i) {
        const uint32_t *stock = xpan_frame_row_cases[i].original;
        volatile uint32_t *row = g->rows[i];
        for (uint32_t w = 0u; w < 12u; ++w)
            row[w] = stock[w];
        /* Canon's 16:9 row shows 4608 rows: the nearest even height, centred. */
        uint32_t rows = 2u * crop_ratio_divide(stock[7] * height + XPAN_STOCK_LARGE_HEIGHT, 2u * XPAN_STOCK_LARGE_HEIGHT);
        uint32_t delta = (stock[7] - rows) / 2u;
        row[7] = rows;
        row[9] = stock[9] + delta;
        row[11] = stock[11] + delta;
    }
}

/* Canon's GUI keeps the height of the Large size (gui_crop.c) and asks for it again only with a new property. */
CODE static void gui_height(uint32_t from, uint32_t to)
{
    uint32_t owner = read_word(CROP_RATIO_GUI_OWNER);
    if (!frame_memory_data_span(owner, CROP_RATIO_GUI_HEIGHT + 4u) ||
        read_word(owner + CROP_RATIO_GUI_WIDTH) != XPAN_LARGE_WIDTH || read_word(owner + CROP_RATIO_GUI_HEIGHT) != from)
        return;
    write_word(owner + CROP_RATIO_GUI_HEIGHT, to);
}

CODE static uint32_t busy(void)
{
    return read_word(CROP_RATIO_JOB_MAIN) | read_word(CROP_RATIO_JOB_SUB) | read_word(CROP_RATIO_REC_STATE) |
           read_word(CROP_RATIO_DEVELOP);
}

/* Canon draws a button again only for a new state (crop_ratio.h, BUTTONS). */
CODE static void forget_buttons(void)
{
    write_word(CROP_RATIO_INFO_STATE, UINT32_MAX); /* no colour */
    for (uint32_t i = 0u; i < 12u; ++i)
        if (read_word(CROP_RATIO_SIDE_ITEMS + 8u * i) == CROP_RATIO_ITEM_ASPECT)
            write_word(CROP_RATIO_SIDE_STATES + 4u * i, CROP_RATIO_HIDDEN);
    for (uint32_t i = 0u; i < 9u; ++i)
        if (read_word(CROP_RATIO_OPTIONS + 12u * i) == 7u)
            write_word(CROP_RATIO_OPTIONS + 12u * i + 8u, CROP_RATIO_HIDDEN);
}

static uint32_t changing; /* 1 while a task is in the settings: the GUI's, or the worker's */

CODE static uint32_t change(uint32_t height)
{
    uint32_t from = crop_ratio_active()->height, free = next_slot;
    if (!crop_ratio_height_ok(height)
#if CROP_RATIO_SWITCH
        && height != XPAN_STOCK_LARGE_HEIGHT
#endif
    )
        return 0u;
    if (height == from)
        return 1u;
    if (busy())
        return 0u;
    const struct crop_geometry *g = &xpan;
#if CROP_RATIO_SWITCH
    if (height == XPAN_STOCK_LARGE_HEIGHT)
        g = &stock;
    else
#endif
    if (height != XPAN_LARGE_HEIGHT) {
        build(&slots[free], height);
        g = &slots[free];
    }
    uint32_t irq = irq_off();
    uint32_t refused = busy(); /* again, now that nothing on this core can start a photo */
    if (!refused)
        __atomic_store_n(&active, g, __ATOMIC_RELEASE);
    irq_restore(irq);
    if (refused)
        return 0u;
    if (g == &slots[free])
        next_slot = free ^ 1u;
    gui_height(from, height);
    crop_icon_show(height, hundredths(height));
    forget_buttons();
    return 1u;
}

CODE static uint32_t enter(void)
{
    return !__atomic_exchange_n(&changing, 1u, __ATOMIC_ACQUIRE);
}
CODE static void leave(void)
{
    __atomic_store_n(&changing, 0u, __ATOMIC_RELEASE);
}

CODE uint32_t crop_ratio_why(void)
{
    return !__atomic_load_n(&ready, __ATOMIC_ACQUIRE)                             ? 1u
           : read_word(CROP_RATIO_REC_STATE)                                      ? 2u
           : read_word(CROP_RATIO_JOB_MAIN) | read_word(CROP_RATIO_JOB_SUB)       ? 3u
           : read_word(CROP_RATIO_DEVELOP)                                        ? 4u
                                                                                  : 5u;
}

CODE uint32_t crop_ratio_next(void)
{
    if (!enter())
        return 0u;
    uint32_t next = settings.selected + 1u < CROP_RATIO_PRESETS ? settings.selected + 1u : 0u;
    uint32_t done = ready && !crop_ratio_off() && change(settings.preset[next].height);
    if (done)
        settings.selected = next;
    leave();
    return done;
}

CODE uint32_t crop_ratio_edit(uint32_t height, const char *name)
{
    if (!enter())
        return 0u;
    struct crop_preset *p = &settings.preset[settings.selected];
    uint32_t done = ready && !crop_ratio_off() && change(height ? height : p->height);
    if (done) {
        volatile char *to = p->name;
        uint32_t i = 0u;
        if (height)
            p->height = (uint16_t)height;
        for (; i < CROP_RATIO_NAME_LETTERS && name[i]; ++i)
            to[i] = name[i];
        while (i && to[i - 1u] == ' ')
            --i;
        for (; i < CROP_RATIO_NAME_BYTES; ++i)
            to[i] = '\0';
    }
    leave();
    return done;
}

CODE static void copy(struct crop_settings *to, const struct crop_settings *from)
{
    for (uint32_t i = 0u; i < CROP_SETTINGS_WORDS; ++i)
        ((volatile uint32_t *)to)[i] = ((const volatile uint32_t *)from)[i];
}

CODE uint32_t crop_ratio_settings_ok(const struct crop_settings *s)
{
    uint32_t ok = s->selected < CROP_RATIO_PRESETS;
    for (uint32_t i = 0u; i < CROP_RATIO_PRESETS; ++i) {
        const struct crop_preset *p = &s->preset[i];
        uint32_t ended = 0u;
        ok &= crop_ratio_height_ok(p->height);
        for (uint32_t k = 0u; k < CROP_RATIO_NAME_BYTES; ++k) {
            char c = p->name[k];
            ended |= !c || k >= CROP_RATIO_NAME_LETTERS;
            ok &= ended ? !c : c >= ' ' && c <= '~';
        }
    }
    return ok;
}

CODE uint32_t crop_ratio_start(const struct crop_settings *s)
{
    if (!enter())
        return 0u;
#if CROP_RATIO_SWITCH
    uint32_t done = 1u; /* crop_ratio_use sets the height */
#else
    uint32_t done = change(s->preset[s->selected].height);
#endif
    if (done) {
        copy(&settings, s);
        __atomic_store_n(&ready, 1u, __ATOMIC_RELEASE);
    }
    leave();
    return done;
}

#if CROP_RATIO_SWITCH
CODE void crop_ratio_use(uint32_t on)
{
    if (!__atomic_load_n(&ready, __ATOMIC_ACQUIRE) || on != crop_ratio_off() || !enter())
        return;
    (void)change(on ? settings.preset[settings.selected].height : XPAN_STOCK_LARGE_HEIGHT); /* refused: the next tick tries again */
    leave();
}
#endif

CODE uint32_t crop_ratio_settings(struct crop_settings *to)
{
    if (!enter())
        return 0u;
    copy(to, &settings);
    leave();
    return 1u;
}

CODE static uint32_t on_aspect_item(void)
{
    uint32_t owner = read_word(CROP_RATIO_GUI_OWNER);
    return read_word(CROP_RATIO_DIALOG) && read_word(CROP_RATIO_ITEM) == CROP_RATIO_ITEM_ASPECT &&
           !read_word(CROP_RATIO_FADE) && frame_memory_data_span(owner, CROP_RATIO_GUI_ASPECT + 4u) &&
           (read_word(owner + CROP_RATIO_GUI_ASPECT) & 0xffu) == 7u;
}

CODE void crop_ratio_key(uint32_t event)
{
    if (event != CROP_RATIO_EVENT_INFO || !on_aspect_item() || !crop_ratio_next())
        return;
    if (read_word(CROP_RATIO_LABEL_ID) == CROP_RATIO_STRING_ID)
        write_word(CROP_RATIO_LABEL_ID, 0u);
    refresh(1u);
}
