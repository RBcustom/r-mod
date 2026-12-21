#ifndef R5_CROP_ICON_H
#define R5_CROP_ICON_H
#include <stdint.h>
/* Opt-in --crop-ratio camera: the picture of the XPan item, with the ratio in use ("2.34") instead of "XPan".
 *
 * THE PICTURE. Canon's vector picture 0x40000206 is one entry of a table of offsets. menu_native.c installs its own
 * table, with "XPan" in that entry. Canon asks for the table and the entry every time it draws the picture (E026AD98,
 * from the icon widget's draw E03F8BBE), and hands the address on, so another entry is another picture from the next
 * draw on. XPan's own 2.71:1 keeps the "XPan" picture.
 *
 * SLOTS. A ratio is drawn once into a slot behind the table, and the entry then points at the slot. The entry changes
 * last, after the slot is cleaned out of the data cache, so a reader gets the old picture or the whole new one. Six
 * slots for five presets: stepping through the presets never writes a slot again, and the slot in use is never the one
 * that is written. An address then keeps its picture, in case the drawing side remembers pictures by address.
 *
 * DRAWING. The frame, the styles and the four paths are those of the "XPan" picture; only the group of paths is new:
 * the dot, the first two digits, the dot again (the four paths must all be there), the last digit. All lines are
 * straight, and no path has more commands or coordinates than Canon's "16:9" has in that place (the sizes the picture's
 * header was made for). Holes run the other way round than outlines, right for both fill rules. */
#define CROP_ICON_SLOTS 6u
#define CROP_ICON_SLOT_BYTES 1024u
#ifndef __ASSEMBLER__
/* the bytes written to out (zeroed, CROP_ICON_SLOT_BYTES - 4), from the "XPan" picture; hundredths: 100 to 999 */
uint32_t crop_icon_draw(uint8_t *out, const uint8_t *xpan, uint32_t hundredths);
/* one caller at a time (crop_ratio.c's lock) */
void crop_icon_show(uint32_t height, uint32_t hundredths);
#endif
#endif
