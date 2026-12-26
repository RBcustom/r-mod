#include "feature_pages.h"
#include "code_patch.h"
#include "root_plan.h"
#if defined(R5_XPAN_CROP_OFF) && R5_XPAN_CROP_OFF
#include "export_refresh.h"
#else
#include "menu_native.h"
#include "gui_crop.h"
#include "rect_crop.h"
#include "jpeg_crop.h"
#include "frame_native.h"
#include "playback_native.h"
#include "playback_mask_native.h"
#include "q_label.h"
#include "export_refresh.h"
#include "preview_fix.h"
#include "review_crop.h"
#include "xpan_authority.h"
#include "xpan_review_gate.h"
#endif
#if defined(R5_RECORD_INDICATOR) && R5_RECORD_INDICATOR
#include "rec_state.h"
#endif
#if defined(R5_SCREENSHOT) && R5_SCREENSHOT
#include "combo_observe.h"
#include "hw_jpeg_inject.h"
#endif
#if defined(R5_CROP_RATIO) && R5_CROP_RATIO
#include "crop_ratio.h"
#include "crop_menu.h"
#endif
#if defined(R5_SHUTTER_COUNT) && R5_SHUTTER_COUNT && defined(R5_XPAN_CROP_OFF) && R5_XPAN_CROP_OFF
extern void shutter_label_entry(void); /* shutter_label_hook.S */
#endif
#if defined(R5_FOCUS_BRACKET) && R5_FOCUS_BRACKET
extern void focus_bracket_lock_entry(void),focus_bracket_loop_entry(void),focus_bracket_flash_entry(void),focus_bracket_params_entry(void),
 focus_bracket_row_entry(void),focus_bracket_firing_entry(void),focus_bracket_shutter_rule_entry(void),focus_bracket_drive_rule_entry(void),
 focus_bracket_drive_list_entry(void),focus_bracket_menu_entry(void),focus_bracket_key_entry(void),focus_bracket_drive_entry(void),focus_bracket_name_entry(void),
 focus_bracket_info_key_entry(void),focus_zebra_setting_entry(void),focus_zebra_width_entry(void),focus_zebra_colour_entry(void),
 focus_long_limit_entry(void),focus_long_key_entry(void),focus_format_entry(void),
 focus_subject_live_entry(void),focus_subject_info_entry(void),focus_iso_auto_entry(void),focus_subject_icon_entry(void),
 focus_menu_entry(void),focus_shutter_icon_entry(void),focus_picture_entry(void),focus_bracket_hold_entry(void),
 focus_flash_sync_entry(void),focus_flash_time_entry(void),focus_flash_ready_entry(void),focus_flash_orders_entry(void),focus_flash_way_entry(void),focus_flash_row_entry(void),focus_flash_stack_row_entry(void),
 focus_fast_limit_entry(void),focus_fast_clamp_entry(void),focus_fast_timing_entry(void),focus_fast_silent_entry(void),focus_fast_curtain_entry(void),
 focus_fast_dark_entry(void),focus_fast_dark_row_entry(void),focus_zone_entry(void),focus_zone_eye_entry(void),focus_zone_shown_entry(void),focus_stack_entry(void),
 focus_bulb_dial_entry(void),focus_bulb_slower_entry(void),focus_bulb_text_entry(void),focus_far_shots_entry(void),focus_far_pulses_entry(void),focus_far_restart_entry(void),focus_far_width_entry(void),focus_star_jpeg_entry(void),focus_star_raw_entry(void),focus_menu_shown_entry(void),focus_frames_entry(void),focus_frames_card1_entry(void),focus_frames_card2_entry(void),focus_merge_entry(void),focus_body_entry(void); /* focus_bracket_hooks.S */
#endif
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
extern uint32_t boot_shadow_page[];
extern void root_peer_shim(void);
extern char _resident_start[],_resident_data_end[];
uint32_t feature_extra_pages[FEATURE_PAGE_COUNT-1u][1024] __attribute__((aligned(4096)));
volatile uint32_t feature_reference_checksums[FEATURE_PAGE_COUNT];
static unsigned prepared;
#include "feature-targets.h"

CODE unsigned feature_prepare_pages(void)
{
 prepared=0;
 for(unsigned n=0;n<FEATURE_WITNESS_COUNT;n++)
  if(root_page_checksum((const volatile uint32_t *)(uintptr_t)feature_witnesses[n].va)!=feature_witnesses[n].checksum)return 3u;
 /* Called only by the admitted primary before its first translation change.
  * All destinations are source-symbol-owned initialized/BSS reservations. */
 for(unsigned n=0;n<FEATURE_PAGE_COUNT;n++) {
  const volatile uint32_t *rom=(const volatile uint32_t *)(uintptr_t)feature_targets[n].va;
  uint32_t *page=(uint32_t *)(uintptr_t)feature_targets[n].pa;
  if(root_page_checksum(rom)!=feature_source_checksums[n])return 1u;
  for(unsigned i=0;i<1024u;i++)page[i]=rom[i];
  if(code_patch_apply((uint8_t *)page,feature_targets[n].va,feature_patches,FEATURE_PATCH_COUNT,
   (uint32_t)(uintptr_t)_resident_start,(uint32_t)(uintptr_t)_resident_data_end))return 2u;
  feature_reference_checksums[n]=root_page_checksum(page);
 }
 prepared=1u;return 0u;
}
CODE int feature_pages_match(unsigned virtual_view)
{
 if(!prepared)return 0;
 for(unsigned n=0;n<FEATURE_PAGE_COUNT;n++) {
  uint32_t address=virtual_view?feature_targets[n].va:feature_targets[n].pa;
  if(root_page_checksum((const volatile uint32_t *)(uintptr_t)address)!=feature_reference_checksums[n])return 0;
 }
 return 1;
}
