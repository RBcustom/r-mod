/* The XPan bars of live view and the viewfinder with two hooks (R5_XPAN_LEAN, set by --focus-bracket). frame_native.c follows the aspect setting through
 * every copy Canon makes of its display settings, with nine hooks more, and keeps records of it. Here the setting is read when it is needed: from the GUI's
 * own copy, as gui_crop.c and xpan_review_gate.c do. The rows that count and the ones that are written are the same. */
#include "frame_native.h"
#include "frame-row/frame_row.h"
#include "crop_ratio.h"
#define WORD(a) (*(const volatile uint32_t *)(uintptr_t)(a))
#define REAR 1u
#define FINDER 0x10u
#define XPAN 7u
#define ROW_WORDS 12u

extern uint32_t frame_native_original_row(uint32_t, uint32_t, uint32_t);
extern uint32_t frame_native_original_offset(uint32_t, uint32_t, uint32_t);

static uint32_t chosen(void)
{
    uint32_t gui = WORD(CROP_RATIO_GUI_OWNER);
    return gui && *(const volatile uint8_t *)(uintptr_t)(gui + CROP_RATIO_GUI_ASPECT) == XPAN;
}

/* Which of Canon's 16:9 rows this display uses now, + 1; 0: not live view for photos, or not such a row. context: Canon's settings for the display. */
static uint32_t row_case(uint32_t context, uint32_t display, const volatile uint32_t *row)
{
    uint32_t rich = WORD(context + 0x20u), mask = WORD(context + 0xacu), quality = WORD(context + 0x424u);
    if (WORD(context + 4u) || (rich != 1u && rich != 8u) || (!WORD(context + 0x38u) && WORD(context + 0xeb0u) == 1u) ||
        (WORD(FN_PROFILE_FLAGS + 0x4cu) | WORD(FN_PROFILE_FLAGS + 0x50u)) || (display == REAR ? (mask & 15u) != REAR : (mask & 0x1fu) != FINDER))
        return 0u;
    uint32_t reduced = quality == 23u || quality == 24u || quality - 36u < 4u || (WORD(context + 0x410u) && WORD(context + 0x418u));
    uint32_t end = display == REAR ? 2u : 6u; /* cases 0, 1: the screen; 2 to 5: the viewfinder at 60 and 120 fps; the odd ones are reduced */
    for (uint32_t i = (display == REAR ? 0u : 2u) + reduced; i < end; i += 2u) {
        uint32_t n = 0u;
        while (n < ROW_WORDS && row[n] == crop_ratio_original(i)[n])
            ++n;
        if (n == ROW_WORDS)
            return i + 1u;
    }
    return 0u;
}

/* E07F671E(row, context, display) fills in the row of the picture's place on the display. */
uint32_t frame_native_row_adapter(uint32_t output, uint32_t context, uint32_t display, const struct frame_native_cpu *cpu)
{
    uint32_t result = frame_native_original_row(output, context, display);
    if (cpu->lr != FN_ROW_LR || (display != REAR && display != FINDER) || WORD((uintptr_t)(cpu + 1) + FN_ROW_OUTER_RETURN) != FN_ROW_OUTER_LR || !chosen())
        return result;
    volatile uint32_t *row = (volatile uint32_t *)(uintptr_t)output;
    uint32_t found = row_case(context, display, row);
    if (found) {
        const uint32_t *ours = XPAN_FRAME_ROW_PROJECTED(found - 1u);
        row[7] = ours[7];
        row[9] = ours[9];
        row[11] = ours[11];
    }
    return result;
}

/* E0392184(&x, &y, display) gives the place of that row; Canon keeps the row itself in the owner of the displays. */
uint32_t frame_native_offset_adapter(uint32_t x, uint32_t y, uint32_t display, const struct frame_native_cpu *cpu)
{
    uint32_t result = frame_native_original_offset(x, y, display), sp = (uint32_t)(uintptr_t)(cpu + 1), finder = display == FINDER;
    if (cpu->lr != FN_OFFSET_LR || (display != REAR && !finder) || WORD(sp + FN_OFFSET_RET0) != (finder ? FN_OFFSET_EVF_LR0 : FN_OFFSET_LR0) ||
        WORD(sp + FN_OFFSET_RET1) != (finder ? FN_OFFSET_EVF_LR1 : FN_OFFSET_LR1) || WORD(sp + FN_OFFSET_RET2) != FN_OFFSET_LR2 ||
        WORD(sp + FN_OFFSET_RET3) != FN_OFFSET_LR3 || !chosen())
        return result;
    uint32_t owner = WORD(FN_ORCA_SLOT), context = WORD(WORD(sp + FN_OFFSET_DESCRIPTOR) + 0x21cu);
    const volatile uint32_t *row = (const volatile uint32_t *)(uintptr_t)(owner + (finder ? FN_OFFSET_EVF_ROW : FN_OFFSET_LCD_ROW));
    if (!owner || !context || WORD(owner + 0x10u) || WORD(owner + 0x1ccu) != 1u)
        return result;
    uint32_t found = row_case(context, display, row);
    if (!found || WORD(owner + 0x1c8u) != ((found - 1u) & 1u ? 2u : 0u) || WORD(x) != row[10] || WORD(y) != row[11] || result != row[11])
        return result;
    result = XPAN_FRAME_ROW_PROJECTED(found - 1u)[11];
    *(volatile uint32_t *)(uintptr_t)y = result;
    return result;
}
