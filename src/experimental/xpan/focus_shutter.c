/* Opt-in --focus-bracket: icons for the mechanical shutter and electronic 1st curtain where Canon shows "ES" (see focus_bracket.h, "Shortcuts"). */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#include "focus_shutter_pictures.h" /* from tools/shutter_pictures.py */
#define ITEM 0x67u
#define ITEM_PICTURE 0x80c0e00u
#define FS_ITEM_SET 0xe07ca42du
#define PICTURE_ES 0x400004aau
#define PICTURE_MECHANICAL 0x400004abu /* 0x4AB and 0x4AC are placeholders that nothing in this firmware shows */
#define PICTURE_FIRST_CURTAIN 0x400004acu
#define FS_KIND 0xe07d84b3u /* 2: movie; what Canon chooses the list of symbols by */
#define CANON_HEAP (*(const volatile uint32_t *)(uintptr_t)0x5350u)
#define CANON_HEAP_BASE 0x012c9000u
#define CANON_HEAP_END 0x02140000u
#define CANON_HEAP_TAKE 0xe08093c1u /* (heap, bytes); 0: no room */
#define FIRST_CURTAIN_AT (sizeof picture_mechanical / 4u)
#define WORDS (FIRST_CURTAIN_AT + sizeof picture_first_curtain / 4u)

/* GUI task only: both pictures, each after its size as in Canon's table. 0: not tried yet, 1: no memory, so Canon's display stays as it is. */
static uint32_t copy;

/* Another processor reads the pictures, so they go where r-mod's XPan picture is too: Canon's heap, and out of the data cache. */
CODE static uint32_t ready(void)
{
    if (copy)
        return copy != 1u;
    copy = 1u;
    uint32_t to = CANON_HEAP == CANON_HEAP_BASE ? ((uint32_t (*)(uint32_t, uint32_t))CANON_HEAP_TAKE)(CANON_HEAP_BASE, 4u * WORDS) : 0u;
    if (to < CANON_HEAP_BASE || to >= CANON_HEAP_END || (to & 3u))
        return 0u;
    for (uint32_t i = 0u; i < WORDS; ++i)
        ((volatile uint32_t *)(uintptr_t)to)[i] = i < FIRST_CURTAIN_AT ? picture_mechanical[i] : picture_first_curtain[i - FIRST_CURTAIN_AT];
#ifdef OBSERVER_FIRMWARE
    __asm__ volatile("dsb sy" ::: "memory");
    for (uint32_t line = to & ~31u; line < to + 4u * WORDS; line += 32u)
        __asm__ volatile("mcr p15,0,%0,c7,c10,1" ::"r"(line) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
#endif
    copy = to;
    return 1u;
}

/* Only the picture changes: Canon's size and place for "ES" stay, and our pictures have its proportions. */
CODE uint32_t focus_shutter_icon(uint32_t window, uint32_t shutter)
{
    uint32_t picture = shutter == 3u ? PICTURE_ES : shutter == 2u ? PICTURE_MECHANICAL : PICTURE_FIRST_CURTAIN;
    if (shutter != 3u && ((shutter != 2u && shutter != 0u) || ((uint32_t (*)(void))FS_KIND)() == 2u || !ready()))
        return 0u;
    ((uint32_t (*)(uint32_t, uint32_t, const void *, uint32_t, uint32_t))FS_ITEM_SET)(window, ITEM_PICTURE, &picture, 4u, ITEM);
    return 1u;
}

/* At every drawing of any picture. */
CODE uint32_t focus_picture(uint32_t picture)
{
    uint32_t ours = focus_models_picture(picture);
    if (ours)
        return ours;
    if ((picture != PICTURE_MECHANICAL && picture != PICTURE_FIRST_CURTAIN) || copy <= 1u)
        return (ours = focus_buttons_picture(picture)) ? ours : focus_badge_picture(picture);
    return copy + 4u + (picture == PICTURE_MECHANICAL ? 0u : 4u * FIRST_CURTAIN_AT);
}
