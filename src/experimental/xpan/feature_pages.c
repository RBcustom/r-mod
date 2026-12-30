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
 focus_long_limit_entry(void),focus_long_key_entry(void),focus_wifi_speed_entry(void),focus_format_entry(void),
 focus_subject_live_entry(void),focus_subject_info_entry(void),focus_iso_auto_entry(void),focus_subject_icon_entry(void),
 focus_menu_entry(void),focus_shutter_icon_entry(void),focus_picture_entry(void),focus_bracket_hold_entry(void),
 focus_flash_sync_entry(void),focus_flash_time_entry(void),focus_flash_ready_entry(void),focus_flash_orders_entry(void),focus_flash_way_entry(void),focus_flash_row_entry(void),focus_flash_stack_row_entry(void),
 focus_fast_limit_entry(void),focus_fast_clamp_entry(void),focus_fast_timing_entry(void),focus_fast_silent_entry(void),focus_fast_curtain_entry(void),
 focus_fast_dark_entry(void),focus_fast_dark_row_entry(void),focus_zone_entry(void),focus_zone_eye_entry(void),focus_zone_shown_entry(void),focus_stack_entry(void),
 focus_bulb_dial_entry(void),focus_bulb_slower_entry(void),focus_bulb_text_entry(void),focus_far_shots_entry(void),focus_far_pulses_entry(void),focus_far_restart_entry(void),focus_far_width_entry(void),focus_star_jpeg_entry(void),focus_star_raw_entry(void),focus_menu_shown_entry(void),focus_frames_entry(void),focus_frames_card1_entry(void),focus_frames_card2_entry(void),focus_merge_entry(void),focus_body_entry(void),focus_face_entry(void),focus_face_key_entry(void),focus_face_job_entry(void),focus_movie_limit_entry(void),focus_movie_sample_entry(void),focus_movie_frames_entry(void),focus_movie_left_entry(void),focus_movie_split_entry(void),focus_movie_break_entry(void),focus_movie_raw_break_entry(void),focus_movie_raw_lists_entry(void),focus_movie_sound_entry(void),focus_movie_mute_entry(void),focus_burst_entry(void),focus_movie_told_entry(void),focus_ahead_entry(void),focus_ahead_next_entry(void),focus_ahead_came_entry(void),focus_half_entry(void),focus_full_entry(void),focus_border_entry(void),focus_count_entry(void),focus_clog2_entry(void),focus_colour_entry(void),focus_clog2_list_entry(void),focus_clog2_text_entry(void),focus_clog2_label_entry(void),focus_clog2_play_entry(void),focus_font_entry(void),focus_models_start_entry(void),focus_models_result_entry(void),focus_engine_start_entry(void),focus_tracker_put_entry(void),focus_tracker_caught_entry(void),focus_engine_between_entry(void),focus_models_page_entry(void),focus_models_layout_entry(void),focus_models_people_entry(void),focus_models_rows_entry(void),focus_models_touch_entry(void),focus_models_row_entry(void),focus_models_chosen_entry(void),focus_models_pick_entry(void), focus_auto_arrows_entry(void),focus_track_method_entry(void),focus_track_start_entry(void),focus_track_button_entry(void),focus_track_released_entry(void),focus_track_stopped_entry(void),focus_track_frame_entry(void),focus_track_follow_entry(void),focus_track_shown_entry(void),focus_track_over_entry(void),focus_eye_blocked_entry(void),focus_buttons_list_entry(void),focus_buttons_drawn_entry(void),focus_buttons_guide_entry(void),focus_buttons_chosen_entry(void),focus_buttons_get_entry(void),focus_limit_opener_entry(void),focus_limit_open_entry(void),focus_limit_count_entry(void),focus_limit_name_entry(void),focus_limit_picture_entry(void),focus_limit_set_entry(void),focus_limit_get_entry(void),focus_limit_help_entry(void),focus_limit_locked_entry(void),focus_buttons_invoke_entry(void),focus_ahead_review_entry(void),focus_ahead_space_entry(void),focus_track_count_entry(void),focus_track_place_entry(void),focus_track_line_entry(void),focus_track_look_entry(void),focus_track_page_look_entry(void),focus_track_modes_entry(void),focus_track_show_entry(void),focus_track_choose_entry(void),focus_auto_frame_entry(void),focus_gate_mode_entry(void),focus_gate_picture_entry(void),focus_gate_reader_entry(void),focus_gate_size_entry(void),focus_gate_raw_entry(void),focus_gate_measure_entry(void),focus_gate_photo_entry(void),focus_gate_shown_entry(void),focus_gate_ring_entry(void),focus_gate_movie_entry(void),focus_gate_play_entry(void),focus_gate_encoder_entry(void); /* focus_bracket_hooks.S */
#endif
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
extern uint32_t boot_shadow_page[];
extern void root_peer_shim(void);
extern char _resident_start[],_resident_data_end[];
uint32_t feature_extra_pages[FEATURE_PAGE_COUNT-1u][1024] __attribute__((aligned(4096)));
/* First of all: right before the pages these few words cost a whole page, because the pages are aligned. */
#define FIRST __attribute__((section(".bss.first")))
volatile uint32_t feature_reference_checksums[FEATURE_PAGE_COUNT] FIRST;
static unsigned prepared FIRST;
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
