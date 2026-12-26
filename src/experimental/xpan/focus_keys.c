/* Opt-in --focus-bracket: shortcuts while shooting, the trash and RATE buttons (with an icon for the subject to detect) and Auto ISO (see focus_bracket.h, "Shortcuts"). */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define OPTIONS __atomic_load_n(&focus_bracket_state.options, __ATOMIC_ACQUIRE)
#define PRESS_ERASE 0x10000014u
#define PRESS_RATE 0x10000032u        /* one more: let go */
#define BUTTONS __atomic_load_n(&focus_bracket_state.buttons, __ATOMIC_ACQUIRE)
#define TICKS __atomic_load_n(&focus_bracket_state.ticks, __ATOMIC_ACQUIRE)
/* Canon's CUSTOM_InvokeFunc(function, event, its value): what its Customize buttons screen starts, by Canon's numbers. It refuses by itself. */
#define FK_INVOKE 0xe0b16411u
#define FK_POST 0xe04a787bu         /* (0, key code, 0, 1): a key for the GUI task, as E08ABFF4 does */
#define FK_KEY_HANDLER 0x92d4u      /* what Canon does with a key now ... */
#define FK_POST_DIRECT 0xe08abff5u  /* ... this: hands it on at once */
#define FK_QUEUE_DEPTH 0x5478u
#define QUEUE_BUSY 4u
/* Canon's quick settings: (item) 0: may be changed now; (item, value) 1: may be chosen, "Limit AF methods" included; get; set. */
#define FK_ITEM_LOCKED 0xe07a2b1du
#define FK_ITEM_ALLOWS 0xe07a3099u
#define FK_ITEM_GET 0xe07a3243u
#define FK_ITEM_CHOOSE 0xe07a3757u
#define ITEM_METHOD 10u
#define METHODS 11u                 /* their numbers are 1, 2 (Face+Tracking), 4 to 8 and 10 */
#define METHOD_BITS 0x5f6u
#define MOVIE 2u                    /* focus_bracket_api.lv_state */
#define FK_RECORDING 0xe07c6fb9u   /* movie recording state, 0: none; reads only */
#define FK_GET_TRACKING 0xe07d7761u /* three words: subject, and two other AF settings */
#define FK_SET_TRACKING 0xe07d773du
#define FK_REMEMBER_AUTO 0xe038a7ffu /* 1: ISO goes back to Auto when Canon's metering ends; 0: forget that */
/* Canon's menu lines: the rule that greys one out (function, 0, 0, words; the first stays 0 for a line in use), and what they set. */
#define FK_LINE_STATE 0xe0b19b0fu
#define LINE_WORDS (0x1c8u / 4u)
#define LINE_BRACKET 0x10fu
#define LINE_SHUTTER 0x118u
#define LINE_SIMULATION 0x25u
#define FK_GET_BRACKET 0xe07db6ebu
#define FK_SET_BRACKET 0xe07db863u
#define STACK_TICKS 25u /* half a second between two tries */
#define FK_GET_SHUTTER 0xe07db6b9u
#define FK_SET_SHUTTER 0xe07db6a1u
#define SHUTTER_FIRST_CURTAIN 0u
#define SHUTTER_MECHANICAL 2u
#define SHUTTER_ELECTRONIC 3u
#define FK_GET_SIMULATION 0xe07d84d3u /* 1 on, 0 off, 3 with the depth of field button only */
#define FK_SET_SIMULATION 0xe07d84bdu
#define CTX_ISO_LOCKS 0xaa0u        /* AE lock and similar */
#define CTX_ISO_TURNED 0xc48u       /* the ISO dial was turned while metering */

#define ICON 0x126u                  /* the item, see focus_bracket.h */
#define ICON_LENS 0x8au              /* Canon's rule for it: a dual fisheye lens */
#define INFO_EXPOSURE 1u
#define ICON_ANGLE 0x20c1d00u
#define FK_VISIBLE 0xe0778dafu       /* (rule) */
#define FK_INFO_SHOWN 0xe0a6a019u    /* (kinds): does the chosen INFO screen show them */
#define FK_SCREEN 0xe07c5ccfu        /* 0 rear screen, 1 viewfinder, others are outputs */
#define FK_POSTURE 0xe0b0e22fu       /* 0 level, else held upright; the viewfinder's layout follows it */
#define FK_ITEM_SET 0xe07ca42du
#define FK_ITEM_PICTURE 0xe062843fu  /* (window, item, {picture, height, percent, percent}) */
#define FK_ITEM_PLACE 0xe0628001u    /* (window, 1, item): Canon's place, and room for the outline */
#define FK_ITEM_POSITION 0xe07936c7u
#define FK_ITEM_SIZE 0xe07936f1u
#define FK_ITEM_SHOW 0xe07c33d7u
#define FK_REDRAW 0xe06024a7u        /* (window) */
#define CANON_LENS_SHOWN 0x229d4u    /* what Canon last drew in the item */

static const uint32_t pictures[4] DATA = {0x400003cfu, 0x4000087du, 0x4000087cu, 0x4000087eu}; /* OFF, person, dog, car */
static const uint8_t places[3][4] DATA = {{121u, 60u, 36u, 32u}, {13u, 60u, 32u, 28u}, {15u, 46u, 32u, 28u}}; /* x/4, y, height, picture height */
static uint32_t drawn, marked_at; /* GUI task only */
#define ICON_STACK 0x400004ffu /* Canon's for focus bracketing: point A is marked */
#define BLINK_TICKS 15u        /* the icon goes away for 0.3 s at every new mark */
#define EXTRAS __atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE)
static void restore_stack(void);

/* GUI task. RATE marks point A now. */
CODE static uint32_t marking(void)
{
    return EXTRAS & FB_A_TO_B && focus_bracket_api.lv_state() != MOVIE && ((uint32_t (*)(void))FK_GET_BRACKET)() == 1u;
}

/* GUI task, at every refresh of live view. */
CODE uint32_t focus_subject_icon(uint32_t window, uint32_t force)
{
    uint32_t (*visible)(uint32_t) = (uint32_t (*)(uint32_t))FK_VISIBLE;
    uint32_t tracking[3], screen, now = 0u;
    focus_flash_refresh();
    restore_stack();
    focus_bulb_refresh(window);
    if (visible(ICON_LENS)) {
        drawn = ~0u;
        return 0u;
    }
    *(volatile uint32_t *)CANON_LENS_SHOWN = 0u;
    ((void (*)(uint32_t *))FK_GET_TRACKING)(tracking);
    screen = ((uint32_t (*)(void))FK_SCREEN)();
    uint32_t stack = __atomic_load_n(&focus_bracket_state.far_set, __ATOMIC_ACQUIRE) && marking();
    if (stack ? screen <= 1u && TICKS - marked_at >= BLINK_TICKS
              : !(OPTIONS & FB_NO_ICON) && screen <= 1u && tracking[0] <= 3u && ((uint32_t (*)(uint32_t))FK_INFO_SHOWN)(INFO_EXPOSURE)) {
        if (screen && ((uint32_t (*)(void))FK_POSTURE)())
            screen = 2u;
        now = 1u + (stack ? 4u : tracking[0]) + 5u * screen;
    }
    if (now == drawn && !force)
        return 1u;
    drawn = now;
    if (now) {
        const uint8_t *place = places[screen];
        uint32_t look[3] = {stack ? ICON_STACK : pictures[tracking[0]], place[3] | 100u << 16, 100u}, angle = 0u;
        ((uint32_t (*)(uint32_t, uint32_t, const void *, uint32_t, uint32_t))FK_ITEM_SET)(window, ICON_ANGLE, &angle, 4u, ICON);
        ((void (*)(uint32_t, uint32_t, const void *))FK_ITEM_PICTURE)(window, ICON, look);
        ((void (*)(uint32_t, uint32_t, uint32_t))FK_ITEM_PLACE)(window, 1u, ICON);
        ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FK_ITEM_POSITION)(window, 4u * place[0], place[1], ICON);
        ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FK_ITEM_SIZE)(window, 48u, place[2], ICON);
    }
    ((void (*)(uint32_t, uint32_t, uint32_t))FK_ITEM_SHOW)(window, ICON, now != 0u);
    return 1u;
}

/* Would Canon's menu let this line be changed now? */
CODE static uint32_t allowed(uint32_t function)
{
    static uint32_t line[LINE_WORDS]; /* GUI task only; too large for its stack */
    for (volatile uint32_t *word = line; word < line + LINE_WORDS; ++word) /* volatile: no memset is linked */
        *word = 0u;
    ((void (*)(uint32_t, uint32_t, const void *, uint32_t *))FK_LINE_STATE)(function, 0u, 0, line);
    return !line[0];
}

/* GUI task: Canon's menu or a button's job sets focus bracketing. */
CODE void focus_stack_chosen(uint32_t on)
{
    uint32_t extras = __atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE);
    __atomic_store_n(&focus_bracket_state.extras, on == 1u ? extras | FB_STACK : extras & ~FB_STACK, __ATOMIC_RELEASE);
}

/* GUI task, at every refresh of live view: focus bracketing as it was before power-off, once. */
CODE static void restore_stack(void)
{
    static uint32_t done, asked;
    uint32_t extras = __atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE), now = TICKS;
    if (done || !(extras & FB_KEEP) || !(extras & FB_STACK) || now - asked < STACK_TICKS)
        return;
    asked = now;
    if (((uint32_t (*)(void))FK_GET_BRACKET)() != 1u) {
        if (focus_bracket_api.lv_state() == MOVIE || !allowed(LINE_BRACKET))
            return;
        ((void (*)(uint32_t))FK_SET_BRACKET)(1u);
    }
    done = 1u;
}

/* GUI task. The jobs that change a line of Canon's photo menu; nothing happens where that menu would refuse. */
CODE static void change_line(uint32_t job)
{
    uint32_t function = job == FB_JOB_BRACKET ? LINE_BRACKET : job == FB_JOB_SIMULATION ? LINE_SIMULATION : LINE_SHUTTER;
    uint32_t get = job == FB_JOB_BRACKET ? FK_GET_BRACKET : job == FB_JOB_SIMULATION ? FK_GET_SIMULATION : FK_GET_SHUTTER;
    uint32_t set = job == FB_JOB_BRACKET ? FK_SET_BRACKET : job == FB_JOB_SIMULATION ? FK_SET_SIMULATION : FK_SET_SHUTTER;
    if (focus_bracket_api.lv_state() == MOVIE || !allowed(function))
        return;
    uint32_t value = ((uint32_t (*)(void))get)();
    if (function != LINE_SHUTTER)
        value = value != 1u;
    else if (value == SHUTTER_ELECTRONIC)
        value = SHUTTER_MECHANICAL;
    else
        value = job == FB_JOB_SHUTTER && value == SHUTTER_MECHANICAL ? SHUTTER_FIRST_CURTAIN : SHUTTER_ELECTRONIC;
    ((void (*)(uint32_t))set)(value);
}

static const char names[FB_JOBS][20] DATA = {
    "Subject to detect", "Zebras", "Off", "Focus bracketing", "Shutter mode", "Mech. / Electronic", "Expo. simulation", "Next AF method",
    "Eye detection", "AF point to center", "Move AF point", "Peaking", "Focus guide", "Touch & drag AF", "Touch shutter", "Magnify", "ISO speed",
    "Drive mode", "White balance", "Picture Style", "Auto Light. Opt.", "Image quality", "Crop/aspect ratio", "Flash settings", "Card/folder",
    "Create folder", "Shooting mode", "Dial functions", "Viewfinder/screen", "Eco mode", "Max. brightness", "Wi-Fi/Bluetooth", "Quick Control",
    "Playback", "R5 mod settings"};
static const uint8_t functions[FB_JOBS - FB_JOB_CANON] DATA = {0x51u, 0x07u, 0x5au, 0x45u, 0x52u, 0x3eu, 0x44u, 0x23u, 0x0au, 0x40u, 0x42u, 0x1au, 0x3fu,
                                                              0x10u, 0x43u, 0x2fu, 0x24u, 0x60u, 0x36u, 0x35u, 0x46u, 0x33u, 0x28u, 0x53u, 0x25u, 0x22u, 0x1eu}; /* the last: "Menu display" */

CODE const char *focus_job_name(uint32_t job)
{
    return names[job];
}

/* GUI task. The next AF method that Canon's own screen would offer now. */
CODE static void next_method(void)
{
    uint32_t (*allows)(uint32_t, uint32_t) = (uint32_t (*)(uint32_t, uint32_t))FK_ITEM_ALLOWS;
    if (((uint32_t (*)(uint32_t))FK_ITEM_LOCKED)(ITEM_METHOD))
        return;
    uint32_t method = ((uint32_t (*)(uint32_t))FK_ITEM_GET)(ITEM_METHOD);
    if (method >= METHODS)
        return;
    for (uint32_t i = 1u; i < METHODS; ++i) {
        method = fb_step(method, METHODS - 1u, 0u);
        if (METHOD_BITS >> method & 1u && allows(ITEM_METHOD, method) == 1u) {
            ((void (*)(uint32_t, uint32_t))FK_ITEM_CHOOSE)(ITEM_METHOD, method);
            return;
        }
    }
}

/* GUI task. Subjects: 1 people, 2 animals, 3 vehicles, 0 no priority: the order of Canon's menu. */
CODE static void do_job(uint32_t job, uint32_t event, uint32_t window)
{
    uint32_t tracking[3];
    if (job == FB_JOB_ZEBRA)
        focus_zebra_choose(0u);
    else if (job == FB_JOB_METHOD)
        next_method();
    else if (job >= FB_JOB_CANON && job < FB_JOBS) {
        if (job == FB_JOB_MENU)
            focus_menu_ask();
        ((void (*)(uint32_t, uint32_t, uint32_t))FK_INVOKE)(functions[job - FB_JOB_CANON], event, 0u);
    } else if (job > FB_JOB_NOTHING && job < FB_JOB_METHOD)
        change_line(job);
    if (job != FB_JOB_SUBJECT)
        return;
    ((void (*)(uint32_t *))FK_GET_TRACKING)(tracking);
    tracking[0] = (tracking[0] + 1u) & 3u;
    ((void (*)(const uint32_t *))FK_SET_TRACKING)(tracking);
    if (window && focus_subject_icon(window, 0u))
        ((void (*)(uint32_t))FK_REDRAW)(window);
}

static uint32_t since, held; /* held: a press that may become a long one; the GUI task sets it, both clear it */

/* Worker, every 20 ms. A button held for half a second: send its "let go" now, once, the way Canon's own key code does. The GUI task then does
 * the long job. While Canon keeps keys back or its queue is busy, wait; at the latest the real "let go" does it. */
CODE void focus_key_step(void)
{
    uint32_t press = __atomic_load_n(&held, __ATOMIC_ACQUIRE);
    if (!press || TICKS - __atomic_load_n(&since, __ATOMIC_ACQUIRE) < FB_LONG_PRESS || *(const volatile uint32_t *)FK_KEY_HANDLER != FK_POST_DIRECT ||
        *(const volatile uint32_t *)FK_QUEUE_DEPTH > QUEUE_BUSY)
        return;
    __atomic_store_n(&held, 0u, __ATOMIC_RELEASE); /* a new press in this very moment is lost here: its long job then waits for the real "let go" */
    ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FK_POST)(0u, (press & 0xffu) + 1u, 0u, 1u);
}

/* GUI task. A button without a job for a long press acts when it is pressed, the others when they are let go or have been held long enough. */
CODE void focus_subject_key(uint32_t event, uint32_t window)
{
    static uint32_t pressed;
    uint32_t press = event & ~1u, slot = press == PRESS_ERASE ? FB_PRESS_TRASH : FB_PRESS_RATE, buttons = BUTTONS, waits;
    if ((press != PRESS_ERASE && press != PRESS_RATE) || ((uint32_t (*)(void))FK_RECORDING)())
        return;
    if (press == PRESS_RATE && marking()) { /* the button does nothing else then */
        pressed = 0u;
        __atomic_store_n(&held, 0u, __ATOMIC_RELEASE);
        if (event != press)
            return;
        focus_far_mark();
        marked_at = TICKS;
        if (window && focus_subject_icon(window, 0u))
            ((void (*)(uint32_t))FK_REDRAW)(window);
        return;
    }
    waits = fb_job(buttons, slot + 1u) != FB_JOB_NOTHING;
    if (event == press) {
        pressed = waits ? press : 0u;
        __atomic_store_n(&since, TICKS, __ATOMIC_RELEASE);
        __atomic_store_n(&held, pressed, __ATOMIC_RELEASE);
        if (waits)
            return;
    } else {
        if (pressed != press) /* pressed on another screen */
            return;
        pressed = 0u;
        __atomic_store_n(&held, 0u, __ATOMIC_RELEASE);
        slot += TICKS - since >= FB_LONG_PRESS;
    }
    do_job(fb_job(buttons, slot), press, window);
}

/* Camera control task. The dial went below the lowest ISO; step: clicks, ISO, highest, lowest. Returns the new ISO. */
CODE uint32_t focus_iso_auto(const int32_t *step, uint8_t *ctx, uint32_t movie)
{
    if (OPTIONS & FB_NO_ISO || movie || *(volatile uint32_t *)(ctx + CTX_ISO_LOCKS) || step[0] >= 0 || step[1] <= 0 || step[1] > step[3])
        return (uint32_t)step[3]; /* Canon's own */
    *(volatile uint32_t *)(ctx + CTX_ISO_TURNED) = 0u;
    ((void (*)(uint32_t))FK_REMEMBER_AUTO)(0u);
    return 0u;
}
