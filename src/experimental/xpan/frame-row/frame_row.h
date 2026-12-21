#ifndef XPAN_FRAME_ROW_H
#define XPAN_FRAME_ROW_H
#include <stdint.h>
#define XPAN_FRAME_ROW_WORDS 12u
#define XPAN_FRAME_ROW_BYTES 48u
/* Caller must supply separately established raw-photo authority. This core
 * does not identify a frame, bind a final scaler, or authorize camera use. */
uint32_t xpan_frame_row_project(uint32_t raw_aspect,uint32_t out[12]);
/* The projected row of a case: from the generated table, or for the ratio set in the camera (crop_ratio.h). */
#if defined(R5_CROP_RATIO) && R5_CROP_RATIO
const uint32_t *crop_ratio_row(uint32_t index);
#define XPAN_FRAME_ROW_PROJECTED(index) crop_ratio_row(index)
#else
#define XPAN_FRAME_ROW_PROJECTED(index) (xpan_frame_row_cases[index].projected)
#endif
#endif
