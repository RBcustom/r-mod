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
#define FK_TRACK_STATE 0xe0173cb1u
#define FK_TRACK_MACHINE 0x1807cu   /* 0: none yet */
#define FK_FRAME_KIND 0x12a8u       /* the kind of the frame, in the data the GUI keeps ([0x171dc]) */
#define FK_FRAME_CHOOSES 0xe076e2e5u /* (kind): 1 for 3, 6, 7 and 8, whose subject the direction keys change */
#define FK_FRAME_KEYS 0xe076fa8fu   /* are the direction keys for the AF frame now; reads only */
#define FACE_WAIT 5u                /* 0.1 s for Canon to take a push itself */
#define FACE_LATE 25u
#define FK_CONDUCTOR 0x12690u        /* pointer: the camera conductor's data */
#define FK_IN_MOVIE 0xe0746687u      /* (its data): 1 while a button's function for movies counts; reads only */
#define DIRECT_AF 5u                 /* the joystick's function "Direct AF point selection" */
#define JOYSTICK 0x38u               /* its number at the chip of the switches (table E1CE217C) */
#define FK_TRACKER 0x5464u          /* where Canon keeps its face tracker (E05732CC); 0: none yet */
#define FK_NEXT_FACE 0xe057385fu    /* (1 or 2: which way, 0) */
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
#define PICTURE_TRACK 0x4000005fu /* Canon's for the whole area */
#define PICTURE_AUTO 0x40000324u /* Canon's letters "AUTO", without the picture from the card */
#define AUTO_HEIGHT 22u          /* they are wider: 48 then */
static const uint8_t places[3][4] DATA = {{121u, 60u, 36u, 32u}, {13u, 60u, 32u, 28u}, {15u, 46u, 32u, 28u}}; /* x/4, y, height, picture height */
/* The focal length: in an item of live view that nothing of Canon's draws in, a row of five pictures (type 0x18) like that of the shutter speed. Canon's own
 * function puts a character's picture in each; its letters number 4 have the ten digits and "mm" as one picture. An item of type 1 takes no text at all. */
#define LENGTH 0x116u
#define LENGTH_CELLS 5u
#define LENGTH_LETTERS 4u
#define LENGTH_COLOR 0x40000001u /* as the shutter speed */
#define LENGTH_AT 0x130ff8u     /* mm, two bytes, from each message of the lens (E05540C6); 0 without one */
#define LONGEST_MM 9999u
#define LENGTH_WIDTH 85u /* Canon's for it; four digits and "mm" are 84 */
#define LENGTH_HEIGHT 34u
#define FK_ITEM_LETTERS 0xe0791fafu /* (window, item, text, cells, color, letters) */
#define FK_FORMAT 0xe0809e27u    /* (to, format, ...) */
static const char length_format[] DATA = "%dm";
static const uint8_t length_places[3][2] DATA = {{94u, 60u}, {27u, 60u}, {29u, 46u}}; /* x/4, y: beside the subject's icon */
static uint32_t length_drawn; /* GUI task only */
static uint32_t drawn, marked_at, seen, seen_at; /* GUI task only; seen: what was followed last, and when */
#define SEEN_TICKS 25u /* it is still shown for half a second */
static uint32_t face_step, face_at; /* a push that Canon has not taken yet: 1 or 2, which way */
static uint32_t face_held; /* the way the joystick is pushed now, 0 neither; task of the switches only */
static void face_refresh(void);
#define ICON_STACK 0x400004ffu /* Canon's for focus bracketing: point A is marked */
#define BLINK_TICKS 15u        /* the icon goes away for 0.3 s at every new mark */
#define EXTRAS __atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE)
static void restore_stack(void);

/* GUI task. RATE marks point A now. */
CODE static uint32_t marking(void)
{
    return EXTRAS & FB_A_TO_B && focus_bracket_api.lv_state() != MOVIE && ((uint32_t (*)(void))FK_GET_BRACKET)() == 1u;
}

/* GUI task, at every refresh of live view. With its switch off nothing is touched. */
CODE static void length_refresh(uint32_t window, uint32_t force)
{
    uint32_t mm = *(const volatile uint16_t *)LENGTH_AT, screen = ((uint32_t (*)(void))FK_SCREEN)(), now = 0u;
    if (__atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE) & FB_LENGTH && mm - 1u < LONGEST_MM && screen <= 1u &&
        ((uint32_t (*)(uint32_t))FK_INFO_SHOWN)(INFO_EXPOSURE)) {
        if (screen && ((uint32_t (*)(void))FK_POSTURE)())
            screen = 2u;
        now = mm | screen << 16;
    }
    if (now == length_drawn && !(force && now))
        return;
    length_drawn = now;
    if (now) {
        char text[16];
        ((int (*)(char *, const char *, ...))FK_FORMAT)(text, length_format, mm);
        ((void (*)(uint32_t, uint32_t, const char *, uint32_t, uint32_t, uint32_t))FK_ITEM_LETTERS)(window, LENGTH, text, LENGTH_CELLS, LENGTH_COLOR, LENGTH_LETTERS);
        ((void (*)(uint32_t, uint32_t, uint32_t))FK_ITEM_PLACE)(window, 1u, LENGTH);
        ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FK_ITEM_POSITION)(window, 4u * length_places[screen][0], length_places[screen][1], LENGTH);
        ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FK_ITEM_SIZE)(window, LENGTH_WIDTH, LENGTH_HEIGHT, LENGTH);
    }
    ((void (*)(uint32_t, uint32_t, uint32_t))FK_ITEM_SHOW)(window, LENGTH, now != 0u);
}

/* The picture for the subject that is followed now, if the setting does not say it already: any with "Auto", else a horse, a plane or a train. */
CODE static uint32_t followed(uint32_t automatic)
{
    uint32_t now = focus_models_seen();
    if (now) {
        seen = now;
        seen_at = TICKS;
    } else if (TICKS - seen_at >= SEEN_TICKS)
        seen = 0u;
    return seen > 3u ? focus_buttons_pictures() ? FB_PICTURE_HORSE + seen - 4u : 0u : seen && automatic ? pictures[seen] : 0u;
}

/* GUI task, at every refresh of live view. */
CODE uint32_t focus_subject_icon(uint32_t window, uint32_t force)
{
    uint32_t (*visible)(uint32_t) = (uint32_t (*)(uint32_t))FK_VISIBLE;
    uint32_t tracking[3], screen, now = 0u;
    focus_flash_refresh();
    restore_stack();
    face_refresh();
    focus_bulb_refresh(window);
    length_refresh(window, force);
    focus_buttons_icon(window, force);
    if (visible(ICON_LENS)) {
        drawn = ~0u;
        return 0u;
    }
    *(volatile uint32_t *)CANON_LENS_SHOWN = 0u;
    ((void (*)(uint32_t *))FK_GET_TRACKING)(tracking);
    screen = ((uint32_t (*)(void))FK_SCREEN)();
    uint32_t stack = __atomic_load_n(&focus_bracket_state.far_set, __ATOMIC_ACQUIRE) && marking(), automatic = stack || tracking[0] != 1u ? 0u : focus_models_auto(), found = stack || !tracking[0] ? 0u : followed(automatic);
    if (found)
        automatic = found;
    if (stack ? screen <= 1u && TICKS - marked_at >= BLINK_TICKS
              : !(OPTIONS & FB_NO_ICON) && screen <= 1u && tracking[0] <= 3u && ((uint32_t (*)(uint32_t))FK_INFO_SHOWN)(INFO_EXPOSURE)) {
        if (screen && ((uint32_t (*)(void))FK_POSTURE)())
            screen = 2u;
        now = 1u + (stack ? 4u : tracking[0]) + 5u * screen + 15u * (automatic & 0xfffu);
    }
    if (now == drawn && !force)
        return 1u;
    drawn = now;
    if (now) {
        const uint8_t *place = places[screen];
        uint32_t look[3] = {stack ? ICON_STACK : automatic ? automatic : pictures[tracking[0]], (automatic == PICTURE_AUTO ? AUTO_HEIGHT : place[3]) | 100u << 16, 100u}, angle = 0u;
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
    "Playback", "R5 mod settings", "Track whole area", "Pre-cont. shooting"};
static const uint8_t functions[FB_JOB_TRACK - FB_JOB_CANON] DATA = {0x51u, 0x07u, 0x5au, 0x45u, 0x52u, 0x3eu, 0x44u, 0x23u, 0x0au, 0x40u, 0x42u, 0x1au, 0x3fu,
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

/* GUI task. Subjects: 1 people, 2 animals, 3 vehicles, 0 no priority: the order of Canon's menu; with the new subjects Auto before 0. */
CODE static void do_job(uint32_t job, uint32_t event, uint32_t window)
{
    uint32_t tracking[3];
    if (job == FB_JOB_ZEBRA)
        focus_zebra_choose(0u);
    else if (job == FB_JOB_METHOD)
        next_method();
    else if (job == FB_JOB_AHEAD)
        focus_buttons_ahead();
    else if (job == FB_JOB_TRACK) {
        uint32_t on = __atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE) & FB_TRACK;
        focus_track_choose(FB_TRACK_LINE, on != 0u);
        focus_buttons_say(on ? pictures[0] : PICTURE_TRACK);
    } else if (job >= FB_JOB_CANON && job < FB_JOB_TRACK) {
        if (job == FB_JOB_MENU)
            focus_menu_ask();
        ((void (*)(uint32_t, uint32_t, uint32_t))FK_INVOKE)(functions[job - FB_JOB_CANON], event, 0u);
    } else if (job > FB_JOB_NOTHING && job < FB_JOB_METHOD)
        change_line(job);
    if (job != FB_JOB_SUBJECT)
        return;
    ((void (*)(uint32_t *))FK_GET_TRACKING)(tracking);
    tracking[0] = focus_models_next(tracking[0]);
    ((void (*)(const uint32_t *))FK_SET_TRACKING)(tracking);
    if (window && focus_subject_icon(window, 0u))
        ((void (*)(uint32_t))FK_REDRAW)(window);
}

CODE void focus_key_job(uint32_t job)
{
    do_job(job, 0u, 0u);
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

CODE static uint32_t face_state(void) /* bits 0-4: state of the tracking, 0x1f none; bit 5: movie */
{
    uint32_t state = *(const volatile uint32_t *)FK_TRACK_MACHINE ? ((uint32_t (*)(void))FK_TRACK_STATE)() & 0x1fu : 0x1fu;
    return state | (uint32_t)(focus_bracket_api.lv_state() == MOVIE) << 5;
}

CODE static uint32_t in_movie(void) /* as Canon's button settings see it */
{
    uint32_t conductor = *(const volatile uint32_t *)FK_CONDUCTOR;
    return conductor && ((uint32_t (*)(uint32_t))FK_IN_MOVIE)(conductor) == 1u;
}

/* Camera conductor: Canon asks what the joystick does. In a movie, with the switch on, always "Direct AF point selection"; 0: Canon's own setting, which is
 * never changed. */
CODE uint32_t focus_face_job(void)
{
    return __atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE) & FB_FACES && in_movie() ? DIRECT_AF : 0u;
}

CODE static uint32_t face_focusing(void) /* focus is held, as the tracker was told (E05EDAC6) */
{
    uint32_t tracker = *(const volatile uint32_t *)FK_TRACKER;
    return tracker && *(const volatile uint32_t *)(tracker + 0x118u);
}

#if FB_LOG
CODE static void face_note(uint32_t what, uint32_t state)
{
    uint32_t tracker = *(const volatile uint32_t *)FK_TRACKER, lock = 0u, others = 0u, closed = 0u, eyes = 0u;
    if (tracker) {
        lock = *(const volatile uint32_t *)(tracker + 0x10cu) & 0xffu;
        others = (uint32_t)(*(const volatile uint32_t *)(tracker + 0x138u) != 0u) | /* there is another subject to go to */
                 face_focusing() << 1;
        eyes = (uint32_t)(*(const volatile uint32_t *)(tracker + 0x5cu) != 0u) << 7 |  /* eye detection is on */
               (uint32_t)(*(const volatile uint32_t *)(tracker + 0x13cu) != 0u) << 15; /* both eyes found: a step goes to the other one */
        closed = *(const volatile uint32_t *)(tracker + 0x11cu) == 2u;
    }
    focus_note(FB_NOTE_FACE, (int32_t)(closed << 27 | others << 24 | lock << 16 | what << 8 | eyes | in_movie() << 6 | state));
}
#else
#define face_note(what, state) ((void)sizeof((what) + (state)))
#endif

/* The task that hears from the switches: every change of one, before the camera's states, which leave out the joystick while focus is held. value: 0 let go,
 * 1 middle, 2 up, 3 up right, 4 up left, 5 right, 6 left, 7 down right, 8 down left, 9 down. While Servo follows a subject (state 0x14) the step goes to the
 * tracker from here, left and right as Canon has them; it refuses by itself (E05ED502, E05ED356: lock states 0, 4, 0x80 are taken). In a movie, or with focus
 * held, the state may stay 0x11: Canon's screen gets 0.1 s to take the push.
 * shortcut: not turned round for a camera held upside down, as Canon does; add E07DAE72 and E07C5CE0 if it is asked for.
 * shortcut: the lock switch does not stop it; ask E05C0EA8 if that is missed. */
CODE void focus_face(uint32_t id, const uint32_t *value, uint32_t length)
{
    if (id != JOYSTICK || length != 1u || !(__atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE) & FB_FACES))
        return;
    uint32_t push = *value, way = push - 3u <= 5u ? 2u - (push & 1u) : 0u, before = face_held;
    face_held = way;
    if (push - 1u > 8u)
        return;
    uint32_t state = face_state();
    face_note(push == 1u ? 0x7fu : 0x75u + push, state); /* the codes of E0108B02 */
    if (!way || way == before || !*(const volatile uint32_t *)FK_TRACKER) /* rolling on from right to up right is one push */
        return;
    if ((state & 0x1fu) == 0x14u) {
        ((void (*)(uint32_t, uint32_t))FK_NEXT_FACE)(way, 0u); /* posts to the tracker */
    } else if ((state & 0x1fu) == 0x11u && (state >> 5 || face_focusing())) {
        __atomic_store_n(&face_at, TICKS, __ATOMIC_RELEASE);
        __atomic_store_n(&face_step, way, __ATOMIC_RELEASE);
    }
}

/* GUI task: a direction key reached the AF frame. */
CODE void focus_face_key(uint32_t key)
{
    if (!(__atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE) & FB_FACES))
        return;
    uint32_t kind = *(const volatile uint32_t *)(*(const volatile uint32_t *)0x171dcu + FK_FRAME_KIND), taken = ((uint32_t (*)(void))FK_FRAME_KEYS)() != 0u;
    focus_note(FB_NOTE_KEY, (int32_t)(taken << 24 | (key & 0xffu) << 16 | (kind & 0xffu) << 8 | face_state()));
    if (taken && ((uint32_t (*)(uint32_t))FK_FRAME_CHOOSES)(kind))
        __atomic_store_n(&face_step, 0u, __ATOMIC_RELEASE); /* Canon's own step */
}

/* GUI task, at every refresh of live view. */
CODE static void face_refresh(void)
{
    uint32_t way = __atomic_load_n(&face_step, __ATOMIC_ACQUIRE), waited = TICKS - __atomic_load_n(&face_at, __ATOMIC_ACQUIRE);
    if (!way || waited < FACE_WAIT)
        return;
    __atomic_store_n(&face_step, 0u, __ATOMIC_RELEASE);
    if (waited > FACE_LATE) /* a menu was open: no step out of the blue */
        return;
    face_note(way, face_state());
    ((void (*)(uint32_t, uint32_t))FK_NEXT_FACE)(way, 0u);
}
