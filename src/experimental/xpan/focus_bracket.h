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
 *  High-speed + with Wi-Fi on:
 *  E0C8D45C battery table  Canon takes its table for frost, without full speed; from 10 degrees up now its table for the cold.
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
 *  Flash with the electronic shutter (focus_flash.c), for manual flash in P, Tv, Av, M and Fv; off unless chosen on the settings page and a flash is there. The sensor is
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
 *  Shutter sound (focus_sound.c), no hook; off unless chosen: the worker sees Canon's count of photos go up at the end of each exposure and plays a
 *                         short sound, with the electronic shutter only. Not while a movie is recorded; a photo that comes while Canon still plays is
 *                         waited for 80 ms at most, then its sound is left out.
 *
 *  C-Log2 (focus_clog2.c), a choice of its own in Canon's list "Canon Log": Canon's setting is C-Log3 then, and the mod gives it a C-Log2 curve.
 *  E0721B9A colour setup  E04CCA2A, which hands Canon's C-Log3 values to the settings for the image chip, gets a copy of them with other curves and
 *                         a black level of 95 (of 1023) for 128, and the knee before those curves is bent. Canon begins each picture with a straight
 *                         knee. All other callers are as stock. Noise reduction and matrices stay C-Log3's.
 *  E0359398 colour table  the table that turns colours into the colour space is worked out anew for C-Log2 (focus_colour.c); without that pure colours are too dark
 *  E0C0AE86 a list opens  Canon's list of logs gets a fourth row; it reads both of its records from copies in RAM
 *  E0BC1DF2 its page      writes "On (C.LOG2)" beside "Canon Log"
 *  E069E748 a new file    is marked C-Log2, if the last colours set up were
 *  E08E2488 a file is read  C-Log2 counts as C-Log3, which this camera knows
 *  E026ADE4 a font loads  the badge C.LOG2 (focus_badge.c): the small font of symbols, loaded when the camera starts, comes from RAM with one more character.
 *                         On the screen the badge is a picture: focus_picture gives ours for C.LOG3 while C-Log2 is chosen
 *
 *  Whole area tracking (focus_track.c), as the switch of that name in the R6 Mark III: Servo starts at the AF area that was chosen, of any shape, and then follows
 *  over the whole picture. In photo live view; off unless chosen, in Canon's own AF menu. Canon's way for an AF-ON button with its own AF method does it:
 *  E06D5D6A half press, and "Metering and AF start" on the AF point, DOF preview or lens AF stop button: the AF method becomes Face+Tracking for as long as the button is held, then AF starts. Everything that comes in between waits, as for that button
 *  E039BCAE which method  Canon's list of who changes the AF method; the mod is number 6 in it, which Canon leaves free
 *  E06D747A, E06D76D0     the AF-ON and AE lock buttons, pressed and let go; one with an AF method of its own keeps that
 *  E06D5DF4 AF stops      the method is the user's again
 *  E06D1860, E05E86B8     it begins at the AF area also while "Initial Servo AF pt" is Auto; that setting stays as it is
 *  E05ECA04 Servo starts  a subject counts only if its frame meets the AF area as it is now, else it begins where AF has focused in the area
 *                         These also when a button itself changes to Face+Tracking from another AF area: its details, or "Eye Detection AF"
 *  E05ED9DC AF is over    the tracker forgets the subject, so that a moved AF area begins afresh
 *  E0A5624E, E0A5625C, E0B2F2F8, E0B2F3C4, E0A81D98  the line in the menu: Canon's tables of its lines have one more
 *  E0A55CD6, E0A566F8, E0A5B116                      when it may be used, what is on, what was chosen
 * Eye detection with a right and a left eye (focus_eye.c): the same places for Canon's own line, and
 *  E0B5C6D2 is it grey?   not with whole area tracking on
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
       FB_JOB_MENU = FB_JOB_CANON + 26, FB_JOB_TRACK, FB_JOB_AHEAD, FB_JOBS };
#define FB_OLD_JOBS 7u /* before build 38 */
#define FB_TEXT_PEOPLE 0x256du    /* Canon's "People", only for the subject to detect, and "Auto" */
#define FB_TEXT_PEOPLE_ROW 0x1cd1u /* a text Canon left empty: "People" also while the setting is called "Auto" */
#define FB_TEXT_AUTO 0x1eu
#define FB_TEXT_CLOG2 0x7c02u     /* our own string "On (C.LOG2)": far above Canon's last */
#define FB_TEXT_TRACK 0x7c03u     /* our own string "Whole area tracking Servo AF" */
#define FB_TEXT_RIGHT 0x7c04u     /* "Right eye" */
#define FB_TEXT_LEFT 0x7c05u      /* "Left eye" */
#define FB_TEXT_AHEAD 0x7c06u     /* "Pre-cont. shooting", the R6 Mark III's words; "Pre-cont. speed" and their values follow (focus_bracket.c) */
#define FB_AHEAD_LINE 0x1f1u      /* its line in Canon's menu, */
#define FB_PACE_LINE 0x1f2u       /* and that of its speed */
#define FB_WAIT_LINE 0x1f3u       /* and how long the half press has to last first */
#define FB_LIMIT_LINE 0x1f4u      /* "Limit subject to detect" (focus_limit.c) */
#define FB_TEXT_LIMIT 0x7c11u     /* the R6 Mark III's names, for this and two functions of buttons */
#define FB_TEXT_BUTTON_TRACK 0x7c12u
#define FB_TEXT_BUTTON_SUBJECT 0x7c13u
#define FB_TEXT_WAIT 0x7c14u      /* "Pre-cont. start delay", then "0.2 sec." */
/* Our own pictures (focus_buttons.c), under numbers whose pictures in this firmware are Canon's placeholder and which nothing in it names. */
#define FB_PICTURE_PRE 0x40000134u
#define FB_PICTURE_PRE_OFF 0x40000135u
#define FB_PICTURE_HORSE 0x40000136u /* then plane, train */
#define FB_PICTURES 5u
/* state.custom: our function of each button that Canon's page has for photos, 0 none, two bits each; subjects without a tick; how pre-capture was set. */
#define FB_CUSTOM_BUTTONS 10u
#define FB_CUSTOM_FIELD(custom, slot) ((custom) >> 2u * (slot) & 3u)
#define FB_CUSTOM_LIMIT_SHIFT 20u
#define FB_CUSTOM_LIMIT(custom) ((custom) >> FB_CUSTOM_LIMIT_SHIFT & 31u)
#define FB_CUSTOM_AHEAD_SHIFT 25u
#define FB_CUSTOM_AHEAD(custom) ((custom) >> FB_CUSTOM_AHEAD_SHIFT & 15u)
#define FB_CUSTOM_GOOD(custom) ((custom) < 0x20000000u && FB_CUSTOM_LIMIT(custom) != 31u && FB_CUSTOM_AHEAD(custom) < FB_AHEADS)
#define FB_EYE_LINE 0xcfu         /* Canon's line "Eye detection" */
#define FB_TRACK_LINE 0x1f0u      /* its line in Canon's menu; Canon's own end at 0x198 */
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
#define FB_SOUND_SHIFT 30u /* for each photo with the electronic shutter: 0 none, else see focus_sound.c. The last two bits */
#define FB_SOUNDS 4u
#define FB_SOUND_FIELD(extras) ((extras) >> FB_SOUND_SHIFT)
#define FB_FRONTS 11u /* state.front */
/* state.more, 0: all as stock */
#define FB_FACES 1u /* the joystick goes to the next face or eye in Servo */
#define FB_XPAN 2u  /* the aspect ratio 16:9 is the XPan crop */
#define FB_LENGTH 4u /* the lens's focal length in live view */
/* Movies past 30 min: up to 9:59:59, in files of 28 minutes that follow each other without a gap (focus_movie.c). Canon's limits for heat, card and battery
 * stay. High frame rates keep Canon's limit; RAW can be up to 1:59:59.
 *  E036FA98 is the file full?   after each write of a recorder, Canon compares its bytes with the card's limit
 *  E0614D7E a new file, please  the writer's flags for it
 *  E0627312 the same for RAW
 *  E061025C, E0610CB8           how much sound belongs to the pictures so far
 *  E0B0BD6C time is up?       each second, Canon compares the time with E07700C6
 *  E04F5BE0 how long can it be? the time shown before a movie
 *  E03D550C a piece is added  (param, file, sample, ...); its lists' counts are at file + 0x40 to 0x70
 *  E07AFB4C say it was split?  the message after a movie of several files; not when the mod divided it
 *  E08E1B9A may it be played? (pictures a second, pictures): no more than 30 minutes; also asked with the switch off */
#define FB_MOVIE 8u
/* Bursts with the electronic shutter (sequence 0x0E): 0 as Canon, 20 frames/s, else see focus_bracket.c. E0C9C210 (above) gives the sequence's numbers:
 * the rate, and the time from the look at the shutter button to the next photo, in which live view, focus and aperture have to be ready. */
#define FB_BURST_SHIFT 4u
#define FB_BURSTS 6u /* the last two with Canon's other sequence, 0x0D: see focus_long_key */
#define FB_BURST_SMOOTH 4u
#define FB_BURST_BITS(kind) (((kind) & 3u) << FB_BURST_SHIFT | ((kind) & 4u) << 8)
#define FB_BURST_FIELD(more) (((more) >> FB_BURST_SHIFT & 3u) | ((more) >> 8 & 4u))
#define FB_AHEAD_SHIFT 6u /* of those bursts only the end is saved: 0 all, else see focus_ahead.c */
#define FB_AHEADS 10u
#define FB_AHEAD_CANON 9u /* as the R6 Mark III: half press, the last 20 photos */
#define FB_AHEAD_FIELD(more) ((more) >> FB_AHEAD_SHIFT & 15u)
#define FB_PACE_SHIFT 11u /* their speed before the full press: 0 as the burst, else see focus_bracket.c */
#define FB_PACES 6u
#define FB_PACE_FIELD(more) ((more) >> FB_PACE_SHIFT & 7u)
#define FB_CLOG2 0x4000u /* C-Log3 is C-Log2 (focus_clog2.c) */
#define FB_MODELS 0x8000u /* also horses, trains and planes (focus_models.c) */
#define FB_MODELS_OFF 0x400000u /* it was switched off; without this bit it is on when the camera starts (builds before 122: off) */
#define FB_AUTO 0x10000u /* with FB_MODELS: Canon's setting "People" stands for "Auto" */
#define FB_TRACK 0x20000u /* whole area tracking Servo AF (focus_track.c) */
#define FB_SIDE_SHIFT 18u /* the eye that is used: 0 Auto, 1 the subject's right one, 2 the left one (focus_eye.c) */
#define FB_SIDES 3u
#define FB_SIDE_BITS(side) ((side) << FB_SIDE_SHIFT)
#define FB_SIDE_FIELD(more) ((more) >> FB_SIDE_SHIFT & 3u)
#define FB_WAIT_SHIFT 20u /* so long the half press lasts before pre-capture begins: 0 none, else see focus_ahead.c */
#define FB_WAITS 4u
#define FB_WAIT_FIELD(more) ((more) >> FB_WAIT_SHIFT & 3u)
#define FB_MORE_GOOD(more) ((more) < 0x800000u && FB_SIDE_FIELD(more) < FB_SIDES && FB_PACE_FIELD(more) < FB_PACES && FB_AHEAD_FIELD(more) < FB_AHEADS && FB_BURST_FIELD(more) < FB_BURSTS)
#define FB_BURST_SEQUENCE 0x0eu
#define FB_SMOOTH_SEQUENCE 0x0du /* LvSilent: normal live view runs between photos */
#define FB_TIMING_CHECK 3u /* words of a timing block: both are that time, in us */
#define FB_TIMING_SETTLE 4u
/* Canon's flow for a photo of a burst (E06F0408 a step is done): number of steps, their table, the state of each. Step 2 starts the photo. */
#define FB_FLOW_STEPS 4u
#define FB_FLOW_STATE 0x20u /* of the first step, the next 24 bytes on */
#define FB_FLOW_ENDED 2u
#define FB_BURST_STEPS 0xe1f7b4b8u /* LvSilentHiContiServo_CONTI */
#define FB_BURST_COUNT 48u
/* Live view starts and stops again between two photos of that burst, about 20 ms. So for some photos the mod gives E0C9CEB6 copies of Canon's lists in which
 * the live view steps are Canon's own "this step is done", as they end themselves in a photo without live view (record + 0xC). As in Canon's bursts without
 * live view, LvReady and LvSet then come in the list for the end of the burst, before LvReset and LvGo. */
#define FB_BURST_AFTER 0xe1f7b2b8u /* after each photo */
#define FB_BURST_AFTERS 16u
#define FB_BURST_READY 8u /* LvReady, then LvSet */
#define FB_BURST_EXIT 0xe1f7bab8u /* after the last one; its first step is LvReset */
#define FB_BURST_EXITS 12u
#define FB_BURST_ROWS 0xe1cda3acu /* LvSilentHiContiServo: its lists, one for each phase */
#define FB_STEP_WORDS 8u /* function, 0, waits for (2), sets off (2), name, 0 */
#define FB_STEP_DONE 0xe06e3ddfu
#define FB_BURST_SKIPPED UINT64_C(0xffc000000039) /* steps 0, 3, 4, 5, 38 to 47 */
#define FB_BURST_START 2u
#define FB_BURST_PHOTO 6u /* started when the one that is looked at begins */
#define FB_BURST_KEEP 10u /* and when that one is surely done */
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

/* 1 (LOG in tools/focus_bracket.py): a build for tests in the camera, with everything that only tells what happened: the notes in R5FPS.CFG, the times of the
 * steps of a burst (a hook of its own, tools/focus-log-hooks.json), the counts of pre-capture, and the line "Sensor / limit" of the settings page.
 * 0: none of it; the notes already in R5FPS.CFG stay there, so that the settings keep their places. */
#ifndef FB_LOG
#define FB_LOG 0
#endif
#define FB_NOTES 64u
enum { FB_NOTE_READ = 1, FB_NOTE_SHOTS, FB_NOTE_FAR, FB_NOTE_CANON, FB_NOTE_FRAME, FB_NOTE_MOVE, FB_NOTE_END, FB_NOTE_RESTART, FB_NOTE_FACE, FB_NOTE_KEY, FB_NOTE_BURST }; /* kind << 28 | 28 bits */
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
    uint32_t more;       /* FB_FACES to FB_MOVIE, the speed of bursts and what is saved of them, written like rate */
    uint32_t custom;     /* FB_CUSTOM_..., written like rate */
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
const char *focus_burst_name(void);
void focus_burst_step(uintptr_t job, uint32_t step, uint32_t now); /* PhotoOperator task, before each photo of a burst: a note, for a test */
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
void focus_face(uint32_t id, const uint32_t *value, uint32_t length); /* task of the switches: one changed */
void focus_face_key(uint32_t key);      /* GUI task: a direction key reached the AF frame */
uint32_t focus_face_job(void);          /* camera conductor: the joystick's function, 0 Canon's own */
void focus_movie_sample(uintptr_t param, uintptr_t file); /* focus_movie.c */
uint32_t focus_movie_limit(uint32_t limit, uint32_t elapsed);
uint32_t focus_movie_frames(uint32_t frames);
uint32_t focus_movie_left(uint32_t limit);
uint32_t focus_movie_split(uintptr_t recorder);
void focus_movie_told(void);
void focus_movie_break(uintptr_t priv, uint32_t kind, uint32_t picture);
uint32_t focus_movie_sound(uint32_t each, uint32_t n, uint32_t pictures);
#if FB_LOG
void focus_note(uint32_t kind, int32_t value);
#else
#define focus_note(kind, value) ((void)sizeof((kind) + (value))) /* used, not worked out */
#endif
const char *focus_ahead_name(void); /* focus_ahead.c */

void focus_ahead_burst(uint32_t on);       /* PhotoOperator task: a burst with the electronic shutter begins, or any other or none */
void focus_ahead_exposed(void);            /* PhotoOperator task: an exposure has ended, instead of Canon's + 1 for "Total shots" */
uint32_t focus_ahead_exposures(void);      /* all of them since the camera was switched on */
uint32_t focus_ahead_filling(void);       /* the half press keeps a burst running */
uint32_t focus_ahead_shown(void);         /* for the symbol: 1 the same, 2 the camera is not ready for that yet */
uint32_t focus_ahead_before(void);        /* the photos taken now are from before the full press */
const char *focus_pace_name(void);        /* focus_bracket.c */
uint32_t focus_ahead_review(uint32_t what, uint32_t caller); /* 1: Canon is told "Image review: Off" */
void focus_ahead_space(uintptr_t card, uint32_t *space, uint32_t caller); /* for the number of photos left */
uint32_t focus_ahead_quiet(void);         /* and nothing may show it yet */
void focus_ahead_half(uint32_t on);       /* the switches' task: shutter button half down or not */
uint32_t focus_ahead_full(uint32_t on);   /* the same, fully; 0: Canon need not hear it */
uint32_t focus_ahead_next(uintptr_t queue, uintptr_t stage);  /* the task of a step before that: about to take its next photo; 1: not yet */
uintptr_t focus_ahead_came(uintptr_t queue, uintptr_t stage); /* ColorReg's task: a photo has come; the one to begin with, 0: none now */
uint32_t focus_ahead_post(uintptr_t job);  /* the task that writes files: a photo is ready for the card; 0: the mod keeps it for now */
void focus_ahead_step(uint32_t pressed);   /* worker, every tick */
const char *focus_job_name(uint32_t job);
uint32_t focus_subject_icon(uint32_t window, uint32_t force); /* GUI task; 0: go on with Canon's own */
uint32_t focus_shutter_icon(uint32_t window, uint32_t shutter); /* GUI task; 1: show the item */
uint32_t focus_picture(uint32_t picture); /* address of its drawing; 0: Canon's own */
uint32_t focus_iso_auto(const int32_t *step, uint8_t *ctx, uint32_t movie);
uint32_t focus_zebra_setting(uint32_t *setting, uint32_t movie);
uint32_t focus_clog2_shown(void); /* 1: pictures are C-Log2 now */
uint32_t focus_badge_font(uint32_t *size); /* GUI task, when the camera starts; 0: Canon's own */
uint32_t focus_badge_picture(uint32_t picture); /* address of its drawing; 0: Canon's own */
const char *focus_badge_text(void); /* GUI task: "On (C.LOG2)" */
void focus_clog2_list(uint32_t id); /* GUI task: a list of Canon's menu opens */
const uint32_t *focus_clog2_texts(void); /* GUI task: {log, text} three times */
uint32_t focus_clog2_label(uint32_t log); /* for a new file; 0: as Canon */
uint32_t focus_clog2_base(uint32_t base, uintptr_t picture); /* where Canon finds its colour data */
uint32_t focus_colour_table(uint32_t canon); /* focus_colour.c: address of the colour table for a picture in C-Log3 */
void focus_colour_room(void);  /* GUI task, when the camera starts: takes the memory for it */
void focus_colour_step(void);  /* worker, every tick */
void focus_models_step(void);  /* worker, every tick (focus_models.c) */
uint32_t focus_models_start(uint32_t address); /* E0A57ABE, the engine is about to run with the model at this address of Canon's: where it is, or another's */
void focus_models_result(void); /* E0A57B60, the engine is done and the library has not seen what it found */
void focus_models_choose(void);
uint32_t focus_engine_start(const uint32_t *program, uint32_t answer); /* E0A57DCE, the engine is about to start with this program (focus_engine.c); 0: it is ready */
void focus_engine_ended(void); /* E0A57B60 */
#ifndef FB_GATE
#define FB_GATE 0 /* 1: a build for tests, with focus_gate.c */
#endif
#if FB_GATE
void focus_gate_mode(uint32_t state, uint32_t *mode, uint32_t core, const uint32_t *movie); /* E06E5A3A */
void focus_gate_picture(const uint32_t *settings);                                          /* E034B098 */
const uint32_t *focus_gate_reader(uint32_t job);                                            /* E0587FD8 */
uint32_t focus_gate_size(uint32_t job, uint32_t *size);                                     /* E07F63FA */
void focus_gate_raw(uint32_t *width, uint32_t *height);                                     /* E03833F6 */
uint32_t focus_gate_measure(uint32_t kind);                                                 /* E08EE79E */
uint32_t focus_gate_no_photo(uint32_t mode);                                                /* E0CF51DA */
void focus_gate_shown(uint32_t *width, uint32_t *height);                                     /* E037D448 */
uint32_t focus_gate_ring(uint32_t width, uint32_t height);                                  /* E05007A2 */
uint32_t focus_gate_plays(uint32_t text, uint32_t line);                                  /* E093AAA4 */
void focus_gate_movie(uint32_t *width, uint32_t *height);                                   /* E038D098 */
void focus_gate_report(volatile uint32_t *row); /* 8 words for the note of a fault */
void focus_gate_choose(void);
const char *focus_gate_name(void);
#endif
#ifndef FB_MEMORY
#define FB_MEMORY 0 /* 1: a build for tests, with focus_memory.c */
#endif
#if FB_MEMORY
void focus_memory_step(void); /* worker, every tick */
void focus_memory_ask(void);
const char *focus_memory_name(void);
#endif
void focus_engine_step(void);  /* worker, every tick */
const char *focus_engine_name(void);
uint32_t focus_engine_newer(void);
void focus_engine_between(void);
uint32_t focus_engine_context(void);
uint32_t focus_tracker_caught(uint32_t number, uint32_t text, uint32_t line, const volatile uint32_t *at); /* E093AAA4; 1: not a fault */
const char *focus_engine_all_name(void); /* for the menu: of the three together */
uint32_t focus_models_here(void);
uint32_t focus_models_ready(void);
uint32_t focus_tracker_ready(void);
uint32_t focus_engine_wanted(void); /* the menu line is on */
uint32_t focus_tracker_row(uint32_t canon, uint32_t following, uint32_t place); /* focus_tracker.c; 0: as Canon */
void focus_tracker_plan(uint32_t to, uint32_t run); /* the detection library, 4775A */
uint32_t focus_tracker_start(uint32_t run); /* before focus_models_start: the model's address for it */
void focus_tracker_ended(void);
void focus_tracker_take(void); /* the library's task; what focus_tracker_ended has put aside */
void focus_tracker_put(uint32_t to); /* E0A721EE */
uint32_t focus_tracker_follow(uint32_t motion); /* the detection library, 48684 */
uint32_t focus_tracker_colour(uint32_t image, uint32_t to); /* the detection library, 4AE00 */
void focus_tracker_follow_entry(void);
void focus_tracker_colour_entry(void);
void focus_tracker_step(uint32_t wanted); /* worker, every tick */
const char *focus_tracker_name(void);
uint32_t focus_models_auto(void); /* Canon's setting "People" is called "Auto": its picture; 0: as Canon has it */
uint32_t focus_models_next(uint32_t subject);
uint32_t focus_models_limited(uint32_t subject); /* 1: it has no tick in "Limit subject to detect" */
uint32_t focus_models_auto_picture(void);
uint32_t focus_models_seen(void); /* what the library follows: 0 nothing, 1 a person, 2 an animal, 3 a vehicle, 4 a horse, 5 a plane, 6 a train */
const uint32_t *focus_buttons_record(const uint32_t *canon); /* Canon's page "Customize buttons" (focus_buttons.c) */
const uint32_t *focus_buttons_shown(const uint32_t *canon, uint32_t function);
uint32_t focus_buttons_get(uint32_t canon, uint32_t button, uint32_t caller);
uint32_t focus_buttons_choose(uint32_t button, uint32_t function, uint32_t movie);
uint32_t focus_buttons_invoke(uint32_t function, uint32_t event); /* where Canon starts a function; 1: ours was done */
void focus_buttons_ahead(void); /* pre-capture on or off */
void focus_key_job(uint32_t job); /* GUI task (focus_keys.c) */
void focus_buttons_say(uint32_t picture); /* shows it for 2 s */
uint32_t focus_buttons_pictures(void);
uint32_t focus_buttons_picture(uint32_t picture); /* address of its drawing; 0: not ours */
void focus_buttons_icon(uint32_t window, uint32_t force);
uint32_t focus_limit_opener(uint32_t line, uint32_t *to); /* focus_limit.c */
uint32_t focus_limit_open(uint32_t line, uint32_t *to);
uint32_t focus_limit_count(uint32_t setting);
uint32_t focus_limit_box(uint32_t setting, uint32_t box, uint32_t picture);
uint32_t focus_limit_get(uint32_t setting, uint32_t caller);
uint32_t focus_limit_set(uint32_t setting, uint32_t ticks);
void focus_auto_library(uint32_t address); /* at power-on, from handoff.S (focus_auto.c) */
uint32_t focus_auto_choose(uint32_t request); /* this one and all down to the entries: Canon's detection library */
uint32_t focus_auto_refused(uint32_t out, uint32_t state, uint32_t data, uint32_t thing, uint32_t priority);
uint32_t focus_auto_allowed(uint32_t state, uint32_t data, uint32_t person, uint32_t thing, uint32_t settings);
uint32_t focus_auto_lost(uint32_t data, uint32_t time, uint32_t priority);
uint32_t focus_auto_people_only(uint32_t state);
void focus_auto_count(uint32_t data);
uint32_t focus_auto_priority(uint32_t priority);
uint32_t focus_auto_runs(uint32_t canon, uint32_t state, uint32_t place, uint32_t data);
uint32_t focus_auto_hold(void);
void focus_auto_taken_1_entry(void), focus_auto_taken_2_entry(void), focus_auto_runs_entry(void), focus_auto_hold_entry(void); /* focus_bracket_hooks.S */
uint32_t focus_auto_frame(uint32_t tracker); /* E0986D8C */
uint32_t focus_auto_arrows(uint32_t tracker, uint32_t to, uint32_t from); /* E05EA196 */
uint32_t focus_track_method(uint32_t mode); /* 1: the AF method is Face+Tracking now (focus_track.c) */
uint32_t focus_track_start(uint32_t forced); /* 1: AF starts later, once the method has changed */
void focus_track_button(uint32_t function);
void focus_track_released(uint32_t function);
void focus_track_stopped(void);
uint32_t focus_track_begins(uint32_t setting);
uint32_t focus_track_single(uint32_t method, uint32_t operation, uint32_t answer);
uint32_t focus_track_shown(uint32_t flags, uint32_t state); /* the flags Servo starts with */
void focus_track_over(uint32_t state);
void focus_track_place(uint32_t place, uint32_t *to);
uint32_t focus_track_line(uint32_t number, uint32_t *to); /* 1: it is ours, copied */
uint32_t focus_track_look(uint32_t number, uint32_t *to);
void focus_track_show(uint32_t window, uint32_t item, uint32_t line);
void focus_track_choose(uint32_t line, uint32_t value); /* 0 on, 1 off */
void focus_eye_person(uint32_t person);    /* focus_eye.c; down to the entries: Canon's detection library */
uint32_t focus_eye_target(uint32_t person);
uint32_t focus_eye_late(uint32_t way);
uint32_t focus_eye_followed(uint32_t thing, uint32_t state);
uint32_t focus_eye_found(uint32_t thing, uint32_t a, uint32_t b);
void focus_eye_target_entry(void), focus_eye_late_entry(void), focus_eye_followed_entry(void), focus_eye_found_entry(void), focus_eye_first_entry(void); /* focus_bracket_hooks.S */
uint32_t focus_eye_look(uint32_t *to);
void focus_eye_show(uint32_t window, uint32_t item);
void focus_eye_choose(uint32_t value); /* 0 off, 1 Auto, 2 right, 3 left */
uint32_t focus_eye_blocked(void);
uint32_t focus_models_layout(uint32_t number); /* E026AD12 */
uint32_t focus_models_rows(uint32_t touch);    /* E0BBEB64 and E0BBEB70 */
void focus_models_fifth(uint32_t window);      /* E0BBEB30 */
uint32_t focus_models_chosen(uint32_t row);    /* E0BBEA7E */
uint32_t focus_models_pick(uint32_t row, uint32_t subject); /* E0BBE990 */
uint32_t focus_models_picture(uint32_t picture); /* address of its drawing; 0: not ours */
const char *focus_models_name(void);
uint32_t focus_heap_take(uint32_t count); /* GUI task: bytes of Canon's heap for good; 0: no room */
uint32_t focus_zebra_look(void); /* Y, Cb, Cr, width; 0: Canon's own */
const char *focus_zebra_name(void);
void focus_zebra_choose(uint32_t back);      /* GUI task: the next look, or the one before */
const char *focus_bracket_rate_name(void);
void focus_bracket_rate_step(uint32_t back); /* GUI task */
uint32_t focus_menu_info(uint32_t window);   /* GUI task; 1: used */
void focus_zebra_step(void);   /* worker, every tick */
void focus_store_step(void);   /* worker, every tick */
void focus_sensor_step(void);  /* worker, every tick */
extern int16_t focus_sound_pcm[];
void focus_sound_step(void);   /* worker, every tick */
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
