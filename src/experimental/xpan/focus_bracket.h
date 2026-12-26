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
 *  A to B (focus_far.c, focus_keys.c), off unless chosen: while focus bracketing is on, RATE marks point A, where the lens is now, and the subject's
 *                         icon becomes Canon's one for focus bracketing. A stack then runs from where the lens is (B) to A and ends by the way of
 *                         E0C7DC86 above. The worker asks the lens for its focus position with Canon's E0A2D860, so a lens that does not
 *                         answer cannot stop the shooting.
 *  E0A2D0EA lens count    after each One-Shot AF Canon starts the count of the lens anew. While A is marked, what it was is added up first.
 *  E0C7DA28 shots         Canon's own number of shots stays. Unless it is 999, such a stack takes that many photos, evenly from B to A.
 *  E09BB716 step          with 999 shots the size of Canon's step stays, else it is an equal part of the way from B to A, at least 1. Worked out once,
 *                         before the first photo. Towards A, and the last one lands on A.
 *  E0AB8012 first move    "Start before focus", off unless chosen: before the first photo Canon moves the lens by nothing and waits for it. Now by
 *                         that many of the user's steps, nearer (through E09BB716). Not from A to B. The number of shots stays.
 *  Past 30 s (focus_bulb.c); off unless chosen: in M the dial of the shutter speed goes on after 30 s. The exposure is Canon's alone.
 *  E038A12A next speed    in M at 30 s, clicks to a slower one are counted. The GUI task then sets Canon's own Bulb timer, as Canon's menu does,
 *                         60 to 900 s, and the mode B, as Canon's screens for the mode do. Back below 60 s it sets M again.
 *  E06D5B8E dial          (what, dial): in B the dial that had the shutter speed in M counts clicks as well; Canon would give it the aperture.
 *  E062C4C0 its text      with the timer on the seconds are drawn where BULB would be.
 *
 *  Time per photo         E0C9C210 (above): a stack gets the chosen time as its frame rate, in any shutter mode.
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
 *  1/16000 with the electronic shutter, for Tv and M; off unless chosen on the settings page. Canon's screen texts, EXIF and sensor
 *  settings know the value; its limits stop at 1/8000:
 *  E038AC70 fastest Tv    1/16000 instead of 1/8000 where the user's own range goes to 1/8000 (focus_long.c). Stock in movies and with the other
 *                         shutters.
 *  E03AEE82 limit         Canon leaves out the upper limit in some cases with a flash. Never above 1/8000, so a change of the shutter mode always
 *                         brings a faster time back.
 *  E084EDE0, E084F120, E084F276  sensor timing: accept up to 1/16000. With the switch off nothing asks for it.
 *  E080C096, E080C308     dark current of the live image: it stops the camera above 1/8000. Calculate with 1/8000 there.
 *
 *  Zone AF (focus_zone.c), in the user's own size, Canon's 9 x 9 unless chosen on the settings page. Faces and eyes are looked for in the zone as before.
 *  E05F7898 zone record   the record for "Zone AF" is replaced by one with another number of points and the frame to match. Large Zone is as stock.
 *  E06D2170 to the autofocus  live view's message is complete and about to go. Counts for the settings page. With "Zone AF on eye" (off unless chosen)
 *                         the mask has only its middle point, and an eye inside the frame moves the middle of the zone, as sent, to the point next
 *                         to that eye. The autofocus places the mask by that middle (E0716AC4). The frame on the screen stays where it is.
 *  E019CCDC focus point shown  the autofocus measures the mask from its first point to its last, so one point is a grid of 1 x 1; the screen draws it in
 *                         the first place of the zone's grid. Adds the way from there to where the autofocus says it is.
 *
 *  Eye sensor (focus_sensor.c), no hook: the worker raises the two limits at which the viewfinder sensor reacts, in the sensor's registers and in
 *  Canon's table in RAM (4A54), half a second after Canon has started it. The factory adjustment (property 0100000F) and its copy are never written.
 *  "Canon" writes nothing. The settings page shows the reading and the limit.
 *
 *  Format card (focus_format.c): a real format would take the mod and the boot markers off the card.
 *  E0C113C2 format job    for the SD card with AUTOEXEC.BIN on it and without "Low level format", start Canon's job of
 *                         "Erase images > All images on card". Protected photos and files that are not photos stay. The
 *                         CFexpress card, a low level format, any other SD card and a format by app or USB are as stock.
 *
 *  Shortcuts (focus_keys.c):
 *  E060086A live view     the erase and RATE buttons, which Canon ignores there, do the job chosen on the settings page. Without a
 *  E0AAB154 info display  choice: erase takes the next subject to detect, RATE the next shutter mode. Not while a movie is recorded. A button that
 *                         also has a job for a long press waits: let go within half a second it does the short job, else the long one while it is
 *                         still held. For that the worker sends the button's "let go" as Canon's own key code does (E04A787A); the handler ignores
 *                         the real one, as it ignores every "let go" without a press. Canon's own functions are started
 *                         with Canon's E0B16410, which makes its usual tests; nothing of the user's Customize buttons is read or written. The jobs that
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
 *  Settings page (focus_menu.c): the jobs of the four presses, switches for the shortcuts, the long exposures and Format card,
 *  and the choices of INFO. The job of a press is picked from a grid of Canon's pictures on the same page.
 *  E09F33EC menu page     INFO on the line "Firmware" opens it. Canon does nothing with INFO on that line. Switched off means Canon's own
 *                         behaviour at that hook; only focus_long_key stays, for an exposure that was set before.
 *
 *  E0B16DA2 menu opens    a button's job opens the page too: it starts Canon's "Menu display", and when that menu is there the page opens on top of it.
 *
 *  Flash with the electronic shutter (focus_flash.c), for manual flash in P, Tv, Av, M and Fv; off unless chosen on the settings page. The sensor is
 *  read line by line in 16.9 ms (E084EFE6), so all lines are open together only in exposures longer than that. Canon's electronic step
 *  lists hold every flash step except the pre-flash, and the flash fires at a time that software chooses.
 *  E03E4FCA firing rule   (above) neither the electronic shutter nor the IBIS High-resolution shot, which always uses it, is a reason to turn
 *                         the flash off. That shot's step lists fire the flash in each of its nine frames.
 *  E0C9CEB6 row           (above) that shot waits for the flash between its frames, as a stack does.
 *  E0A78ED0 flash sync    1/50 for the electronic shutter instead of "none"; high-speed sync, if the flash is set to it, at every speed.
 *                         E0959F1A, the exposure calculation, is told that the flash has no high-speed sync, so it keeps 1/50 as the limit,
 *                         and may not choose a faster time itself.
 *  E0BA0D4C flash menu    the row Flash firing is not grey because of focus bracketing (not in bulb).
 *  E0BA0D70 flash menu    the row Flash firing is not grey because of the electronic shutter.
 *  E0BAB794 way of firing a flash in normal sync is told to fire on the timer's signal, Canon's way out when the contact fails.
 *  E0BAB740 its orders    only with "Enable for X2T": a flash that knows Canon's newer orders (C4) gets the older ones (B4) for that shot. Only
 *                         those can say "on the signal" (0D, 2D); the newer ones say "normal", and a Godox X2T then waits for the contact.
 *  E0CA92B6 flash ready   tell the flash to burn while all lines of the sensor are open.
 *  E0CA9408 main flash    start the flash to match, and report when its light ends. The settings page can make it up to 5 ms later, for a flash
 *                         that is early (dark at the bottom), or 1 ms earlier, for a slow trigger; never later than the exposure allows.
 *  E0C8D55C release type  Canon's table has no electronic rows with a flash: look it up as without. Also with the switch off, because the
 *                         table's "nothing found" stops the camera and the flash rule follows the switch a moment later.
 *  E0C9C210 params        (above) at most 8 frames/s with the flash, and a stack waits for the flash as with the other shutters.
 *
 *  Focus bracketing after power-off (focus_keys.c); off unless chosen. Canon switches it off with the camera, not by this setter:
 *  E07DB862 setter        keeps in mind what the user chose. After the next start live view's refresh sets it once, by the same setter, as soon as
 *                         Canon's menu would allow it.
 *
 *  Star (focus_star.c), one on the first photo of a stack; off unless chosen. Canon writes the rating 0 into every new file. No finished file is changed:
 *  E093D5FC JPEG, HEIF    the rating Canon is about to write is 1 for that photo.
 *  E093DD96 RAW           the 0 in the text that goes into the file becomes a 1.
 *
 *  High-resolution frames (focus_star.c); off unless chosen:
 *  E07F8EFC steps         which processing steps a new shot gets. Canon's setting 800000E1 is (on, what to save); its menu always sends 1, "only the merged
 *                         one". 0, "all", has its own full list of steps, word for word the one of HDR's "save source images". Only the copy in this shot's
 *                         own record changes, before anything reads it; the setting stays.
 *  E03E5C98 card 1        the image quality while High-resolution is on: Canon keeps the user's own choice aside and sets JPEG (1). RAW and JPEG (7) instead,
 *  E03E5FEE card 2        so the merge still gets its JPEG path. Canon's routine for the merged photo (E011ECDC, also HDR's) makes a JPEG of 7 by itself.
 *  E0804380 merge         the merge is a job of its own; Canon's maker fills in its record and gives it 56 steps. Without merging it is marked "nothing to
 *                         save", as Canon marks a shot without a card, and gets three steps: Canon's wait until every frame is on the card, Canon's end
 *                         of developing, and the end below. It must exist: only the end of this job frees the frames and unlocks the camera.
 *
 *  Stabiliser in the camera (focus_body.c); off unless chosen:
 *  E06F9CBC mode          Canon's one place that gives it its mode from the lens's IS switch: 0 on, 1 off (2, only for the photo, is made of 0 further on).
 *                         With the switch off Canon has already chosen its way of working for a lens without IS, and then turns the camera's part off too.
 *                         Only the number that comes in changes; Canon's own reasons for off (bulb, High-resolution, no lens) come after it and stay.
 *
 * With the electronic shutter and that switch off a stack is stock: silent and without flash.
 * The settings and menu hooks only leave out a test and write nothing. The key hook clears the Q screen's
 * "text already drawn" word, as crop_ratio.c does, so Canon draws the name again. The shooting hooks run in Canon's PhotoOperator task.
 * The worker task (every 20 ms) only posts Canon's own cross-task events "add/remove ignored wait bits" (E0CA211A /
 * E0CA2126), which end a wait that lasts longer than FB_WAIT_TICKS and neutralise a busy bit this mod left behind.
 * The two shortcuts change Canon settings the way its own menu and dial do. Nothing else here does. The one file it writes holds the choices (focus_store.c).
 */
#define FB_SEQUENCE 0x41u
#define FB_HIGH_RES 0x47u       /* LvIisHighReso: IBIS High-resolution shot, nine frames */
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
#define FB_CTX_TAKEN 0x5d0u /* 1 as a stack begins, one more with each photo */
#define FB_CTX_TV 0xf9cu        /* signed half-word */
#define FB_TV_BULB (-0x2100)
/* state.options, 0 for a mod with everything on: one bit for each switch that is off, in the page's order */
#define FB_NO_ICON 1u
#define FB_NO_ISO 2u
#define FB_NO_LONG 4u /* focus_bracket_hooks.S tests this bit */
#define FB_NO_FORMAT 8u
#define FB_TRASH_SHIFT 4u /* three bits each, only in files from before build 38: the two buttons' jobs, now in state.buttons */
#define FB_RATE_SHIFT 7u
#define FB_OPTIONS_END (1u << 10)
#define FB_FLASH_SHIFT 11u    /* five bits to the top of the 16 that focus_store.c keeps; focus_bracket_hooks.S tests them */
#define FB_FLASH_X2T 2u
#define FB_FLASH_LAST FB_FLASH_X2T
#define FB_FLASH_FIELD(options) ((options) >> FB_FLASH_SHIFT & 31u)
#define FB_FLASH_FPS 8000u    /* thousandths */
#define FB_OPTIONS_NEW FB_OPTIONS_END /* only in the file: RATE counted as above. Builds 20 to 22 counted from "nothing" */
/* What a button does. The numbers are stored on the card: new jobs only at the end. From FB_JOB_CANON on: Canon's own, see focus_keys.c. */
enum { FB_JOB_SUBJECT, FB_JOB_ZEBRA, FB_JOB_NOTHING, FB_JOB_BRACKET, FB_JOB_SHUTTER, FB_JOB_ELECTRONIC, FB_JOB_SIMULATION, FB_JOB_METHOD, FB_JOB_CANON,
       FB_JOB_MENU = FB_JOB_CANON + 26, FB_JOBS };
#define FB_OLD_JOBS 7u /* before build 38 */
#define FB_JOB_FIELD(options, shift) ((options) >> (shift) & 7u) /* trash: the job; RATE: counted from the shutter mode, so 0 is that */
/* state.buttons: a byte for each press, the job XOR the one it has by default; so 0 is a mod nobody has set up.
 * Until build 44 a long press of trash had no job by default. Its byte still counts from that, with that and the menu changed places, so the other jobs stay. */
enum { FB_PRESS_RATE, FB_PRESS_RATE_LONG, FB_PRESS_TRASH, FB_PRESS_TRASH_LONG, FB_PRESSES };
#define FB_LONG_PRESS 25u /* worker ticks of 20 ms: half a second */
/* state.extras, 0: all as stock */
#define FB_FAST 1u
#define FB_ZONE_WIDTH_SHIFT 1u
#define FB_ZONE_HEIGHT_SHIFT 4u
#define FB_ZONE_WIDTHS 7u  /* sizes to choose from, Canon's first */
#define FB_ZONE_HEIGHTS 6u
#define FB_ZONE_FIELD(extras, shift) ((extras) >> (shift) & 7u)
#define FB_SENSOR_SHIFT 7u
#define FB_SENSOR_LEVELS 8u
#define FB_SENSOR_FIELD(extras) ((extras) >> FB_SENSOR_SHIFT & 7u)
#define FB_EYE (1u << 10) /* Zone AF focuses on one point, on the eye if there is one in the zone */
#define FB_KEEP (1u << 11)  /* focus bracketing stays on over power-off */
#define FB_STACK (1u << 12) /* the user's last choice in the menu or with a button: on */
#define FB_DELAY_SHIFT 13u /* of the flash with the electronic shutter: 0 to 5.0 ms in tenths, then -1.0 to -0.1, so stepping goes round */
#define FB_DELAYS 61u
#define FB_DELAY_LATEST 50u
#define FB_DELAY_FIELD(extras) ((extras) >> FB_DELAY_SHIFT & 63u)
#define FB_STAR (1u << 19) /* one star on the first photo of a stack */
#define FB_FRAMES_SHIFT 20u /* the nine frames of an IBIS High-resolution shot: 0 not saved, 1 as JPEG, 2 as RAW and JPEG */
#define FB_FRAMES_KINDS 3u
#define FB_FRAMES_FIELD(extras) ((extras) >> FB_FRAMES_SHIFT & 3u)
#define FB_NO_MERGE (1u << 22) /* and the camera does not merge them; only together with saving them */
#define FB_BODY_SHIFT 23u /* the stabiliser in the camera: 0 follows the lens, as Canon has it, 1 off, 2 on */
#define FB_BODY_KINDS 3u
#define FB_BODY_FIELD(extras) ((extras) >> FB_BODY_SHIFT & 3u)
#define FB_TIME_SHIFT 25u /* the least time from one photo of a stack to the next: 0 as fast as it goes, else see focus_bracket.c */
#define FB_TIMES 8u
#define FB_TIME_FIELD(extras) ((extras) >> FB_TIME_SHIFT & 7u)
#define FB_BULB (1u << 28) /* the shutter speed goes past 30 s */
#define FB_A_TO_B (1u << 29) /* RATE marks where stacks end */
#define FB_EXTRAS_END (1u << 30)
#define FB_FRONTS 11u /* state.front */
#define FB_BUS_LOCK 0xe04f9621u /* the I2C bus: its power, a channel, one transfer (0: good) */
#define FB_BUS_UNLOCK 0xe04f96b3u
#define FB_BUS_OPEN 0xe05723b3u
#define FB_BUS_CLOSE 0xe0572283u
#define FB_BUS_WRITE 0xe057230du
#define FB_BUS_READ 0xe05724e5u
#define FB_TV_CANON 0x2700     /* 1/8000 */
#define FB_TV_FAST 0x2a00      /* 1/16000 */
#define FB_FORMAT_PROGRESS 0xe0c11297u /* the format screen's callback */
#define FB_SLEEP_MS 0xe07f1703u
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

#define FB_NOTES 64u
enum { FB_NOTE_READ = 1, FB_NOTE_SHOTS, FB_NOTE_FAR, FB_NOTE_CANON, FB_NOTE_FRAME, FB_NOTE_MOVE, FB_NOTE_END, FB_NOTE_RESTART }; /* kind << 28 | 28 bits */
#define FB_NOTE_NONE 0x07ffffff /* no answer */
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
    uint32_t extras; /* FB_FAST, the size of Zone AF and the level of the eye sensor, written like rate */
    uint32_t buttons; /* the jobs of the four presses, written like rate */
    uint32_t ticks;  /* 20 ms each, counted by the worker */
    uint32_t sensor; /* the eye sensor's reading, above it the near limit; 0: none. Written by the worker */
    uint32_t eyes;   /* see focus_zone.c; live view counts, the settings page sets it to 0 */
    int32_t bulb_clicks; /* to longer times than 30 s, for the GUI task */
    uint32_t lens_ask;   /* 1: the worker is to read the focus position of the lens. Then 0, and */
    uint32_t lens_good;  /* 1: lens_position is that */
    int32_t lens_position;
    uint32_t far_set;    /* point A is marked, at far. Both the GUI task's; lost at power-off, as the lens counts anew then */
    int32_t far;
    uint32_t goal_set;   /* this stack goes from A to B; this and the next four are worked out as it begins */
    int32_t left;        /* pulses still to go to A; then the autofocus task's */
    int32_t base;        /* what the lens had counted when Canon started its count anew, added up; the autofocus task's */
    uint32_t moves;      /* steps done; the autofocus task's */
    uint32_t steps;      /* still to go, the last one stays 1. 0: the user's increment, as many as it takes */
    uint32_t front;      /* steps a stack starts nearer than the focus, 0 to 10; written like rate */
    uint32_t pull;       /* the next move of the lens is that */
    uint32_t later;      /* tick at which the worker notes where the lens ended; 0: none */
    uint32_t noted;      /* how many notes there were, for a test; focus_store.c keeps the last ones */
    uint32_t notes[FB_NOTES];
};
extern struct focus_bracket_state focus_bracket_state;

static inline uint32_t fb_step(uint32_t value, uint32_t last, uint32_t back) /* the next of 0..last, or the one before, going round */
{
    return back ? (value ? value - 1u : last) : value < last ? value + 1u : 0u;
}

static inline uint32_t fb_job_swap(uint32_t job, uint32_t press) /* there and back */
{
    return press == FB_PRESS_TRASH_LONG && (job == FB_JOB_NOTHING || job == FB_JOB_MENU) ? job ^ FB_JOB_NOTHING ^ FB_JOB_MENU : job;
}

static inline uint32_t fb_job(uint32_t buttons, uint32_t press)
{
    return fb_job_swap((buttons >> 8u * press & 255u) ^ (press == FB_PRESS_RATE ? FB_JOB_SHUTTER : press == FB_PRESS_TRASH ? FB_JOB_SUBJECT : FB_JOB_NOTHING), press);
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
uint32_t focus_lens_position(int32_t *position); /* any task but the worker; 1: read. Waits up to 0.4 s */
void focus_lens_step(void);    /* worker, every tick */
void focus_far_choose(void);   /* GUI task: A to B on or off; forgets A */
void focus_far_mark(void);     /* GUI task: A is where the lens is now; none if it does not answer */
void focus_far_restart(void);  /* autofocus task: Canon is about to start the count of the lens anew */
uint32_t focus_far_shots(uint32_t canon); /* PhotoOperator task, at the start of a stack: its number of shots */
uint32_t focus_far_width(uint32_t width); /* the task that asks for the move before the first photo: its width */
const char *focus_front_name(void);
int32_t focus_far_pulses(int32_t pulses, uint32_t width); /* autofocus task: the step to the next photo */
uint32_t focus_far_reached(void); /* PhotoOperator task, twice after each frame: 0 no, 1 end the stack, 2 not from A to B */
const char *focus_time_name(void);
uint32_t focus_bracket_let_go(void); /* PhotoOperator task, after each frame of a stack; 1: end it */
void focus_bracket_step(void); /* worker, every tick */
const uint32_t *focus_long_key(const uint32_t *key); /* PhotoOperator task */
int32_t focus_fast_limit(int32_t limit);
const void *focus_zone(const void *canon, uint32_t record);
void focus_zone_eye(volatile uint16_t *message); /* live view's task */
void focus_zone_shown(uint32_t view, const volatile uint16_t *result); /* same */
const char *focus_zone_name(uint32_t extras, uint32_t shift);
uint32_t focus_flash_on(void);
int32_t focus_flash_sync(uint32_t caller);
void focus_flash_ready(const uint8_t *shot, uint32_t *message);
uint32_t focus_flash_way(uint32_t failed);
uint32_t focus_flash_orders(void);
void focus_flash_time(uint8_t *shot, uint64_t when[2]);
void focus_flash_refresh(void); /* GUI task */
const char *focus_flash_delay_name(void);
void focus_flash_delay_step(uint32_t back, uint32_t preset); /* GUI task */
void focus_stack_chosen(uint32_t on); /* GUI task */
void focus_format(uint32_t card, uint32_t low_level); /* GUI task */
void focus_subject_key(uint32_t event, uint32_t window); /* GUI task; window: live view's, or 0 */
void focus_key_step(void);     /* worker, every tick, after focus_store_step */
const char *focus_job_name(uint32_t job);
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
void focus_sensor_step(void);  /* worker, every tick */
const char *focus_sensor_name(void);
uint32_t focus_menu_open(void);
void focus_menu_ask(void);     /* GUI task: the page is to open with Canon's menu */
void focus_menu_shown(void);   /* GUI task: Canon's menu is there */
uint32_t focus_star(const uint8_t *shot);
void focus_star_raw(volatile uint8_t *text, uint32_t bytes, const uint8_t *shot);
void focus_frames(volatile uint8_t *job);
uint32_t focus_frames_format(void);
void focus_merge(volatile uint8_t *job);
uint32_t focus_body(uint32_t mode); /* focus_body.c */
uint32_t focus_bulb_dial(uint32_t kind, uint32_t dial); /* focus_bulb.c */
void focus_bulb_slower(const int32_t *step);
void focus_bulb_refresh(uint32_t window);
uint32_t focus_bulb_text(char *text);
extern const struct crop_store_api focus_store_api;
#endif
