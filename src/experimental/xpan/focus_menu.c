/* Opt-in --focus-bracket: the mod's settings page (see focus_bracket.h, "Settings page"). GUI task only.
 *
 * One of Canon's own menu pages with other texts: layout 0xD0, whose rows are the menu's own (a name, a value, the frame of the selected one),
 * set up and run the way DlgGPS.c does it (E0C342B4, E0C340A0). So Canon's code draws it, colours it, and handles SET and touch.
 * It opens with INFO on top of the menu. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define OPTIONS __atomic_load_n(&focus_bracket_state.options, __ATOMIC_ACQUIRE)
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
#define ROW_FRAME 0x30c0900u         /* properties of a row, as the layout gives them to its rows with a value */
#define ROW_LEFT 0x30c0d00u
#define ROW_RIGHT 0x30c0e00u
#define ROW_VALUE_LEFT 0x30c0f00u
#define ROW_NAME_FONT 0x30c1200u
#define ROW_VALUE_FONT 0x30c1300u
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
#define ROW_TOP 76u                  /* eight rows between the title's line (y 70, 71) and the MENU button (y 405) */
#define ROW_HEIGHT 41u
#define CALL(address) ((uint32_t (*)(void))(address))()
#define WINDOW_ITEM(address, item, value) ((void (*)(uint32_t, uint32_t, uint32_t))(address))(page, item, value)

enum { LINE_RATE_BUTTON, LINE_TRASH, LINE_ICON, LINE_ISO, LINE_LONG, LINE_FORMAT, LINE_FLASH, LINE_RATE, LINE_ZEBRA, LINES };
static const char labels[LINES][24] DATA = {"RATE button", "Trash button", "Subject icon", "ISO dial to Auto", "Elec. shutter 30 s",
                                            "Format keeps mod", "Flash with ES", "Low-speed rate", "Zebras"};
static const char jobs[FB_JOBS][20] DATA = {"Subject to detect", "Zebras", "Off", "Focus bracketing", "Shutter mode", "Mech. / Electronic",
                                            "Expo. simulation"};
static const char on_off[2][8] DATA = {"Enable", "Disable"};
static const char title[] DATA = "R5 mod settings, v36"; /* the build number; tools/make_share.py refuses any other */
/* The layout has six rows with a value (0x0A to 0x0F) and six empty ones (4 to 9); two of those are made like the others. */
#define ROWS 8u /* on the screen; with more lines than that the page scrolls */
static const uint16_t rows[ROWS] DATA = {0x0au, 0x0bu, 0x0cu, 0x0du, 0x0eu, 0x0fu, 0x04u, 0x05u};
static const struct { uint32_t item, kind, group; } targets[ROWS + 1u] DATA = {
    {0x0au, TOUCH_ROW, 0u}, {0x0bu, TOUCH_ROW, 0u}, {0x0cu, TOUCH_ROW, 0u}, {0x0du, TOUCH_ROW, 0u}, {0x0eu, TOUCH_ROW, 0u},
    {0x0fu, TOUCH_ROW, 0u}, {0x04u, TOUCH_ROW, 0u}, {0x05u, TOUCH_ROW, 0u}, {ITEM_TOUCH, TOUCH_BUTTON, 1u}};
static uint32_t page; /* Canon's window, 0: not open */
static uint32_t top;  /* the line in the first row */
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

CODE static uint32_t line_of(uint32_t item) /* LINES: not a row */
{
    for (uint32_t i = 0u; i < ROWS; ++i)
        if (rows[i] == item)
            return top + i;
    return LINES;
}

CODE static uint32_t selected(void)
{
    uint16_t item = 0u;
    ((void (*)(uint32_t, uint16_t *))FM_GET_FOCUS)(page, &item);
    return line_of(item);
}

CODE static void fill(void) /* the names of a rate and a look start with "Low speed " and "Zebra " */
{
    uint32_t options = OPTIONS;
    for (uint32_t i = top; i < top + ROWS; ++i) {
        text(rows[i - top], ROW_NAME, labels[i]);
        text(rows[i - top], ROW_VALUE, i == LINE_RATE_BUTTON ? jobs[fb_rate_job(options)] : i == LINE_TRASH ? jobs[FB_JOB_FIELD(options, FB_TRASH_SHIFT)]
                                 : i == LINE_FLASH ? on_off[!FB_FLASH_FIELD(options)] : i == LINE_RATE ? focus_bracket_rate_name() + 10 : i == LINE_ZEBRA ? focus_zebra_name() + 6 : on_off[options >> (i - LINE_ICON) & 1u]);
    }
}

CODE static void lay_out(void)
{
    ((void (*)(uint32_t, uint32_t))FM_BACKGROUND)(page, FM_SCHEME);
    WINDOW_ITEM(FM_TITLE_COLOUR, ITEM_TITLE, FM_SCHEME);
    WINDOW_ITEM(FM_LINE_COLOUR, ITEM_LINE, FM_SCHEME);
    text(ITEM_TITLE, ROW_NAME, title);
    for (uint32_t item = 0x06u; item <= 0x09u; ++item)
        WINDOW_ITEM(FM_VISIBLE, item, 0u);
    ((void (*)(uint32_t, const uint16_t *, uint32_t, uint32_t))FM_ROW_COLOURS)(page, rows, ROWS, FM_SCHEME);
    for (uint32_t i = 0u; i < ROWS; ++i) {
        uint32_t row = rows[i];
        set(row, ROW_FRAME, 4u);
        set(row, ROW_LEFT, 50u);
        set(row, ROW_RIGHT, 4u);
        set(row, ROW_VALUE_LEFT, 360u);
        set(row, ROW_NAME_FONT, 38u);
        set(row, ROW_VALUE_FONT, 38u);
        ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FM_POSITION)(page, 0u, ROW_TOP + ROW_HEIGHT * i, row);
        ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t))FM_SIZE)(page, 720u, ROW_HEIGHT, row);
        WINDOW_ITEM(FM_VISIBLE, row, 1u);
    }
    top = 0u;
    fill();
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
    ((void (*)(uint32_t, uint32_t))FM_FOCUS)(page, rows[0]);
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
    if (line == LINE_ZEBRA) {
        focus_zebra_choose(back);
        return;
    }
    if (line <= LINE_TRASH) {
        uint32_t shift = line == LINE_TRASH ? FB_TRASH_SHIFT : FB_RATE_SHIFT;
        options = (options & ~(7u << shift)) | fb_step(FB_JOB_FIELD(options, shift), FB_JOBS - 1u, back) << shift;
    } else if (line == LINE_FLASH)
        options = (options & ~(31u << FB_FLASH_SHIFT)) | fb_step(FB_FLASH_FIELD(options), FB_FLASH_LAST, back) << FB_FLASH_SHIFT;
    else
        options ^= 1u << (line - LINE_ICON);
    __atomic_store_n(&focus_bracket_state.options, options, __ATOMIC_RELEASE);
}

CODE static void press(uint32_t row) /* SET or a tap on a row; Canon draws afterwards */
{
    change(line_of(row), 0u);
    fill();
}

CODE static void move(uint32_t back)
{
    uint32_t line = fb_step(selected(), LINES - 1u, back);
    if (line < top)
        top = line;
    else if (line >= top + ROWS)
        top = line - ROWS + 1u;
    ((void (*)(uint32_t, uint32_t))FM_FOCUS)(page, rows[line - top]);
}

CODE static void leave(void)
{
    uint32_t window = page;
    page = 0u;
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
    switch (event) {
    case 0x804u: /* the window system ends */
        page = 0u;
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
        hold();
        leave();
        draw();
        return 0u;
    case 0x80eu: case 0x815u: case 0x81du: case 0x81fu: case 0x821u: case 0x826u: /* up: controller, dials */
        back = 1u;
        /* fall through */
    case 0x810u: case 0x817u: case 0x81cu: case 0x81eu: case 0x820u: case 0x82au: /* down */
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

/* INFO on a page of the main menu. 1: used, on the line "Firmware". */
CODE uint32_t focus_menu_info(uint32_t window)
{
    uint16_t item = 0u;
    ((void (*)(uint32_t, uint16_t *))FM_GET_FOCUS)(window, &item);
    if (page || ((uint32_t (*)(uint32_t))FM_FUNCTION)(item) != FM_FIRMWARE)
        return 0u;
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
    return 1u;
}
