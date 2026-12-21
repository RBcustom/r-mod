#include "playback_box.h"
#if defined(R5_CROP_RATIO) && R5_CROP_RATIO
#include "crop_ratio.h"
#endif
const struct playback_box_binding_profile playback_box_profile = {
    {7u, 8192u, 3024u, 0u, 1220u},
    {7u, 8192u, 3024u, 0u, 0u},
    512u, 189u
};
_Static_assert(sizeof(struct playback_box_facts) == 28u, "playback scalar facts ABI");
_Static_assert(sizeof(struct playback_box_binding_profile) == 48u, "playback box profile ABI");

#if !defined(R5_CROP_RATIO) || !R5_CROP_RATIO
static uint32_t same_tuple(const struct playback_box_facts *left,
                           const uint32_t right[5])
{
    for (uint32_t i = 0; i < 5u; ++i)
        if (left->words[i] != right[i])
            return 0u;
    return 1u;
}
#endif

uint32_t playback_box_kind(const struct playback_box_facts *facts)
{
    if (!facts)
        return PB_BOX_UNKNOWN;
#if defined(R5_CROP_RATIO) && R5_CROP_RATIO
    /* Any height the camera can set (crop_ratio.h), from the file itself: never the current setting. The top is
     * exact: centred in a RAW, 0 in a cropped JPEG. Canon's own 16:9 (4608) is not one of the heights. */
    const uint32_t height = facts->words[2];
    if (facts->words[0] != playback_box_profile.raw[0] || facts->words[1] != playback_box_profile.raw[1] ||
        facts->words[3] || !crop_ratio_height_ok(height))
        return PB_BOX_UNKNOWN;
    return facts->words[4] == (XPAN_LARGE_FULL_HEIGHT - height) / 2u ? PB_BOX_RAW_L
                                                                      : facts->words[4] ? PB_BOX_UNKNOWN : PB_BOX_JPEG_L;
#else
    if (same_tuple(facts, playback_box_profile.raw))
        return PB_BOX_RAW_L;
    if (same_tuple(facts, playback_box_profile.jpeg))
        return PB_BOX_JPEG_L;
    return PB_BOX_UNKNOWN;
#endif
}
uint32_t playback_box_ratio(const struct playback_box_facts *facts, uint32_t output[2])
{
    if (!output || playback_box_kind(facts) == PB_BOX_UNKNOWN)
        return 0u;
#if defined(R5_CROP_RATIO) && R5_CROP_RATIO
    output[0] = facts->words[1];
    output[1] = facts->words[2];
#else
    output[0] = playback_box_profile.numerator;
    output[1] = playback_box_profile.denominator;
#endif
    return 1u;
}
