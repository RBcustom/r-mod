#ifndef R5_CROP_RATIO_H
#define R5_CROP_RATIO_H
#include <stdint.h>
#include "geometry.h"
/* Opt-in --crop-ratio camera: the ratio of the XPan crop, chosen in the camera.
 *
 * WHAT CHANGES. The crop keeps the sensor's full width (8192) and its centre; only the height changes. A height is a
 * multiple of 16 from 2048 (4.00:1) to 4592 (1.78:1). 16 keeps every derived number whole: the encoder's 8-row strips,
 * Canon's quarter-size copy, a top that is 4 modulo 8 as in Canon's own crops, and an even live view and review band.
 * 4608 is Canon's own 16:9. Everything derived from a height is in one struct crop_geometry, made before it is used:
 * the JPEG encoder's record, the two ROI records, the preview encoder's record, the live view rows, the review band and
 * the label. The crop's hooks take their numbers from crop_ratio_active().
 *
 * ONE SWITCH. The hooks run at different moments of a photo (develop, encode, preview, file), so a photo must never see
 * two heights: the encoder would read rows the crop never filled. change() therefore changes one pointer, and only
 * while Canon has no photo in work. Its job state [0xA0D4] | [0xA0D8] (combo_capture.h) is nonzero from a photo's
 * CreateJob until its file is written, for a burst until the last one. The reads and the store run with interrupts off,
 * so no task of this core comes between them. The other core still could, within those few instructions; a photo's hooks
 * read the numbers only later, when it is developed, so it sees the new height everywhere. A refused change changes
 * nothing. Two slots take turns, so a record handed
 * out just before a change keeps its numbers until the change after it.
 *
 * KEY. The Quick Control screen with live view is DlgLiveViewUnavi, event handler E0B44620 (handle, ?, event r2, ...).
 * Its state is at 0x359B8: +8 the dialog, +12 the selected item, +40 nonzero while the screen fades. On the aspect item
 * (52) Canon does nothing with INFO (event 0x1000000E: E061DC98(52, 1) is 0). The hook at the handler's entry only looks
 * at the event; every event goes on to Canon unchanged. One INFO press takes the next preset, if 16:9 (XPan) is the
 * selected aspect.
 *
 * PRESETS. Five, each a height and a name of up to 8 letters. The menu (crop_menu.h) changes the one in use, the worker
 * keeps them on the card (crop_store.h). Until the worker has looked at the card, once after the start, the ratio is
 * 2.71:1 and every change is refused, so a choice can never mix with presets that are still to come. After that only
 * Canon's GUI task changes them; the worker copies them under the same lock.
 *
 * LABEL. Canon's string getter already serves the mod's text for that item (q_label.c). Canon draws a label again only
 * when its string id differs from the one it keeps at 0x3C260 (E061E998), and the id stays 271. So the step clears that
 * word, only if it holds 271, and calls Canon's refresh of this screen, E0B451F6(1), as the handler itself does after a
 * key. Canon then draws the label and stores the id again (E061EA0C).
 *
 * BUTTONS. The same screen shows the XPan picture (crop_icon.h) twice: on the aspect item at the side (E0618B00) and in
 * the row of options (E061B2E6). Each is drawn again only when its state (normal, selected, ...) differs from the one
 * kept for it. The step sets that word to Canon's own "hidden" for these two, so the refresh draws them and stores the
 * real state again. Setting a picture always invalidates its place on the screen, also with the same picture number
 * (E07B1B9C). The info screen without live view (E0B2A59C) keeps the state it drew the item with too. It is on the
 * screen from the start, before the presets are read from the card, so change() itself makes all three forget: the next
 * refresh of the screen draws the button again (seen on the camera, 20 December 2026: "XPan" stayed).
 *
 * SWITCH. With --focus-bracket the crop has a line in that mod's settings page and is off unless chosen there. Off is one more geometry, Canon's own
 * 16:9 with 4608 rows: the hooks then hand Canon its own numbers, texts and picture. Photos already taken keep their bars, playback reads the height
 * from the file. The presets stay as they are. The worker applies the choice, when Canon has no photo in work. */
#if defined(R5_FOCUS_BRACKET) && R5_FOCUS_BRACKET
#define CROP_RATIO_SWITCH 1
#else
#define CROP_RATIO_SWITCH 0
#endif
#define CROP_RATIO_MIN_HEIGHT 2048u
#define CROP_RATIO_MAX_HEIGHT 4592u
#define CROP_RATIO_STEP 16u
#define CROP_RATIO_ROWS 12u
#define CROP_RATIO_NAME_BYTES 10u /* 8 letters, then zeros */
#define CROP_RATIO_NAME_LETTERS 8u
#define CROP_RATIO_LABEL_BYTES 16u /* a name, " 2.71:1" and the end */
#define CROP_RATIO_PRESETS 5u

#define CROP_RATIO_EVENT_INFO UINT32_C(0x1000000e)
#define CROP_RATIO_DIALOG UINT32_C(0x000359c0)
#define CROP_RATIO_ITEM UINT32_C(0x000359c4)
#define CROP_RATIO_FADE UINT32_C(0x000359e0)
#define CROP_RATIO_ITEM_ASPECT 52u
#define CROP_RATIO_LABEL_ID UINT32_C(0x0003c260)
#define CROP_RATIO_STRING_ID 271u
#define CROP_RATIO_REFRESH UINT32_C(0xe0b451f7)
#define CROP_RATIO_SIDE_ITEMS UINT32_C(0x00191d5c)  /* 2 columns of 6: the item, a size */
#define CROP_RATIO_SIDE_STATES UINT32_C(0x0003c424) /* the state each was last drawn with */
#define CROP_RATIO_OPTIONS UINT32_C(0x00192070)     /* 9: the option's value, its icon, the state it was last drawn with */
#define CROP_RATIO_INFO_STATE UINT32_C(0x00022364)  /* the colour the info screen last drew the aspect item with */
#define CROP_RATIO_HIDDEN 6u                        /* Canon's state of a button that is not shown */
#define CROP_RATIO_GUI_OWNER UINT32_C(0x000171dc) /* gui_crop.c */
#define CROP_RATIO_GUI_ASPECT 0x18c0u             /* xpan_review_gate.h, a byte */
#define CROP_RATIO_GUI_WIDTH 0x22b4u
#define CROP_RATIO_GUI_HEIGHT 0x22b8u
/* Canon's busy words (shutter_count.h): capture job main and sub bits, RecState, GUI develop state. */
#define CROP_RATIO_JOB_MAIN UINT32_C(0x0000a0d4)
#define CROP_RATIO_JOB_SUB UINT32_C(0x0000a0d8)
#define CROP_RATIO_REC_STATE UINT32_C(0x00016dd4)
#define CROP_RATIO_DEVELOP UINT32_C(0x00017454)

struct crop_geometry {
    uint32_t height;
    uint32_t jpeg[20], roi_a[12], roi_b[12]; /* jpeg_crop.c */
    uint32_t preview[10];                    /* preview_fix.c */
    uint32_t rows[CROP_RATIO_ROWS][12];      /* live view; not used for XPan's own height */
};
struct crop_preset {
    uint16_t height;
    char name[CROP_RATIO_NAME_BYTES]; /* "": shown as Crop */
};
struct crop_settings {
    uint32_t selected;
    struct crop_preset preset[CROP_RATIO_PRESETS];
};
#define CROP_SETTINGS_WORDS 16u
_Static_assert(sizeof(struct crop_settings) == 4u * CROP_SETTINGS_WORDS, "stored as words");
extern const struct crop_settings crop_ratio_defaults;

const struct crop_geometry *crop_ratio_active(void);
const uint32_t *crop_ratio_row(uint32_t index); /* the bars of live view: ours */
const uint32_t *crop_ratio_original(uint32_t index); /* and Canon's 16:9 */ /* the active projected live view row of a frame row case */
uint32_t crop_ratio_height_ok(uint32_t height);
/* GUI task only. 1: done. 0: nothing changed, because Canon is busy, the presets are not there yet, or (edit) the
 * height is not one of the heights. */
uint32_t crop_ratio_next(void);                               /* use the next preset */
uint32_t crop_ratio_edit(uint32_t height, const char *name); /* the preset in use; height 0 keeps its height */
/* Why a change is refused now: 1 the presets are not read yet, 2 recording, 3 a photo in work, 4 a photo being
 * processed in the camera, 5 none of these (another task was in the settings). */
uint32_t crop_ratio_why(void);
uint32_t crop_ratio_selected(void);
const char *crop_ratio_label(void); /* "XPan 2.71:1", of the preset in use; valid until the next call */
/* Worker task. start: once, with the presets of a valid file or the defaults. 0: try again. */
uint32_t crop_ratio_settings_ok(const struct crop_settings *s);
uint32_t crop_ratio_start(const struct crop_settings *s);
uint32_t crop_ratio_settings(struct crop_settings *to); /* a copy; 0: try again */
void crop_ratio_use(uint32_t on);  /* every tick; does nothing when it is so already */
uint32_t crop_ratio_off(void);     /* any task. 1: 16:9 is Canon's own */
uint32_t crop_ratio_divide(uint32_t n, uint32_t d);
/* The automatic review may draw after the file is written. xpan_authority.c marks the height when a photo is developed,
 * while it is still in work; review_crop.c draws the newest photo's band from it. */
void crop_ratio_mark_shot(void);
uint32_t crop_ratio_shot_height(void);
void crop_ratio_key(uint32_t event); /* crop_ratio_hook.S, GUI task */
void crop_ratio_entry(void);
#endif
