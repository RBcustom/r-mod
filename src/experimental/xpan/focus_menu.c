/* Opt-in --focus-bracket: the mod's settings page (see focus_bracket.h, "Settings page"). GUI task only.
 *
 * One of Canon's own menu pages with other texts: layout 0xD0, whose rows are the menu's own (a name, a value, the frame of the selected one),
 * set up and run the way DlgGPS.c does it (E0C342B4, E0C340A0). So Canon's code draws it, colours it, and handles SET and touch.
 * Above the rows are tabs, six of the layout's rows made narrow; the main dial or a touch changes them, as in Canon's menu (E1726D34).
 * It opens with INFO on top of the menu, or with it for a button's job. SET or a tap on one of the four presses replaces its rows by a grid of pictures, one for each job, as
 * Canon's own Customize buttons does it (E0C444B2, E0C43CE8): a box (type 2) with the picture, and an area over it that is touched (type 0x16). */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define OPTIONS __atomic_load_n(&focus_bracket_state.options, __ATOMIC_ACQUIRE)
#define EXTRAS __atomic_load_n(&focus_bracket_state.extras, __ATOMIC_ACQUIRE)
#define MORE __atomic_load_n(&focus_bracket_state.more, __ATOMIC_ACQUIRE)
#define FM_LAYOUT 0xd0u
#define FM_SCHEME 10u                /* Canon's colours for a page of the Setup menu */
#define FM_FIRMWARE 0x7du            /* menu function "Firmware" */
#define FM_FUNCTION 0xe0a81d45u      /* (item): the menu function of a line */
#define FM_GUIDE 0xe0a36e45u         /* (0): hide the menu's guidance, as before every page */
#define FM_CREATE 0xe07c9911u        /* (0, 0, callback, layout, 0): window; odd: an error */
#define FM_SHOW 0xe07c993du
#define FM_REDRAW 0xe07c8329u
#define FM_DELETE 0xe07c8bb1u
#define FM_HOLD_1 0xe07e8bf7u        /* no drawing until the two below */
#define FM_HOLD_2 0xe07e8bd5u
#define FM_DRAW_1 0xe07e8befu
#define FM_DRAW_2 0xe07e8bddu
#define FM_SWALLOWED 0xe07c493du     /* (event): the three tests of Canon's pages for events they do not know */
#define FM_SYSTEM 0xe07c559bu
#define FM_BUTTON 0xe07c56adu
#define FM_PALETTE 0xe07b9f73u       /* the menu's light or dark palette; its greys are magenta in the others */
#define FM_PALETTE_BACK 0xe07b97a9u
#define FM_SET 0xe07ca42du           /* (window, property, value, bytes, item) */
#define FM_POSITION 0xe07ca133u      /* (window, x, y, item) */
#define FM_SIZE 0xe07ca22fu          /* (window, width, height, item) */
#define FM_VISIBLE 0xe07c33d7u       /* (window, item, 0 or 1) */
#define FM_GET_FOCUS 0xe07ca8b7u     /* (window, uint16_t *item): the selected line */
#define FM_FOCUS 0xe07ca79bu         /* (window, item) */
#define FM_BACKGROUND 0xe07bc569u    /* (window, scheme) */
#define FM_TITLE_COLOUR 0xe07baddfu  /* (window, item, scheme) */
#define FM_LINE_COLOUR 0xe07bad27u   /* (window, item, scheme) */
#define FM_ROW_COLOURS 0xe07bcd5fu   /* (window, uint16_t items[], count, scheme) */
#define FM_MENU_PICTURE 0xe07c1eb9u  /* (window, item, 0) */
#define FM_MENU_COLOUR 0xe07bd055u   /* (window, item, 0, scheme) */
#define FM_BACK_COLOUR 0xe07bd09du
#define FM_BUTTON_COLOUR 0xe07bf56fu /* (window, box, 1 free or 0 pressed) */
#define FM_TOUCH_ON 0xe07bdecdu      /* 1: touch control is on */
#define FM_TOUCH_INIT 0xe07bdbd9u    /* (window, kind, touch, bytes, targets, count) */
#define FM_TOUCH_ITEMS 0xe07c1badu   /* (window, targets, count): lets the items report touches */
#define FM_ROW_EVENT 0xe07bef6bu     /* (window *, event, value, from, touch, row, scheme, action): marks a row and calls action(row) */
#define FM_NEW_ITEM 0xe07b9a03u      /* (window, type, x, y, width, height, item) */
#define FM_TOUCHABLE 0xe07c33e9u     /* (window, item, 0 or 1) */
#define FM_ACCENT 0xe07bae2bu        /* (scheme): the colour of the frame of a selected row */
#define FM_WHITE 0x40000169u         /* as the word MENU */
#define FM_BOX_COLOURS 0xe07bb77bu   /* (window, item, scheme) */
#define BOX_TEXT 0xc1100u            /* properties of a box: whether it shows its text and its picture, frame, picture, */
#define BOX_HAS_PICTURE 0xc1800u     /* how its size is given (1: by the height, as wide as it is drawn), height; the last three again for the selected box */
#define BOX_FRAME 0x30c0d00u
#define BOX_PICTURE 0x80c1b00u
#define BOX_SIZED 0xb0c3a00u
#define BOX_HEIGHT 0xa0c3c00u
#define BOX_PICTURE_MARKED 0x80c1c00u
#define BOX_SIZED_MARKED 0xb0c3f00u
#define BOX_HEIGHT_MARKED 0xa0c4100u
#define ROW_FRAME 0x30c0900u         /* properties of a row, as the layout gives them to its rows with a value */
#define ROW_LEFT 0x30c0d00u
#define ROW_RIGHT 0x30c0e00u
#define ROW_VALUE_LEFT 0x30c0f00u
#define ROW_NAME_FONT 0x30c1200u
#define ROW_VALUE_FONT 0x30c1300u
#define ROW_GROUND 0x90c1a00u        /* colours of a row that is not selected, twice each: Canon sets both alike (E07BBCE4) */
#define ROW_GROUND_2 0x90c1d00u
#define ROW_COLOUR 0x90c1e00u
#define ROW_COLOUR_2 0x90c1f00u
#define ROW_NAME 0x0bu
#define ROW_VALUE 0x10c4300u
#define ITEM_LINE 0x02u
#define ITEM_TITLE 0x03u
#define ITEM_TOUCH 0x10u             /* where the MENU button is touched */
#define ITEM_BUTTON 0x11u
#define ITEM_MENU 0x12u
#define ITEM_BACK 0x13u
#define TOUCH_ROW 6u
#define TOUCH_BUTTON 8u
#define ROW_TOP 76u                  /* the tabs and seven rows between the title's line (y 70, 71) and the MENU button (y 405) */
#define ROW_HEIGHT 41u
#define CALL(address) ((uint32_t (*)(void))(address))()
#define WINDOW_ITEM(address, item, value) ((void (*)(uint32_t, uint32_t, uint32_t))(address))(page, item, value)

#define TICKS __atomic_load_n(&focus_bracket_state.ticks, __ATOMIC_ACQUIRE)
#define ASK_TICKS 500u /* ten seconds */
#define BUTTONS __atomic_load_n(&focus_bracket_state.buttons, __ATOMIC_ACQUIRE)

enum { LINE_RATE_BUTTON, LINE_RATE_HELD, LINE_TRASH, LINE_TRASH_HELD, LINE_ICON, LINE_ISO, LINE_LONG, LINE_FORMAT, LINE_FLASH, LINE_DELAY, LINE_RATE, LINE_ZEBRA, LINE_FAST, LINE_KEEP, LINE_STAR, LINE_FRAMES, LINE_NO_MERGE, LINE_BODY, LINE_TIME, LINE_BULB, LINE_SOUND, LINE_FACE, LINE_XPAN, LINE_ZONE_WIDTH, LINE_ZONE_HEIGHT, LINE_ZONE_EYE, LINE_SENSOR, LINE_READING, LINE_PACE, LINE_FAR, LINE_FRONT, LINE_LENGTH, LINE_MOVIE, LINE_BURST, LINE_AHEAD, LINE_MODELS, LINE_MEMORY, LINE_GATE, LINES };
static const char labels[LINES][24] DATA = {"RATE, short press", "RATE, long press", "Trash, short press", "Trash, long press", "Subject icon", "ISO dial to Auto", "Elec. shutter 30 s",
                                            "Format keeps mod", "Flash with ES", "ES flash delay", "Low-speed rate", "Zebras", "ES up to 1/16000", "Keep bracketing on", "Star on 1st photo", "High-res: save 9", "High-res: no merge", "IBIS (camera)", "Time per photo", "Shutter past 30 s", "Sound with ES", "Next face in Servo", "XPan crop (16:9)", "Zone AF width", "Zone AF height", "Zone AF on eye", "Viewfinder sensor",
                                            "Sensor / limit", "Pre-capture speed", "Focus stack", "Start before focus", "Focal length", "Movies past 30 min", "ES burst speed", "Pre-capture", "R6 III autofocus", "Save memory", "Open gate 4.1K"};
_Static_assert(LINE_TRASH_HELD + 1 == FB_PRESSES, "the first lines are the presses");
static const char on_off[2][8] DATA = {"Enable", "Disable"};
static const char flash_names[FB_FLASH_LAST + 1u][16] DATA = {"Disable", "Enable", "Enable for X2T"};
static const char body_names[FB_BODY_KINDS][20] DATA = {"With lens switch", "Off", "On"};
static const char sound_names[FB_SOUNDS][8] DATA = {"Disable", "Shutter", "Click", "Beep"};
static const char bulb_names[2][16] DATA = {"Disable", "Up to 900 s"};
static const char far_names[2][20] DATA = {"Number of shots", "A to B with RATE"};
static const char frame_names[FB_FRAMES_KINDS][12] DATA = {"Disable", "JPEG", "RAW + JPEG"};
static const char title[] DATA = "R5 mod settings, v150"; /* the build number; tools/make_share.py refuses any other */
/* The layout has six rows with a value (0x0A to 0x0F) and six empty ones (4 to 9); those are the tabs. */
#define ROWS 6u /* on the screen; no tab has more lines */
static const uint16_t rows[ROWS] DATA = {0x0au, 0x0bu, 0x0cu, 0x0du, 0x0eu, 0x0fu};
static const struct { uint32_t item, kind, group; } targets[ROWS + 1u] DATA = {
    {0x0au, TOUCH_ROW, 0u}, {0x0bu, TOUCH_ROW, 0u}, {0x0cu, TOUCH_ROW, 0u}, {0x0du, TOUCH_ROW, 0u}, {0x0eu, TOUCH_ROW, 0u},
    {0x0fu, TOUCH_ROW, 0u}, {ITEM_TOUCH, TOUCH_BUTTON, 1u}};
#define TABS 6u
#define TAB_AREA 0x300u /* the areas over the tabs that are touched, numbers that nothing else has */
static const uint16_t tab_items[TABS] DATA = {0x04u, 0x05u, 0x06u, 0x07u, 0x08u, 0x09u};
static const char tab_names[TABS][8] DATA = {"Keys", "Shutter", "Focus", "Stacks", "Extras", "Other"};
static const uint8_t tab_widths[TABS] DATA = {108u, 143u, 109u, 119u, 127u, 114u}; /* the names in a photo of the screen (72, 124, 91, 101, 108, 95) and at least 17, never under 108 for a finger; together 720 */
#if FB_LOG
#define LOG_LINE LINE_READING
#elif FB_GATE
#define LOG_LINE LINE_GATE
#elif FB_MEMORY
#define LOG_LINE LINE_MEMORY
#else
#define LOG_LINE LINES
#endif
#if FB_MEMORY
#define MEMORY_NAME(i) (i) == LINE_MEMORY ? focus_memory_name() :
#else
#define MEMORY_NAME(i)
#endif
#if FB_GATE
#define GATE_NAME(i) (i) == LINE_GATE ? focus_gate_name() :
#else
#define GATE_NAME(i)
#endif
/* The first tab begins with the presses: close_grid counts on it. LINES: no line, at the end of a tab. */
static const uint8_t tabs[TABS][ROWS] DATA = {
    {LINE_RATE_BUTTON, LINE_RATE_HELD, LINE_TRASH, LINE_TRASH_HELD, LINE_ISO, LINE_FACE},
    {LINE_FLASH, LINE_DELAY, LINE_LONG, LINE_FAST, LINE_BULB, LINE_BODY},
    {LINE_ZONE_WIDTH, LINE_ZONE_HEIGHT, LINE_ZONE_EYE, LINE_LENGTH, LINE_ICON, LINE_ZEBRA},
    {LINE_FAR, LINE_FRONT, LINE_TIME, LINE_RATE, LINE_KEEP, LINE_STAR},
    {LINE_SOUND, LINE_BURST, LINE_AHEAD, LINE_PACE, LINE_MOVIE, LINE_MODELS},
#if defined(R5_CROP_RATIO) && R5_CROP_RATIO
    {LINE_XPAN, LINE_FRAMES, LINE_NO_MERGE, LINE_SENSOR, LINE_FORMAT, LOG_LINE}};
#else
    {LINE_FRAMES, LINE_NO_MERGE, LINE_SENSOR, LINE_FORMAT, LOG_LINE, LINES}};
#endif
/* The grid: box and area of job i are the items GRID + 2 i and GRID + 2 i + 1, numbers that no event and no item of the layout has. */
#define GRID 0x200u
#define GRID_COLUMNS 8u
#define GRID_CELLS 40u
#define GRID_LEFT 10u
#define GRID_X 88u
#define GRID_Y 65u
_Static_assert(FB_JOBS <= GRID_CELLS && ROW_TOP + 5u * GRID_Y <= 405u, "five lines of pictures fit above the MENU button");
static const uint16_t pictures[FB_JOBS] DATA = { /* Canon's own for its functions, the same order as names[] in focus_keys.c */
    0x87du, 0x8f3u, 0x3cfu, 0x4ffu, 0x531u, 0x4aau, 0x3b0u, 0x620u,
    0x4d3u, 0x03au, 0x52du, 0x777u, 0x4feu, 0x889u, 0x88eu, 0x900u, 0x39eu, 0x48bu, 0x8b0u, 0x779u, 0x09eu, 0x5a1u, 0x455u, 0x4cau, 0x7e7u,
    0x50bu, 0x8afu, 0x751u, 0x457u, 0x49cu, 0x5c6u, 0x8e3u, 0x7d7u, 0x59fu, 0x3adu, 0x05fu, FB_PICTURE_PRE & 0xffffu};
static uint32_t made;    /* the window has the items of the grid */
static uint32_t picking; /* the press that gets a job, plus one; 0: the grid is not shown */
static uint32_t chosen;  /* the selected job in the grid */
static uint32_t page; /* Canon's window, 0: not open */
static uint32_t tab;  /* the one shown; stays for the next time */
static uint32_t asked, asked_at; /* a button's job wants the page, since when */
/* Canon's record of a touch: window, kind, targets, count, whether a finger is down, what the event means */
static struct { uint32_t head[5]; uint32_t meaning; } row_touch, button_touch;

CODE static void hold(void)
{
    (void)CALL(FM_HOLD_1);
    (void)CALL(FM_HOLD_2);
}

CODE static void draw(void)
{
    (void)CALL(FM_DRAW_1);
    (void)CALL(FM_DRAW_2);
}

CODE static void redraw(void)
{
    ((void (*)(uint32_t))FM_REDRAW)(page);
}

CODE static void text(uint32_t item, uint32_t property, const char *what)
{
    uint32_t bytes = 1u;
    while (what[bytes - 1u])
        ++bytes;
    ((void (*)(uint32_t, uint32_t, const char *, uint32_t, uint32_t))FM_SET)(page, property, what, bytes, item);
}

CODE static void set(uint32_t item, uint32_t property, uint32_t value)
{
    ((void (*)(uint32_t, uint32_t, const uint32_t *, uint32_t, uint32_t))FM_SET)(page, property, &value, 4u, item);
}

CODE static void few(uint32_t item, uint32_t property, uint32_t value, uint32_t bytes)
{
    ((void (*)(uint32_t, uint32_t, const uint32_t *, uint32_t, uint32_t))FM_SET)(page, property, &value, bytes, item);
}

CODE static uint32_t line_of(uint32_t item) /* LINES: not a row */
{
    for (uint32_t i = 0u; i < ROWS; ++i)
        if (rows[i] == item)
            return tabs[tab][i];
    return LINES;
}

CODE static uint32_t selected(void)
{
    uint16_t item = 0u;
    ((void (*)(uint32_t, uint16_t *))FM_GET_FOCUS)(page, &item);
    return line_of(item);
}

#if FB_LOG
/* Up to three numbers of four or five digits, or four of three; no division is linked. */
CODE static const char *numbers(const uint32_t *value, uint32_t count)
{
    static char line[24];
    static const uint16_t tens[5] DATA = {10000u, 1000u, 100u, 10u, 1u};
    volatile char *to = line; /* volatile: no memset is linked */
    for (uint32_t i = 0u; i < count; ++i) {
        uint32_t rest = value[i], begun = 0u;
        if (i) {
            *to++ = ' ';
            *to++ = '/';
            *to++ = ' ';
        }
        for (uint32_t t = 0u; t < 5u; ++t) {
            char digit = '0';
            for (; rest >= tens[t]; rest -= tens[t])
                ++digit;
            begun |= digit != '0' || t == 4u;
            if (begun)
                *to++ = digit;
        }
    }
    *to = 0;
    return line;
}

/* The reading may be up to a third of a second old, and the page shows it as it was at the last key. */
CODE static const char *measured(void)
{
    uint32_t sensor = __atomic_load_n(&focus_bracket_state.sensor, __ATOMIC_ACQUIRE);
    uint32_t value[2] = {sensor & 0xffffu, sensor >> 16};
    return sensor ? numbers(value, 2u) : "-";
}
#else
#define measured() ""
#endif

CODE uint32_t focus_menu_open(void)
{
    return page != 0u;
}

CODE static void fill(void) /* the names of a rate and a look start with "Low speed " and "Zebra " */
{
    uint32_t options = OPTIONS;
    for (uint32_t row = 0u; row < ROWS; ++row) {
        uint32_t i = tabs[tab][row];
        if (i >= LINES)
            break;
        text(rows[row], ROW_NAME, labels[i]);
        text(rows[row], ROW_VALUE, i < FB_PRESSES ? focus_job_name(fb_job(BUTTONS, i))
                                 : i == LINE_FLASH ? flash_names[FB_FLASH_FIELD(options)] : i == LINE_DELAY ? focus_flash_delay_name() : i == LINE_RATE ? focus_bracket_rate_name() + 10 : i == LINE_ZEBRA ? focus_zebra_name() + 6
                                 : i == LINE_FAST ? on_off[!(EXTRAS & FB_FAST)] : i == LINE_KEEP ? on_off[!(EXTRAS & FB_KEEP)] : i == LINE_STAR ? on_off[!(EXTRAS & FB_STAR)] : i == LINE_FRAMES ? frame_names[FB_FRAMES_FIELD(EXTRAS)] : i == LINE_NO_MERGE ? on_off[!(EXTRAS & FB_NO_MERGE)] : i == LINE_BODY ? body_names[FB_BODY_FIELD(EXTRAS)] : i == LINE_TIME ? focus_time_name() : i == LINE_BULB ? bulb_names[!!(EXTRAS & FB_BULB)] : i == LINE_SOUND ? sound_names[FB_SOUND_FIELD(EXTRAS)] : i == LINE_FACE ? on_off[!(MORE & FB_FACES)] : i == LINE_XPAN ? on_off[!(MORE & FB_XPAN)] : i == LINE_LENGTH ? on_off[!(MORE & FB_LENGTH)] : i == LINE_MOVIE ? on_off[!(MORE & FB_MOVIE)] : i == LINE_BURST ? focus_burst_name() : i == LINE_AHEAD ? focus_ahead_name() : i == LINE_MODELS ? focus_engine_all_name() : MEMORY_NAME(i) GATE_NAME(i) i == LINE_PACE ? focus_pace_name() : i == LINE_FAR ? far_names[!!(EXTRAS & FB_A_TO_B)] : i == LINE_FRONT ? focus_front_name() : i == LINE_ZONE_WIDTH ? focus_zone_name(EXTRAS, FB_ZONE_WIDTH_SHIFT)
                                 : i == LINE_ZONE_HEIGHT ? focus_zone_name(EXTRAS, FB_ZONE_HEIGHT_SHIFT)
                                 : i == LINE_ZONE_EYE ? on_off[!(EXTRAS & FB_EYE)] : i == LINE_SENSOR ? focus_sensor_name() : i > LINE_SENSOR ? measured() : on_off[options >> (i - LINE_ICON) & 1u]);
    }
}

/* Hidden items are not touched either. The selected item cannot be hidden: select one of the others first. */
CODE static void show(uint32_t item, uint32_t on, uint32_t touch)
{
    WINDOW_ITEM(FM_VISIBLE, item, on);
    if (touch)
        WINDOW_ITEM(FM_TOUCHABLE, item, on && CALL(FM_TOUCH_ON));
}

CODE static void show_rows(uint32_t on)
{
    for (uint32_t i = 0u; i < ROWS; ++i)
        show(rows[i], on && tabs[tab][i] < LINES, 1u);
    for (uint32_t i = 0u; i < TABS; ++i) {
        show(tab_items[i], on, 0u);
        show(TAB_AREA + i, on, 1u);
    }
}

CODE static void choose_tab(uint32_t next)
{
    uint32_t accent = ((uint32_t (*)(uint32_t))FM_ACCENT)(FM_SCHEME);
    tab = next;
    ((void (*)(uint32_t, const uint16_t *, uint32_t, uint32_t))FM_ROW_COLOURS)(page, tab_items, TABS, FM_SCHEME);
    set(tab_items[tab], ROW_GROUND, accent);
    set(tab_items[tab], ROW_GROUND_2, accent);
    set(tab_items[tab], ROW_COLOUR, FM_WHITE);
    set(tab_items[tab], ROW_COLOUR_2, FM_WHITE);
    show(rows[0], 1u, 1u); /* every tab has a first line; a hidden row cannot be selected */
    ((void (*)(uint32_t, uint32_t))FM_FOCUS)(page, rows[0]);
    show_rows(1u);
    fill();
}

CODE static void lay_out(void)
{
    ((void (*)(uint32_t, uint32_t))FM_BACKGROUND)(page, FM_SCHEME);
    WINDOW_ITEM(FM_TITLE_COLOUR, ITEM_TITLE, FM_SCHEME);
    WINDOW_ITEM(FM_LINE_COLOUR, ITEM_LINE, FM_SCHEME);
    text(ITEM_TITLE, ROW_NAME, title);
    ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FM_SIZE)(page, 660u, 44u, ITEM_TITLE); /* wider: a press and the name of its job */
    for (uint32_t i = 0u, x = 0u; i < TABS; x += tab_widths[i++]) {
        uint32_t target[3] = {TAB_AREA + i, TOUCH_BUTTON, 3u};
        text(tab_items[i], ROW_NAME, tab_names[i]);
        set(tab_items[i], ROW_LEFT, 8u);
        set(tab_items[i], ROW_NAME_FONT, 38u);
        ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FM_POSITION)(page, x, ROW_TOP, tab_items[i]);
        ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FM_SIZE)(page, tab_widths[i], ROW_HEIGHT, tab_items[i]);
        (void)((uint32_t (*)(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t))FM_NEW_ITEM)(page, 0x16u, x, ROW_TOP, tab_widths[i], ROW_HEIGHT, TAB_AREA + i);
        ((void (*)(uint32_t, const void *, uint32_t))FM_TOUCH_ITEMS)(page, target, 1u);
    }
    ((void (*)(uint32_t, const uint16_t *, uint32_t, uint32_t))FM_ROW_COLOURS)(page, rows, ROWS, FM_SCHEME);
    for (uint32_t i = 0u; i < ROWS; ++i) {
        uint32_t row = rows[i];
        set(row, ROW_FRAME, 4u);
        set(row, ROW_LEFT, 50u);
        set(row, ROW_RIGHT, 4u);
        set(row, ROW_VALUE_LEFT, 360u);
        set(row, ROW_NAME_FONT, 38u);
        set(row, ROW_VALUE_FONT, 38u);
        ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FM_POSITION)(page, 0u, ROW_TOP + ROW_HEIGHT * (i + 1u), row);
        ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FM_SIZE)(page, 720u, ROW_HEIGHT, row);
    }
    WINDOW_ITEM(FM_MENU_PICTURE, ITEM_MENU, 0u);
    ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FM_MENU_COLOUR)(page, ITEM_MENU, 0u, FM_SCHEME);
    ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FM_BACK_COLOUR)(page, ITEM_BACK, 0u, FM_SCHEME);
    void (*init)(uint32_t, uint32_t, void *, uint32_t, const void *, uint32_t) =
        (void (*)(uint32_t, uint32_t, void *, uint32_t, const void *, uint32_t))FM_TOUCH_INIT;
    init(page, TOUCH_ROW, &row_touch, sizeof(row_touch), targets, ROWS + 1u);
    init(page, TOUCH_BUTTON, &button_touch, sizeof(button_touch), targets, ROWS + 1u);
    uint32_t touch = CALL(FM_TOUCH_ON) != 0u;
    if (touch) {
        ((void (*)(uint32_t, const void *, uint32_t))FM_TOUCH_ITEMS)(page, targets, ROWS + 1u);
        WINDOW_ITEM(FM_BUTTON_COLOUR, ITEM_BUTTON, 1u);
    }
    WINDOW_ITEM(FM_VISIBLE, ITEM_BUTTON, touch);
    WINDOW_ITEM(FM_VISIBLE, ITEM_TOUCH, touch);
    choose_tab(tab);
}

CODE static void set_job(uint32_t line, uint32_t job)
{
    uint32_t buttons = BUTTONS;
    __atomic_store_n(&focus_bracket_state.buttons, buttons ^ (fb_job_swap(fb_job(buttons, line), line) ^ fb_job_swap(job, line)) << 8u * line, __ATOMIC_RELEASE);
}

/* Selects a job; the title says for which press, and its name. */
CODE static void mark(uint32_t job)
{
    static char line[sizeof(labels[0]) + 24u];
    const char *parts[3] = {labels[picking - 1u], ": ", focus_job_name(job)};
    uint32_t n = 0u;
    for (uint32_t i = 0u; i < 3u; ++i)
        for (const char *c = parts[i]; *c && n < sizeof(line) - 1u; ++c)
            line[n++] = *c;
    line[n] = 0;
    chosen = job;
    text(ITEM_TITLE, ROW_NAME, line);
    ((void (*)(uint32_t, uint32_t))FM_FOCUS)(page, GRID + 2u * job);
}

CODE static void show_grid(uint32_t on)
{
    for (uint32_t item = GRID; item < GRID + 2u * FB_JOBS; ++item)
        show(item, on, item & 1u);
}

CODE static void open_grid(uint32_t line)
{
    for (uint32_t i = 0u, x = GRID_LEFT, y = ROW_TOP; i < FB_JOBS && !made; ++i) {
        uint32_t item = GRID + 2u * i, picture = 0x40000000u | pictures[i];
        uint32_t target[3] = {item + 1u, TOUCH_BUTTON, 2u};
        uint32_t (*create)(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t) =
            (uint32_t (*)(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t))FM_NEW_ITEM;
        (void)create(page, 2u, x, y, GRID_X - 4u, GRID_Y - 4u, item);
        (void)create(page, 0x16u, x, y, GRID_X - 4u, GRID_Y - 4u, item + 1u);
        set(item, BOX_TEXT, 0u);
        set(item, BOX_HAS_PICTURE, 1u);
        set(item, BOX_FRAME, 4u);
        set(item, BOX_PICTURE, picture);
        set(item, BOX_PICTURE_MARKED, picture);
        WINDOW_ITEM(FM_BOX_COLOURS, item, FM_SCHEME);
        few(item, BOX_SIZED, 1u, 1u);
        few(item, BOX_HEIGHT, i == FB_JOB_MENU ? 34u : 40u, 2u); /* the word MENU is wide */
        few(item, BOX_SIZED_MARKED, 1u, 1u);
        few(item, BOX_HEIGHT_MARKED, i == FB_JOB_MENU ? 34u : 40u, 2u);
        ((void (*)(uint32_t, const void *, uint32_t))FM_TOUCH_ITEMS)(page, target, 1u);
        x += GRID_X;
        if (x == GRID_LEFT + GRID_COLUMNS * GRID_X) {
            x = GRID_LEFT;
            y += GRID_Y;
        }
    }
    made = 1u;
    picking = line + 1u;
    show_grid(1u);
    mark(fb_job(BUTTONS, line));
    show_rows(0u);
}

CODE static void close_grid(void)
{
    uint32_t line = picking - 1u;
    picking = 0u;
    show_rows(1u);
    text(ITEM_TITLE, ROW_NAME, title);
    ((void (*)(uint32_t, uint32_t))FM_FOCUS)(page, rows[line]);
    show_grid(0u);
}

/* A key or a touch while the grid is shown. 1: used. */
CODE static uint32_t grid_event(uint32_t event, uint32_t value, uint32_t from)
{
    uint32_t steps, job = (event - GRID) >> 1;
    if (job < FB_JOBS) { /* SET on the box, or its area is touched */
        if (event & 1u) {
            if (!from)
                return 1u;
            value = ((uint32_t (*)(uint32_t, void *))button_touch.meaning)(value, &button_touch);
            if (value == 2u) /* pressed; let go it is chosen, let go elsewhere not */
                mark(job);
            if (value != 1u)
                return 1u;
        }
        set_job(picking - 1u, job);
        close_grid();
        return 1u;
    }
    switch (event) {
    case 0x80eu: case 0x815u: case 0x826u: /* up, down, left, right; the dials take one step, as on Canon's page (E0C446E0) */
        steps = GRID_CELLS - GRID_COLUMNS;
        break;
    case 0x810u: case 0x817u: case 0x82au:
        steps = GRID_COLUMNS;
        break;
    case 0x80cu: case 0x813u: case 0x81du: case 0x81fu: case 0x821u: case 0x824u: case 0x82cu:
        steps = GRID_CELLS - 1u;
        break;
    case 0x80au: case 0x819u: case 0x81cu: case 0x81eu: case 0x820u: case 0x825u: case 0x828u:
        steps = 1u;
        break;
    default:
        return 0u;
    }
    job = chosen;
    do {
        job += steps;
        if (job >= GRID_CELLS)
            job -= GRID_CELLS;
    } while (job >= FB_JOBS); /* the empty places at the end */
    mark(job);
    return 1u;
}

CODE static void change(uint32_t line, uint32_t back)
{
    uint32_t options = OPTIONS;
    if (line >= LINES)
        return;
    if (line == LINE_RATE) {
        focus_bracket_rate_step(back);
        return;
    }
    if (line == LINE_DELAY) {
        focus_flash_delay_step(back, 0u);
        return;
    }
    if (line == LINE_ZEBRA) {
        focus_zebra_choose(back);
        return;
    }
    if (line == LINE_MODELS) {
        focus_models_choose();
        return;
    }
#if FB_GATE
    if (line == LINE_GATE) {
        focus_gate_choose();
        return;
    }
#endif
#if FB_MEMORY
    if (line == LINE_MEMORY) {
        focus_memory_ask();
        return;
    }
#endif
    if (line == LINE_FAR) {
        focus_far_choose();
        return;
    }
    if (line == LINE_FRONT) {
        __atomic_store_n(&focus_bracket_state.front, fb_step(__atomic_load_n(&focus_bracket_state.front, __ATOMIC_ACQUIRE), FB_FRONTS - 1u, back), __ATOMIC_RELEASE);
        return;
    }
    if (line == LINE_FACE || line == LINE_XPAN || line == LINE_LENGTH || line == LINE_MOVIE) {
        __atomic_store_n(&focus_bracket_state.more, MORE ^ (line == LINE_FACE ? FB_FACES : line == LINE_XPAN ? FB_XPAN : line == LINE_LENGTH ? FB_LENGTH : FB_MOVIE), __ATOMIC_RELEASE);
        return;
    }
    if (line == LINE_BURST) {
        uint32_t more = MORE;
        __atomic_store_n(&focus_bracket_state.more, (more & ~FB_BURST_BITS(7u)) | FB_BURST_BITS(fb_step(FB_BURST_FIELD(more), FB_BURSTS - 1u, back)), __ATOMIC_RELEASE);
        return;
    }
    if (line == LINE_AHEAD) {
        /* The half press first, as Canon's own menu has it: with a full press nothing seems to happen before it. */
        static const uint8_t order[FB_AHEADS] DATA = {0u, FB_AHEAD_CANON, 5u, 6u, 7u, 8u, 1u, 2u, 3u, 4u};
        uint32_t more = MORE, at = 0u;
        while (at < FB_AHEADS - 1u && order[at] != FB_AHEAD_FIELD(more))
            ++at;
        __atomic_store_n(&focus_bracket_state.more, (more & ~(15u << FB_AHEAD_SHIFT)) | (uint32_t)order[fb_step(at, FB_AHEADS - 1u, back)] << FB_AHEAD_SHIFT, __ATOMIC_RELEASE);
        return;
    }
    if (line == LINE_PACE) {
        uint32_t more = MORE;
        __atomic_store_n(&focus_bracket_state.more, (more & ~(7u << FB_PACE_SHIFT)) | fb_step(FB_PACE_FIELD(more), FB_PACES - 1u, back) << FB_PACE_SHIFT, __ATOMIC_RELEASE);
        return;
    }
    if (line >= LINE_READING) /* any key shows them anew */
        return;
    if (line >= LINE_FAST) {
        uint32_t extras = EXTRAS, shift = line == LINE_ZONE_WIDTH ? FB_ZONE_WIDTH_SHIFT : line == LINE_SENSOR ? FB_SENSOR_SHIFT : FB_ZONE_HEIGHT_SHIFT;
        if (line == LINE_FAST)
            extras ^= FB_FAST;
        else if (line == LINE_KEEP)
            extras ^= FB_KEEP;
        else if (line == LINE_STAR)
            extras ^= FB_STAR;
        else if (line == LINE_FRAMES)
            extras = (extras & ~(3u << FB_FRAMES_SHIFT)) | fb_step(FB_FRAMES_FIELD(extras), FB_FRAMES_KINDS - 1u, back) << FB_FRAMES_SHIFT;
        else if (line == LINE_NO_MERGE)
            extras ^= FB_NO_MERGE;
        else if (line == LINE_BODY)
            extras = (extras & ~(3u << FB_BODY_SHIFT)) | fb_step(FB_BODY_FIELD(extras), FB_BODY_KINDS - 1u, back) << FB_BODY_SHIFT;
        else if (line == LINE_TIME)
            extras = (extras & ~(7u << FB_TIME_SHIFT)) | fb_step(FB_TIME_FIELD(extras), FB_TIMES - 1u, back) << FB_TIME_SHIFT;
        else if (line == LINE_BULB)
            extras ^= FB_BULB;
        else if (line == LINE_SOUND)
            extras = (extras & ~(3u << FB_SOUND_SHIFT)) | fb_step(FB_SOUND_FIELD(extras), FB_SOUNDS - 1u, back) << FB_SOUND_SHIFT;
        else if (line == LINE_ZONE_EYE)
            extras ^= FB_EYE;
        else
            extras = (extras & ~(7u << shift)) | fb_step(FB_ZONE_FIELD(extras, shift), (line == LINE_ZONE_WIDTH ? FB_ZONE_WIDTHS : line == LINE_SENSOR ? FB_SENSOR_LEVELS : FB_ZONE_HEIGHTS) - 1u, back) << shift;
        __atomic_store_n(&focus_bracket_state.extras, extras, __ATOMIC_RELEASE);
        return;
    }
    if (line < FB_PRESSES) {
        set_job(line, fb_step(fb_job(BUTTONS, line), FB_JOBS - 1u, back));
        return;
    }
    if (line == LINE_FLASH)
        options = (options & ~(31u << FB_FLASH_SHIFT)) | fb_step(FB_FLASH_FIELD(options), FB_FLASH_LAST, back) << FB_FLASH_SHIFT;
    else
        options ^= 1u << (line - LINE_ICON);
    __atomic_store_n(&focus_bracket_state.options, options, __ATOMIC_RELEASE);
}

CODE static void press(uint32_t row) /* SET or a tap on a row; Canon draws afterwards */
{
    uint32_t line = line_of(row);
    if (line < FB_PRESSES)
        open_grid(line);
    else if (line == LINE_DELAY)
        focus_flash_delay_step(0u, 1u);
    else
        change(line, 0u);
    fill();
}

CODE static void move(uint32_t back)
{
    uint32_t line = selected(), row = 0u, last = 0u;
    for (uint32_t i = 0u; i < ROWS && tabs[tab][i] < LINES; last = i++)
        if (tabs[tab][i] == line)
            row = i;
    ((void (*)(uint32_t, uint32_t))FM_FOCUS)(page, rows[fb_step(row, last, back)]);
}

CODE static void leave(void)
{
    uint32_t window = page;
    page = picking = made = 0u;
    if (window) {
        (void)CALL(FM_PALETTE_BACK);
        ((void (*)(uint32_t))FM_DELETE)(window);
    }
}

/* Canon's callback for a window. 0: used, 1: the window below gets the event too. from: the window an event is meant for. A row reports SET and
 * touches as an event with its own number, a touch with from set; so does the area of the MENU button. */
CODE static uint32_t event_handler(uint32_t window, uint32_t unused, uint32_t event, uint32_t value, uint32_t from)
{
    uint32_t (*test)(uint32_t), back = 0u;
    (void)unused;
    if (page && line_of(event) < LINES) {
        ((void (*)(uint32_t *, uint32_t, uint32_t, uint32_t, void *, uint32_t, uint32_t, void (*)(uint32_t)))FM_ROW_EVENT)(
            &page, event, value, from, &row_touch, event, FM_SCHEME, press);
        return 0u;
    }
    if (page && picking && grid_event(event, value, from)) {
        fill();
        redraw();
        return 0u;
    }
    if (page && event - TAB_AREA < TABS) { /* the finger is lifted on a tab */
        if (from && ((uint32_t (*)(uint32_t, void *))button_touch.meaning)(value, &button_touch) == 1u) {
            choose_tab(event - TAB_AREA);
            redraw();
        }
        return 0u;
    }
    switch (event) {
    case 0x804u: /* the window system ends */
        page = picking = made = 0u;
        return 1u;
    case 0x805u: /* Canon wants the pages closed */
        leave();
        return from != window;
    case ITEM_TOUCH:
        if (!page || !from)
            return 0u;
        value = ((uint32_t (*)(uint32_t, void *))button_touch.meaning)(value, &button_touch);
        if (value == 2u || value == 4u) { /* pressed, let go elsewhere */
            WINDOW_ITEM(FM_BUTTON_COLOUR, ITEM_BUTTON, value == 4u);
            break;
        }
        if (value != 1u)
            return 0u;
        /* fall through */
    case 0x83eu: /* MENU */
    case 0x1000000eu: /* INFO */
        if (page && picking) { /* back to the rows, nothing changed */
            close_grid();
            WINDOW_ITEM(FM_BUTTON_COLOUR, ITEM_BUTTON, 1u);
            break;
        }
        hold();
        leave();
        draw();
        return 0u;
    case 0x821u: /* main dial: the tabs */
        back = 1u;
        /* fall through */
    case 0x820u: case 0x1000002bu: /* the button that takes Canon's menu to its next tab */
        if (page && !picking)
            choose_tab(fb_step(tab, TABS - 1u, back));
        break;
    case 0x80eu: case 0x815u: case 0x81du: case 0x81fu: case 0x826u: /* up: controller, dials */
        back = 1u;
        /* fall through */
    case 0x810u: case 0x817u: case 0x81cu: case 0x81eu: case 0x82au: /* down */
        if (page)
            move(back);
        break;
    case 0x80cu: case 0x813u: case 0x824u: case 0x82cu: /* left */
        back = 1u;
        /* fall through */
    case 0x80au: case 0x819u: case 0x825u: case 0x828u: /* right */
        change(selected(), back);
        break;
    default:
        test = (uint32_t (*)(uint32_t))FM_SWALLOWED;
        if (test(event))
            return 0u;
        test = (uint32_t (*)(uint32_t))FM_SYSTEM;
        if (test(event))
            return 1u;
        test = (uint32_t (*)(uint32_t))FM_BUTTON;
        return test(event) == 0u;
    }
    if (page) {
        fill();
        redraw();
    }
    return 0u;
}

CODE static void open(void)
{
    ((void (*)(uint32_t))FM_GUIDE)(0u);
    hold();
    uint32_t made = ((uint32_t (*)(uint32_t, uint32_t, uint32_t (*)(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t), uint32_t,
                                   uint32_t))FM_CREATE)(0u, 0u, event_handler, FM_LAYOUT, 0u);
    if (made && !(made & 1u)) {
        page = made;
        (void)CALL(FM_PALETTE);
        lay_out();
        ((void (*)(uint32_t))FM_SHOW)(made);
    }
    draw();
}

/* INFO on a page of the main menu. 1: used, on the line "Firmware". */
CODE uint32_t focus_menu_info(uint32_t window)
{
    uint16_t item = 0u;
    ((void (*)(uint32_t, uint16_t *))FM_GET_FOCUS)(window, &item);
    if (page || ((uint32_t (*)(uint32_t))FM_FUNCTION)(item) != FM_FIRMWARE)
        return 0u;
    open();
    return 1u;
}

CODE void focus_menu_ask(void)
{
    asked = 1u;
    asked_at = TICKS;
}

/* Canon may refuse to open its menu, or do it later while it writes to the card: a menu opened by hand long after that is only Canon's. */
CODE void focus_menu_shown(void)
{
    uint32_t now = asked && TICKS - asked_at < ASK_TICKS;
    asked = 0u;
    if (now && !page)
        open();
}
