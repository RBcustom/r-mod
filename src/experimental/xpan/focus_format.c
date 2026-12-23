/* Opt-in --focus-bracket: "Format card" keeps the mod on its SD card (see focus_bracket.h, "Format card"). */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#include "hw_jpeg_inject.h"
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define FM_FORMAT 0xe0a04d99u /* FormatDrive(card, low level, callback, argument) */
#define FM_REMOVE 0xe0a047ebu /* RemoveFile(card, callback, argument): the job, or an odd error and then no callback */
#define SD_CARD 2u

typedef void (*progress_fn)(uint32_t argument, uint32_t percent, uint32_t result);
static const char mod[] DATA = "B:/AUTOEXEC.BIN";

/* FileMgr task. The erase job also reports photos it keeps because they are protected; to the format screen any error is "Cannot format". */
CODE static void progress(uint32_t argument, uint32_t percent, uint32_t result)
{
    ((progress_fn)FB_FORMAT_PROGRESS)(argument, percent, percent == 100u ? result : 0u);
}

/* GUI task. card is Canon's object handle of a whole card, the drive in bits 30 and 31. */
CODE void focus_format(uint32_t card, uint32_t low_level)
{
    progress_fn report = (progress_fn)FB_FORMAT_PROGRESS;
    if (card >> 30 == SD_CARD && !low_level && !(__atomic_load_n(&focus_bracket_state.options, __ATOMIC_ACQUIRE) & FB_NO_FORMAT)) {
        int32_t file = ((int32_t (*)(const char *, uint32_t))INJECT_FIO_OPEN)(mod, 0u);
        if (file >= 0) {
            (void)((int32_t (*)(int32_t))INJECT_FIO_CLOSE)(file);
            report(0u, 0u, 0u); /* the screen skips a repeated percentage: an empty card reports only 100, as the last run did */
            uint32_t job = ((uint32_t (*)(uint32_t, progress_fn, uint32_t))FM_REMOVE)(card, progress, 0u);
            if (job & 1u)
                report(0u, 100u, job);
            return;
        }
    }
    (void)((uint32_t (*)(uint32_t, uint32_t, progress_fn, uint32_t))FM_FORMAT)(card, low_level, report, 0u);
}
