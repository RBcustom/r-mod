#ifndef R5_XPAN_GEOMETRY_H
#define R5_XPAN_GEOMETRY_H
#include <stdint.h>
/* The initial physical acceptance profile. Other quality/output domains
 * remain stock until independently bound and tested. */
#define XPAN_LARGE_WIDTH 8192u
#define XPAN_LARGE_HEIGHT 3024u
#define XPAN_LARGE_FULL_HEIGHT 5464u
#define XPAN_LARGE_TOP 1220u
#define XPAN_STOCK_LARGE_HEIGHT 4608u
#define XPAN_STOCK_LARGE_TOP 428u
/* The crop's height now: fixed, or set in the camera (--crop-ratio camera, crop_ratio.h). Read it once per use. */
#if defined(R5_CROP_RATIO) && R5_CROP_RATIO
#define XPAN_ACTIVE_HEIGHT (crop_ratio_active()->height)
#else
#define XPAN_ACTIVE_HEIGHT XPAN_LARGE_HEIGHT
#endif
#endif
