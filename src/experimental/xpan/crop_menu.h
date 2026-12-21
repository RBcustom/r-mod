#ifndef R5_CROP_MENU_H
#define R5_CROP_MENU_H
/* Opt-in --crop-ratio camera: the presets in the menu. INFO takes the next one, the trash button edits the one in use.
 *
 * WHERE. The menu page Cropping/aspect ratio (DlgMnCropAspect.c, callback E0BC6284 (event, ...), dialog handle at
 * 0x37250, nonzero 0x37254 while it swallows keys). Its XPan row is focus id 25. The page does nothing with INFO
 * (event 0x1000000E) and the trash button (0x10000014). On that row INFO takes the next preset, as in the Quick Control
 * screen, and the trash button opens Canon's own on-screen keyboard, E09AE492(type).
 *
 * NOTHING IS STORED BY CANON. A keyboard type says which setting the text belongs to. Type 17 belongs to none: it has
 * digits and ':' '.' '/' '-' on one page, room for 20 characters, no starting text, no check and no question, and
 * Canon's store function E09B1096(17, text) only writes a line to its debug log (E09B11C8 -> E09B17B8). No Canon code
 * opens type 17. The hook at that function copies the text, which Canon frees right after, and lets Canon go on.
 *
 * THEN. When the page is on top again (event 0x800) the text is read: a ratio, a name, or a ratio and a name ("21:9
 * Cinema"). The ratio is X and Y, each up to 4 digits and 3 used decimals, with ':' '/' '-' or 'x' between, or a single
 * number for X:1. The height is 8192 * Y / X to the nearest multiple of 16. The name starts with a letter; its first 8
 * characters are used. A ratio alone clears the name, a name alone keeps the ratio. crop_ratio_edit takes it only if the
 * height is one of the heights and Canon has no photo in work. Otherwise the preset stays, and the page's text line says
 * why, once: the range, the reason Canon is busy as a number (crop_ratio_why), or that nothing was typed. If the page is
 * on top before the text arrives, the text is used when it arrives.
 *
 * TEXT LINE. Canon fills it with string 271 at a focus change (E0BC5E6E, text widget 9) through its string getter,
 * which the Q label's hook already owns (q_label_hooks.S). That one request gets the mod's text. Filling the line does
 * not draw it: Canon does that after its own events with E07C8328(dialog), and so does the mod after INFO.
 *
 * PICTURE. The row's picture shows the ratio too (crop_icon.h). Canon sets it when the page is built (E0BC5FDE(index));
 * the mod calls that for this row after a change, so it is drawn again. */
#define CROP_MENU_PAGE 0x00037250
#define CROP_MENU_CALLBACK_RESUME 0xe0bc628d
#define CROP_MENU_STORE_RESUME 0xe09b10a1
#define CROP_MENU_EVENT_INFO 0x1000000e
#define CROP_MENU_EVENT_TRASH 0x10000014
#define CROP_MENU_EVENT_TOP 0x800
#define CROP_MENU_CONSUMED 101 /* the callback's own "done" */
#ifndef __ASSEMBLER__
#include <stdint.h>
#define CROP_MENU_SWALLOWS UINT32_C(0x00037254)
#define CROP_MENU_ROW 25u
#define CROP_MENU_KEYBOARD 17u
#define CROP_MENU_TEXT_BYTES 21u
#define CROP_MENU_LINE_BYTES 32u
#define CROP_MENU_OPEN UINT32_C(0xe09ae493)
#define CROP_MENU_DIALOG UINT32_C(0xe0749023) /* dialog of a handle */
#define CROP_MENU_FOCUS UINT32_C(0xe07ca8b7)  /* (dialog, uint16_t *id) */
#define CROP_MENU_SHOW UINT32_C(0xe0bc5e6f)   /* (focus id): fills the text line */
#define CROP_MENU_ICON UINT32_C(0xe0bc5fdf)   /* (row index): its pictures again */
#define CROP_MENU_ROW_INDEX 4u                /* of the XPan row, focus id 25 */
#define CROP_MENU_DRAW UINT32_C(0xe07c8329)   /* (dialog): draws it; nothing for 0 */
#define CROP_MENU_SHOW_RETURN UINT32_C(0xe0bc5e99)
#define CROP_MENU_WIDGET 9u
#define CROP_MENU_WIDGET_KIND UINT32_C(0x010c0900)

/* 1 when it can be used: *height is 0 for a name alone, *name is inside text ("" for none) */
uint32_t crop_menu_parse(const char *text, uint32_t *height, const char **name);
uint32_t crop_menu_event(uint32_t event);                  /* 1: the mod used the event */
void crop_menu_store(uint32_t type, const char *text);     /* before Canon's store function */
const char *crop_menu_text(uint32_t sp);                   /* sp at the string getter's entry; 0: not our line */
void crop_menu_page_entry(void), crop_menu_store_entry(void);
#endif
#endif
