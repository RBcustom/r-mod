#ifndef R5_FOCUS_BRACKET_H
#define R5_FOCUS_BRACKET_H
#include <stdint.h>
/* Opt-in --focus-bracket mechanical: Canon's in-camera focus bracketing with the shutter mode and drive mode the user
 * chose, so a flash can fire.
 *
 * Stock 2.2.1 forces the electronic shutter and single shooting while focus bracketing is on, greys both settings out, and
 * runs release sequence 0x41 (LvFocusShift), whose step lists have no mechanical exposure. Its hooks change that
 * and add a frame rate for Low-speed continuous:
 *
 *  Settings (Canon's settings store; every module gets its values from there):
 *  E03CD1EC shutter rule  leave out "bracketing: electronic". The user's own choice stays, also when bracketing is switched
 *                         on; a value Canon had put aside comes back by Canon's own code just before.
 *  E03AE882 drive rule    the same for "bracketing: single shooting" (drive modes 4, 5 and 0x12).
 *  E03E4FCA firing rule   leave out "bracketing: flash off" (not in bulb). The electronic shutter still turns it off.
 *  Menus:
 *  E0B19B3C menu line     do not run the condition "off because of focus bracketing" for the Shutter mode line (0x118).
 *  E07A48DA drive list    do not refuse drive modes 4, 5 and 0x12 because of bracketing.
 *  Shooting:
 *  E077176E lock          where Canon's chooser (E077139A) is about to pick the focus-moving sequence (special release 0x19),
 *                         and not in bulb, go on as without bracketing: Canon then picks mechanical, first curtain or
 *                         electronic by the user's setting (ctx+0x5CC). Its chooser runs any drive mode as single here.
 *  E0C9CEB6 row           for 0x41 with a non-electronic mode (not bulb), serve the merged step lists (focus-bracket-lists.h,
 *                         built from the user's ROM by tools/focus_bracket.py). Canon's tables are not touched.
 *                         Between two frames live view restarts while the lens moves to its next position.
 *  E0C9C210 params        same case: the timing block of sequence 3, Canon's low-speed continuous (3 frames/s). Its step lists
 *                         are LvNormal's; LvNormal's own block is for single photos and holds a burst to 1 frame/s. The frame
 *                         rate alone comes from sequence 2 (High-speed) or 1 (High-speed +) for those drive modes. It is an
 *                         upper limit, 12 frames/s or less: every step still waits for the steps before it.
 *  E0C98E34 flash         during such a burst report "strobo busy" (Canon's own state, wait bit 0x40) while an external
 *                         flash that was charged at the start of the burst is not charged (EfStatus.fExtChargeOK).
 *  E0C7D6C0 loop          make the wait before the next frame include bit 0x40.
 *  E0C7DC86 next frame?   with 999 shots chosen, a stack lasts as long as the shutter button is held: once it is let go, end where Canon
 *                         ends a stack whose lens cannot go further, by the same way. A stack started without the button held (a
 *                         tap, the self-timer, an app) runs on as stock, until the button is pressed and let go. Any shutter mode.
 *
 *  Frame rate of Low-speed continuous (drive mode 5 only, with and without bracketing):
 *  E0B44628 Q screen key  on the drive mode item INFO takes the next rate: Canon's own, 1 to 12, 15. Canon uses INFO there
 *                         only for the self-timer. Its handler then runs as for every key.
 *  E0B9622E info screen   the same key on the drive mode screen that opens from the info-only display (DlgShootOlcDrive).
 *  E0B5D238 text getter   Low-speed's name shows the rate. So does the title "Drive mode", which Canon shows there instead
 *                         of the name until the dial is turned.
 *  E0771662 drive in use  for more than 3 frames/s Canon's chooser gets High-speed + for Low-speed, and picks its own
 *                         sequence for that; not while Canon itself allows only Low-speed (E07D6928, property 0x8004006A).
 *  E0C9C210 params        (above) a block whose rate is higher gets the chosen rate instead. It only ever lowers a block's
 *                         rate. focus_store.c keeps the choice on the SD card.
 *
 *  Zebras (focus_zebra.c). Canon's display hardware draws them on the live image; its firmware asks for that in movies only:
 *  E08198A6 setting       for photos, with a look chosen, go on as in movies with the zebras on. Pattern and levels stay the
 *                         ones of Canon's Zebra menu. Recorded pictures are not touched.
 *  E01BDBA2 stripes       the chosen look's width instead of Canon's 2, in photos and movies.
 *  E01BDC16 colour        the chosen look's colour instead of Canon's black.
 *  E0B44628, E0B5D238     (above) INFO on the metering item of the Q screen steps through the looks; the title shows it.
 *
 *  Long exposures with the electronic shutter (focus_long.c). Canon's timing code (E084F192) takes 30 s to 1/8000; only the
 *  settings stop at 0.5 s:
 *  E038ABF4 slowest Tv    leave out that limit in every shooting mode; the mechanical shutter's 30 s stays. Bulb is as stock
 *                         (first curtain).
 *  E0C8D55C release type  Canon's table has electronic rows for 1 s and longer in single shooting and with the self-timer only.
 *                         Other drive modes get the single row; the table would give them LvNormal, the non-electronic lists.
 *
 *  Format card (focus_format.c): a real format would take the mod and the boot markers off the card.
 *  E0C113C2 format job    for the SD card with AUTOEXEC.BIN on it and without "Low level format", start Canon's job of
 *                         "Erase images > All images on card". Protected photos and files that are not photos stay. The
 *                         CFexpress card, a low level format, any other SD card and a format by app or USB are as stock.
 *
 *  Shortcuts (focus_keys.c):
 *  E060086A live view     the erase and RATE buttons, which Canon ignores there, do the job chosen on the settings page. Without a
 *  E0AAB154 info display  choice: erase takes the next subject to detect, RATE the next shutter mode. Not while a movie is recorded; the jobs that
 *                         set a line of Canon's photo menu only where that line is not grey (E0B19B0E). Both are where the handler starts to sort its events, after Canon's own checks for being busy.
 *                         Playback, menus and the pages that use the button themselves get it before these two.
 *  E0628472 live view     an icon for the subject, in the item Canon keeps for the "R" of a dual fisheye lens. Shown and hidden
 *                         together with the ISO value (INFO button). With such a lens Canon's "R" stays and there is no icon.
 *  E062DBD0 live view     an icon for the mechanical shutter and one for electronic 1st curtain, in the item where Canon shows "ES",
 *                         at the times Canon would show that one. Not in movies, where other symbols use the place (focus_shutter.c).
 *  E026AD98 any task      where a picture's drawing is looked up: our two, under numbers this firmware never uses.
 *  E038AA00 ISO dial      a dial that sets ISO directly goes below the lowest ISO to Auto. Canon does that too, but not after the
 *                         dial was turned while metering. Stock in movies and during AE lock.
 *
 *  Settings page (focus_menu.c): the two buttons' jobs, switches for the shortcuts, the long exposures and Format card,
 *  and the choices of INFO.
 *  E09F33EC menu page     INFO on the line "Firmware" opens it. Canon does nothing with INFO on that line. Switched off means Canon's own
 *                         behaviour at that hook; only focus_long_key stays, for an exposure that was set before.
 *
 *  Flash with the electronic shutter (focus_flash.c), for manual flash in P, Tv, Av, M and Fv; off unless chosen on the settings page. The sensor is
 *  read line by line in 16.9 ms (E084EFE6), so all lines are open together only in exposures longer than that. Canon's electronic step
 *  lists hold every flash step except the pre-flash, and the flash fires at a time that software chooses.
 *  E03E4FCA firing rule   (above) the electronic shutter is no reason to turn the flash off.
 *  E0A78ED0 flash sync    1/50 for the electronic shutter instead of "none"; high-speed sync, if the flash is set to it, at every speed.
 *                         E0959F1A, the exposure calculation, is told that the flash has no high-speed sync, so it keeps 1/50 as the limit,
 *                         and may not choose a faster time itself.
 *  E0BA0D4C flash menu    the row Flash firing is not grey because of focus bracketing (not in bulb).
 *  E0BA0D70 flash menu    the row Flash firing is not grey because of the electronic shutter.
 *  E0BAB794 way of firing a flash in normal sync is told to fire on the timer's signal, Canon's way out when the contact fails.
 *  E0CA92B6 flash ready   tell the flash to burn while all lines of the sensor are open.
 *  E0CA9408 main flash    start the flash to match, and report when its light ends.
 *  E0C8D55C release type  Canon's table has no electronic rows with a flash: look it up as without. Also with the switch off, because the
 *                         table's "nothing found" stops the camera and the flash rule follows the switch a moment later.
 *  E0C9C210 params        (above) at most 8 frames/s with the flash, and a stack waits for the flash as with the other shutters.
 *
 * With the electronic shutter and that switch off a stack is stock: silent and without flash.
 * The settings and menu hooks only leave out a test and write nothing. The key hook clears the Q screen's
 * "text already drawn" word, as crop_ratio.c does, so Canon draws the name again. The shooting hooks run in Canon's PhotoOperator task.
 * The worker task (every 20 ms) only posts Canon's own cross-task events "add/remove ignored wait bits" (E0CA211A /
 * E0CA2126), which end a wait that lasts longer than FB_WAIT_TICKS and neutralise a busy bit this mod left behind.
 * The two shortcuts change Canon settings the way its own menu and dial do. Nothing else here does. The one file it writes holds the choices (focus_store.c).
 */
#define FB_SEQUENCE 0x41u
#define FB_SPECIAL 0x19u        /* E077139A's result for 0x41 */
#define FB_ELECTRONIC 2u        /* ctx+0x5C4 */
#define FB_TIMING 3u            /* sequence whose timing block is used */
#define FB_TIMING_HIGH 2u       /* sequence whose frame rate is used for High-speed */
#define FB_TIMING_HIGHEST 1u    /* the same for High-speed + */
#define FB_TIMING_WORDS 9u
/* Q screen (crop_ratio.h): its dialog, selected item, fade, string id of the name drawn last, refresh; its drive mode */
#define FB_Q_DIALOG 0x000359c0u
#define FB_Q_ITEM 0x000359c4u
#define FB_Q_FADE 0x000359e0u
#define FB_Q_NAME 0x0003c260u
#define FB_Q_REFRESH 0xe0b451f7u
#define FB_Q_DRIVE 0x00192180u
#define FB_Q_ITEM_DRIVE 10u
/* The drive mode screen of the info-only display: its dialog, closing flag, selected line; pointer to the lines' drive modes, count */
#define FB_INFO_DIALOG 0x00036454u
#define FB_INFO_CLOSING 0x00036460u
#define FB_INFO_LINE 0x00036468u
#define FB_INFO_MODES 0x0018c774u
#define FB_INFO_COUNT 0x0018c778u
#define FB_Q_ITEM_METERING 8u
#define FB_TITLE_METERING 0x1039u /* string "Metering mode" */
#define FB_ZEBRAS 7u              /* looks besides "off" */
#define FB_ZEBRA_SENT 0x00010c5cu /* 1 once Canon has sent a zebra setting to the display */
#define FB_ZEBRA_LV_STATE 0x8003007cu /* property number Canon's zebra message handler knows */
#define FB_TITLE 0x1087u          /* string "Drive mode" */
#define FB_RATES 13u            /* how many frame rates INFO offers besides Canon's own */
#define FB_LOW_SPEED 5u         /* drive modes */
#define FB_HIGH_SPEED_PLUS 0x12u
#define FB_CTX_DRIVE 0x14u      /* the user's drive mode; +0x10 is the one in use, single while bracketing */
#define FB_BUSY_BIT 0x40u
#define FB_WAIT_TICKS 3000u     /* worker ticks of 20 ms: at least 60 s */
#define FB_CTX_SLOT UINT32_C(0x0001259c)
#define FB_CTX_MODE 0x5c4u
#define FB_CTX_TV 0xf9cu        /* signed half-word */
#define FB_TV_BULB (-0x2100)
/* state.options, 0 for a mod with everything on: one bit for each switch that is off, in the page's order, then the two buttons' jobs */
#define FB_NO_ICON 1u
#define FB_NO_ISO 2u
#define FB_NO_LONG 4u /* focus_bracket_hooks.S tests this bit */
#define FB_NO_FORMAT 8u
#define FB_TRASH_SHIFT 4u
#define FB_RATE_SHIFT 7u
#define FB_OPTIONS_END (1u << 10)
#define FB_FLASH_SHIFT 11u    /* five bits to the top of the 16 that focus_store.c keeps; focus_bracket_hooks.S tests them */
#define FB_FLASH_LAST 1u
#define FB_FLASH_FIELD(options) ((options) >> FB_FLASH_SHIFT & 31u)
#define FB_FLASH_FPS 8000u    /* thousandths */
#define FB_OPTIONS_NEW FB_OPTIONS_END /* only in the file: RATE counted as above. Builds 20 to 22 counted from "nothing" */
enum { FB_JOB_SUBJECT, FB_JOB_ZEBRA, FB_JOB_NOTHING, FB_JOB_BRACKET, FB_JOB_SHUTTER, FB_JOB_ELECTRONIC, FB_JOB_SIMULATION, FB_JOBS };
#define FB_JOB_FIELD(options, shift) ((options) >> (shift) & 7u) /* trash: the job; RATE: counted from the shutter mode, so 0 is that */
#define FB_FORMAT_PROGRESS 0xe0c11297u /* the format screen's callback */
#define FB_WAIT_SLOT UINT32_C(0x00012594) /* wait-bit module; its ignore mask is at +0x80 */
#define FB_CTX_EXTERNAL 0x264u  /* EfStatus.IsExternalFlash */
#define FB_CTX_CHARGE 0x28cu    /* bit 2: EfStatus.fExtChargeOK */

#define FB_CTX_SHOTS 0xe60u     /* Number of shots */
#define FB_SHOTS_HOLD 999u      /* the menu's highest: as long as the button is held */
#define FB_SWITCH_SLOT UINT32_C(0x000128c8) /* camera control; 1 at +0xE0 while the shutter button is fully pressed (E029AF0A) */
#define FB_SWITCH_SHUTTER 0xe0u

enum { FB_ENTER, FB_AFTER, FB_CONTI, FB_AFTER2, FB_EXIT, FB_CANCEL, FB_PHASES };
struct fb_row { uint32_t first, count, name; }; /* Canon's phase row */

struct focus_bracket_api {
    uint32_t (*bracketing)(void);                              /* E077138A */
    uint32_t (*special)(const uint8_t *ctx, uint32_t mode);    /* E077139A, reads only */
    uint32_t (*firing_mode)(void);                             /* E07726B4, 1: flash firing disabled */
    void (*ignore_add)(uint32_t bits);                         /* E0CA211A, posts */
    void (*ignore_remove)(uint32_t bits);                      /* E0CA2126, posts */
    uint32_t (*low_speed_only)(void);                          /* E07D6928, 1: Canon refuses High-speed; reads only */
    void (*info_name)(uint32_t drive, uint32_t timer);         /* E0B9672C, writes the name on the info-only screen */
    uint32_t (*redraw)(uint32_t dialog);                       /* E07C8328 */
    uint32_t (*lv_state)(void);                                /* E07545F4, reads only */
    void (*zebra_message)(const uint32_t message[3]);          /* E0819A08, posts to the display */
};
extern const struct focus_bracket_api focus_bracket_api;

struct focus_bracket_state {
    uint32_t active; /* this burst uses the merged lists; set at every ENTER */
    uint32_t wait;   /* this burst waits for the flash */
    uint32_t held;   /* 1: busy only because of this mod, 2: Canon says busy too */
    uint32_t clears; /* counts "not held" reports: the worker may not run between two short waits */
    uint32_t seen, waited, ignoring; /* worker only; ignoring: 0 no, 1 posted, 2 seen in Canon's mask */
    uint32_t rate; /* of Low-speed: 0 Canon's own, else index + 1 in the list of rates; GUI task writes it, focus_store.c once */
    uint32_t timing[FB_TIMING_WORDS]; /* every writer stores the same words */
    uint32_t zebra; /* 0 off, else index + 1 in the list of looks; written like rate */
    uint32_t options; /* FB_NO_..., written like rate */
    uint32_t hold;   /* the shutter button was seen pressed during this stack */
};
extern struct focus_bracket_state focus_bracket_state;

static inline uint32_t fb_step(uint32_t value, uint32_t last, uint32_t back) /* the next of 0..last, or the one before, going round */
{
    return back ? (value ? value - 1u : last) : value < last ? value + 1u : 0u;
}

static inline uint32_t fb_rate_job(uint32_t options)
{
    uint32_t job = FB_JOB_FIELD(options, FB_RATE_SHIFT) + FB_JOB_SHUTTER;
    return job < FB_JOBS ? job : job - FB_JOBS;
}

uint32_t focus_bracket_lock(const uint8_t *ctx, uint32_t mode); /* 1: electronic, as stock */
const struct fb_row *focus_bracket_row(uint32_t id, uint32_t phase);  /* 0: Canon's own */
const uint32_t *focus_bracket_params(uint32_t id, uint32_t mode, uint32_t third); /* 0: Canon's own */
const uint32_t *focus_bracket_timing(uint32_t id, uint32_t mode, uint32_t third); /* Canon's E0C9C210, not hooked */
uint32_t focus_bracket_drive(uint32_t drive);     /* the drive mode Canon's chooser gets */
void focus_bracket_info_key(void);                /* INFO on the info-only display's drive mode screen, GUI task */
void focus_bracket_key(void);                     /* INFO on the Q screen, GUI task */
const char *focus_bracket_name(uint32_t string);  /* text for a string id; 0: Canon's */
uint32_t focus_bracket_wait_bits(void);
uint32_t focus_bracket_busy(uint32_t canon);
uint32_t focus_bracket_let_go(void); /* PhotoOperator task, after each frame of a stack; 1: end it */
void focus_bracket_step(void); /* worker, every tick */
const uint32_t *focus_long_key(const uint32_t *key); /* PhotoOperator task */
uint32_t focus_flash_on(void);
int32_t focus_flash_sync(uint32_t caller);
void focus_flash_ready(const uint8_t *shot, uint32_t *message);
uint32_t focus_flash_way(uint32_t failed);
void focus_flash_time(uint8_t *shot, uint64_t when[2]);
void focus_flash_refresh(void); /* GUI task */
void focus_format(uint32_t card, uint32_t low_level); /* GUI task */
void focus_subject_key(uint32_t event, uint32_t window); /* GUI task; window: live view's, or 0 */
uint32_t focus_subject_icon(uint32_t window, uint32_t force); /* GUI task; 0: go on with Canon's own */
uint32_t focus_shutter_icon(uint32_t window, uint32_t shutter); /* GUI task; 1: show the item */
uint32_t focus_picture(uint32_t picture); /* address of its drawing; 0: Canon's own */
uint32_t focus_iso_auto(const int32_t *step, uint8_t *ctx, uint32_t movie);
uint32_t focus_zebra_setting(uint32_t *setting, uint32_t movie);
uint32_t focus_zebra_look(void); /* Y, Cb, Cr, width; 0: Canon's own */
const char *focus_zebra_name(void);
void focus_zebra_choose(uint32_t back);      /* GUI task: the next look, or the one before */
const char *focus_bracket_rate_name(void);
void focus_bracket_rate_step(uint32_t back); /* GUI task */
uint32_t focus_menu_info(uint32_t window);   /* GUI task; 1: used */
void focus_zebra_step(void);   /* worker, every tick */
void focus_store_step(void);   /* worker, every tick */
extern const struct crop_store_api focus_store_api;
#endif
