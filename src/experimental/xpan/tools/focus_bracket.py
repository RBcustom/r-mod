"""Build-side owner of opt-in focus bracketing with the mechanical shutter (--focus-bracket).

Hooks and behaviour: focus_bracket.h. This module merges the step lists: LvNormal's (sequence 0, mechanical
exposure and flash) plus the FocusShift steps (sequence 0x41) that move focus. They are read from the user's ROM at
build time and written to the output directory only; no Canon data is kept in the source tree.
"""
from __future__ import annotations

import hashlib
import re
import struct

OFF = "off"
MECHANICAL = "mechanical"
CHOICES = (OFF, MECHANICAL)
FLAG = "--focus-bracket"
MEMORY = False  # True: a build for tests that can copy Canon's memory to the card (focus_memory.c)
GATE = False  # True: a build for tests with "Open gate 4.1K" (focus_gate.c)
LOG = False  # True: a build for tests in the camera, with its notes and readings (FB_LOG in focus_bracket.h)
# With the crop: its live view bars with two hooks (frame_lean.c) and no records for Canon's log. Left out for that:
LEAN_HOOKS = ("frame_native_default_entry", "frame_native_snapshot_entry", "frame_native_copy_default", "frame_native_copy_previous", "frame_native_snapshot_publish",
              "frame_native_refresh_entry", "frame_native_copy_refresh", "frame_native_refresh_publish", "frame_native_reset_entry", "export_refresh_precopy")
LEAN_MODULES = ("jpeg_crop_trace", "frame_tags", "frame_native_trace", "frame_disable_trace", "export_refresh", "export_refresh_native", "playback_report", "playback_reject",
                "playback_first_view", "export_refresh_hook.S")
LEAN_REPLACED = {"frame_native": "frame_lean"}
LEAN_DEFINE = "-DR5_XPAN_LEAN=1"
DEFINES = ("-DR5_FOCUS_BRACKET=1", *(("-DFB_LOG=1",) if LOG else ()), *(("-DFB_MEMORY=1",) if MEMORY else ()), *(("-DFB_GATE=1",) if GATE else ()))
HOOK_EXTENSION = "focus-bracket-hooks.json"
LOG_EXTENSION = "focus-log-hooks.json"
GATE_EXTENSION = "focus-gate-hooks.json"
HOOK_EXTENSIONS = (HOOK_EXTENSION, *((LOG_EXTENSION,) if LOG else ()), *((GATE_EXTENSION,) if GATE else ()))
C_MODULES = ("focus_bracket", "focus_store", "focus_zebra", "focus_long", "focus_flash", "focus_format", "focus_keys", "focus_shutter", "focus_menu", "focus_zone", "focus_sensor", "focus_star", "focus_body", "focus_far", "focus_bulb", "tone_gen", "rec_tone", "focus_sound", "focus_movie", "focus_ahead", "focus_clog2", "focus_colour", "focus_badge", "focus_models", "focus_auto", "focus_track", "focus_eye", "focus_buttons", "focus_limit", "focus_engine", "focus_tracker", "focus_memory", "focus_gate")  # the two of the record indicator: the build links each once
ASM_MODULES = (("focus_bracket_hooks.S", "focus-bracket-hooks.o"),)
SOURCE_NAMES = ("frame_lean.c", "focus_colour.c", "focus_colour_numbers.h", "focus_bracket.h", "focus_bracket.c", "focus_bracket_hooks.S", "focus_store.c", "focus_zebra.c", "focus_long.c", "focus_flash.c", "focus_format.c", "focus_keys.c", "focus_shutter.c", "focus_shutter_pictures.h", "focus_menu.c", "focus_zone.c", "crop_store.h", "focus_sensor.c", "focus_star.c", "focus_body.c", "focus_far.c", "focus_bulb.c", "focus_sound.c", "focus_movie.c", "focus_ahead.c", "focus_clog2.c", "focus_clog2_curves.h", "focus_badge.c", "focus_models.c", "focus_auto.c", "focus_track.c", "focus_eye.c", "focus_buttons.c", "focus_own_pictures.h", "focus_limit.c", "focus_engine.c", "focus_tracker.c", "focus_memory.c", "focus_gate.c")
TOOL_NAMES = ("focus_bracket.py", HOOK_EXTENSION, LOG_EXTENSION, GATE_EXTENSION)
LISTS_HEADER = "focus-bracket-lists.h"

BASE = 0xE0000000
HOOKS = (  # va, length, original bytes, destination
    (0xE077176E, 12, "d4f8080101282ed0fff708fe", "focus_bracket_lock_entry"),
    (0xE03CD1EC, 8, "4ff00009d2f81809", "focus_bracket_shutter_rule_entry"),
    (0xE03AE882, 10, "d4f83425d2f8180978b1", "focus_bracket_drive_rule_entry"),
    (0xE03E4FCA, 10, "d4f83425d2f8980b0328", "focus_bracket_firing_entry"),
    (0xE07A48DA, 10, "36f006ff012813d1122c", "focus_bracket_drive_list_entry"),
    (0xE0B19B3C, 8, "2a46314640469847", "focus_bracket_menu_entry"),
    (0xE0C7D6C0, 10, "f5f6c2f108b127f02007", "focus_bracket_loop_entry"),
    (0xE0C98E34, 10, "0220fff77affd8f603f0", "focus_bracket_flash_entry"),
    (0xE0C9C210, 10, "2de9f0470024dff8e082", "focus_bracket_params_entry"),
    (0xE0C9CEB6, 10, "70b50d460646fff7eafa", "focus_bracket_row_entry"),
    (0xE0771662, 10, "61694ff0100c18292161", "focus_bracket_drive_entry"),
    (0xE0B44628, 8, "1d46ddf828801446", "focus_bracket_key_entry"),
    (0xE0B5D238, 8, "124d34b184f433f9", "focus_bracket_name_entry"),
    (0xE0B9622E, 10, "40f61301ae4d0026089f", "focus_bracket_info_key_entry"),
    (0xE08198A6, 10, "2de9f04f0d468bb00446", "focus_zebra_setting_entry"),
    (0xE01BDBA2, 10, "2de9ff410026dde90b54", "focus_zebra_width_entry"),
    (0xE01BDC16, 10, "38b50025049c40b10128", "focus_zebra_colour_entry"),
    (0xE038ABF4, 8, "b44202d04ff44070", "focus_long_limit_entry"),
    (0xE0C8D55C, 8, "2de9f04104467e4e", "focus_long_key_entry"),
    (0xE0C8D45C, 8, "10b50a99109818b9", "focus_wifi_speed_entry"),
    (0xE0C113C2, 12, "00232146f3f5e7fcb3f735f3", "focus_format_entry"),
    (0xE060086A, 10, "4ff00008d849d84e601a", "focus_subject_live_entry"),
    (0xE0AAB154, 8, "614e40f611018c42", "focus_subject_info_entry"),
    (0xE038AA00, 8, "009909b9e1680091", "focus_iso_auto_entry"),
    (0xE062DD60, 8, "bde8f041faf785bb", "focus_subject_icon_entry"),
    (0xE09F33EC, 8, "2de9ff4f142a83b0", "focus_menu_entry"),
    (0xE062DBD0, 8, "0cb1032802d00022", "focus_shutter_icon_entry"),
    (0xE026AD98, 8, "10b50446a548c069", "focus_picture_entry"),
    (0xE0C7DC86, 10, "6ff4804024f019fa38b3", "focus_bracket_hold_entry"),
    (0xE0A78ED0, 8, "0949024616480968", "focus_flash_sync_entry"),
    (0xE0CA9408, 8, "4346294a69462846", "focus_flash_time_entry"),
    (0xE0BA0D4C, 8, "b9f1000f05d00b23", "focus_flash_stack_row_entry"),
    (0xE0BA0D70, 8, "032f05d11a231e22", "focus_flash_row_entry"),
    (0xE0BAB740, 10, "616ca8f1c008fdf7d7ff", "focus_flash_orders_entry"),
    (0xE0BAB794, 10, "98f800000025c006aad5", "focus_flash_way_entry"),
    (0xE0CA92B6, 10, "c7f6c5f5d0f8fc0203e0", "focus_flash_ready_entry"),
    (0xE038AC70, 8, "2046bde8104029e7", "focus_fast_limit_entry"),
    (0xE03AEE82, 12, "304697f3a1fe012842d13ee0", "focus_fast_clamp_entry"),
    (0xE084EDE0, 8, "b0f5585f05d90020", "focus_fast_timing_entry"),
    (0xE084F120, 10, "b1f5585f03d8a7f347fe", "focus_fast_silent_entry"),
    (0xE084F276, 10, "b1f5585f0bd8a7f39cfd", "focus_fast_curtain_entry"),
    (0xE080C096, 10, "2de9f04706461f461546", "focus_fast_dark_entry"),
    (0xE080C308, 8, "2de9f0410f460546", "focus_fast_dark_row_entry"),
    (0xE05F7898, 8, "01ebc00000ebc400", "focus_zone_entry"),
    (0xE06D2170, 8, "0246d9f800004c46", "focus_zone_eye_entry"),
    (0xE019CCDC, 8, "b5f8ae00a4f85a06", "focus_zone_shown_entry"),
    (0xE07DB862, 10, "e24942f2c40249685050", "focus_stack_entry"),
    (0xE093D5FC, 8, "2de9ff4f0646adb0", "focus_star_jpeg_entry"),
    (0xE093DD96, 10, "33463a4629462046fff7", "focus_star_raw_entry"),
    (0xE0B16DA2, 10, "10b5fff7e9ff99f789f9", "focus_menu_shown_entry"),
    (0xE07F8EFC, 8, "2de9ff4f044683b0", "focus_frames_entry"),
    (0xE03E5C98, 10, "012081f8c900d4f83405", "focus_frames_card1_entry"),
    (0xE03E5FEE, 10, "009754f3e0fdd4f83415", "focus_frames_card2_entry"),
    (0xE0804380, 8, "e86b6060286ce060", "focus_merge_entry"),
    (0xE06F9CBC, 10, "2de9fc470446fff737fa", "focus_body_entry"),
    (0xE06D5B8E, 10, "38b50c46054645f063fc", "focus_bulb_dial_entry"),
    (0xE062C4C0, 8, "f0b50c468db00546", "focus_bulb_text_entry"),
    (0xE0C7DA28, 10, "2168d0f8600ec1f88800", "focus_far_shots_entry"),
    (0xE038A12A, 10, "2de9f8430446dff8d083", "focus_bulb_slower_entry"),
    (0xE0AB8012, 12, "0020019060880395adf80800", "focus_far_width_entry"),
    (0xE09BB716, 10, "a16803b02846bde8f043", "focus_far_pulses_entry"),
    (0xE0A2D0EA, 10, "3ff57dfb6068002802d0", "focus_far_restart_entry"),
    (0xE06F12C4, 8, "7cb50d46db490446", "focus_face_entry"),
    (0xE05F2158, 10, "2de9f0410024adf5d56d", "focus_face_key_entry"),
    (0xE05C0BEA, 10, "10b5c34c2068d0f84019", "focus_face_job_entry"),
    (0xE0B0BD6C, 8, "38b964f4aaf9a042", "focus_movie_limit_entry"),
    (0xE03D550C, 8, "2de9fc4799460700", "focus_movie_sample_entry"),
    (0xE08E1B9A, 10, "734a142838b5126813d0", "focus_movie_frames_entry"),
    (0xE04F5BE0, 8, "7af271fa4ff47a71", "focus_movie_left_entry"),
    (0xE036FA98, 8, "4159d4f844027f59", "focus_movie_split_entry"),
    (0xE0614D7E, 12, "d4f8f41632468e4304eb8601", "focus_movie_break_entry"),
    (0xE0627312, 10, "c0f85496c0f858860020", "focus_movie_raw_break_entry"),
    (0xE06236AE, 12, "09f101005fea00093ff404ae", "focus_movie_raw_lists_entry"),
    (0xE061025C, 10, "014608f10102d5f8080b", "focus_movie_sound_entry"),
    (0xE0610CB8, 10, "d4f8242b0146d4f8080b", "focus_movie_mute_entry"),
    (0xE07AFB4C, 8, "724ad16b022904d3", "focus_movie_told_entry"),
    (0xE041F27C, 8, "2de9f74f04468cb0", "focus_ahead_entry"),
    (0xE07EBE48, 8, "2de9fe4305461c46", "focus_ahead_next_entry"),
    (0xE08684BE, 10, "a06884f759fc012808d1", "focus_ahead_came_entry"),
    (0xE029AEF4, 10, "bc490128096881f8df00", "focus_half_entry"),
    (0xE029AF0A, 10, "b7490128096881f8e000", "focus_full_entry"),
    (0xE0AC000E, 10, "70b5054628f5f4fd0646", "focus_border_entry"),
    (0xE077295E, 12, "0948006800f58050d0f8141a", "focus_count_entry"),
    (0xE0721B9A, 10, "00f5e6620a6041f2cc12", "focus_clog2_entry"),
    (0xE0359398, 10, "28680168216041686160", "focus_colour_entry"),
    (0xE0C0AE86, 10, "204654f0d6fb54f002fc", "focus_clog2_list_entry"),
    (0xE0BC1DF2, 10, "70b50021784c0d462c34", "focus_clog2_text_entry"),
    (0xE069E748, 10, "2b68022b0ed0032b0fd0", "focus_clog2_label_entry"),
    (0xE08E2488, 10, "d4f8783153b1012b0ad0", "focus_clog2_play_entry"),
    (0xE026ADE4, 10, "70b5054692484ff0ff34", "focus_font_entry"),
    (0xE0A57ABE, 10, "e06d35f0c2fe21881422", "focus_models_start_entry"),
    (0xE0A57B60, 8, "35f083fe684e308b", "focus_models_result_entry"),
    (0xE0A31EE8, 8, "01254a4900243046", "focus_engine_between_entry"),
    (0xE093AAA4, 8, "2de9f04116460f46", "focus_tracker_caught_entry"),
    (0xE0A57DCE, 14, "35f01efda06840f6b831b2f5acf8", "focus_engine_start_entry"),
    (0xE0A721EE, 10, "12993daa399808441699", "focus_tracker_put_entry"),
    (0xE0BBEB30, 8, "3d48042301aa2146", "focus_models_page_entry"),
    (0xE026AD12, 10, "c849401e096b0a1d0b68", "focus_models_layout_entry"),
    (0xE0BBEAB6, 10, "019042f26d5221462846", "focus_models_people_entry"),
    (0xE0BBEB64, 8, "324b042233492068", "focus_models_rows_entry"),
    (0xE0BBEB70, 8, "3149042220680831", "focus_models_touch_entry"),
    (0xE0BBE9F0, 8, "022807d0032805d0", "focus_models_row_entry"),
    (0xE0BBEA7E, 10, "2868214689f701f46946", "focus_models_chosen_entry"),
    (0xE0BBE990, 8, "6846009118f4d2fe", "focus_models_pick_entry"),
    (0xE05EA196, 10, "2de9f0470025806e6e1e", "focus_auto_arrows_entry"),
    (0xE0986D8C, 8, "022a01d0032a0ad1", "focus_auto_frame_entry"),
    (0xE039BCAE, 12, "d4f8340514d08068aaf38ffc", "focus_track_method_entry"),
    (0xE06D5D6A, 10, "00220421684605f0fbfa", "focus_track_start_entry"),
    (0xE06D747A, 10, "7fb50446e54d02466946", "focus_track_button_entry"),
    (0xE06D76D0, 8, "24f49efbbde8ff81", "focus_track_released_entry"),
    (0xE06D5DF4, 10, "05f0e2fa6868d0f8101c", "focus_track_stopped_entry"),
    (0xE06D1860, 14, "00f50050d0f8981b29b9d0f82008", "focus_track_frame_entry"),
    (0xE05E86B8, 8, "cde9002102210290", "focus_track_follow_entry"),
    (0xE05ECA04, 8, "654a40f25a612046", "focus_track_shown_entry"),
    (0xE05ED9DC, 10, "dff8c0820027c4f85071", "focus_track_over_entry"),
    (0xE0A5624E, 12, "db2000bf002507464ff01009", "focus_track_count_entry"),
    (0xE0A5625C, 10, "4a4669462846d9f031f8", "focus_track_place_entry"),
    (0xE0B2F2F8, 8, "70b5102a06d21346", "focus_track_line_entry"),
    (0xE0B2F3C4, 8, "70b5182a0d460446", "focus_track_look_entry"),
    (0xE0A81D98, 12, "adf037fb42466946adf0f4fa", "focus_track_page_look_entry"),
    (0xE0A55CD6, 10, "2de9ff47002488460746", "focus_track_modes_entry"),
    (0xE0A566F8, 8, "2de9f74f0500f8b0", "focus_track_show_entry"),
    (0xE0A5B116, 10, "10b5c8280c4672d04adc", "focus_track_choose_entry"),
    (0xE0B5C6D2, 10, "10b57bf42dff022801d0", "focus_eye_blocked_entry"),
    (0xE0C43716, 10, "2de9f0410021f44af54c", "focus_buttons_list_entry"),
    (0xE0B9CD5E, 10, "2de9f041064615460024", "focus_buttons_drawn_entry"),
    (0xE0B9CAE4, 8, "0346e06900210fe0", "focus_buttons_guide_entry"),
    (0xE0C44E78, 8, "0568266a892d11d0", "focus_buttons_chosen_entry"),
    (0xE0729304, 8, "0346ac4810b50024", "focus_buttons_get_entry"),
    (0xE0A31578, 8, "70b50d46594c0146", "focus_limit_opener_entry"),
    (0xE0AB08D8, 10, "70b50d0003464ff00104", "focus_limit_open_entry"),
    (0xE0AB0A40, 8, "a34a10b500248832", "focus_limit_count_entry"),
    (0xE0AB0A6A, 10, "70b50025984c2a468834", "focus_limit_name_entry"),
    (0xE0AB0AB0, 8, "70b50025864c2a46", "focus_limit_picture_entry"),
    (0xE0AB0C7C, 8, "03280bd007280cd0", "focus_limit_set_entry"),
    (0xE0AB0CB0, 8, "10b50024032807d0", "focus_limit_get_entry"),
    (0xE0AB0F0E, 12, "fa4a10b50024214601eb8103", "focus_limit_help_entry"),
    (0xE0AB0B58, 8, "03460020002a05d0", "focus_limit_locked_entry"),
    (0xE0B164F6, 10, "442c4ff0010842f20207", "focus_buttons_invoke_entry"),
    (0xE07D43B6, 10, "904902460120012a4968", "focus_ahead_review_entry"),
    (0xE0724104, 8, "2de9f0410e463849", "focus_ahead_space_entry"),
)
LOG_HOOKS = ((0xE06F0408, 8, "2de9f84f04464068", "focus_burst_entry"),)
HOOKS += LOG_HOOKS if LOG else ()
GATE_HOOKS = (
    (0xE06E5A3A, 10, "286803213346c9a20090", "focus_gate_mode_entry"),
    (0xE034B098, 8, "0446d0f81c520321", "focus_gate_picture_entry"),
    (0xE0587FD8, 8, "10b572f007f20268", "focus_gate_reader_entry"),
    (0xE07F63FA, 10, "00eb001000eb40021e48", "focus_gate_size_entry"),
    (0xE03833F6, 10, "5d4b30b4443bdb681bb3", "focus_gate_raw_entry"),
    (0xE08EE79E, 10, "2de9f043984685b09146", "focus_gate_measure_entry"),
    (0xE0CF51DA, 10, "10b5cff674f20e2807d0", "focus_gate_photo_entry"),
    (0xE037D448, 8, "70b50b2a4ff47064", "focus_gate_shown_entry"),
    (0xE05007A2, 10, "d4f8b000adf818600297", "focus_gate_ring_entry"),
    (0xE038D098, 8, "70b54ff487535c10", "focus_gate_movie_entry"),
    (0xE08E1C26, 10, "38b5b0f5207f4e4b1b68", "focus_gate_play_entry"),
    (0xE03B28F4, 8, "b8f5805f25d04900", "focus_gate_encoder_entry"),
)
HOOKS += GATE_HOOKS if GATE else ()
# Pre-capture: a photo that is thrown away is not counted in "Total shots", one that is kept is counted when that is known (focus_ahead.c, focus_ahead_exposed
# and settle). For that alone, one time each: the hook on Canon's + 1, and the call that tells the camera the new number.
COUNT_ENTRIES = (0xE077295E, 0xE0C96F84)
API = (0xE077138B, 0xE077139B, 0xE07726B5, 0xE0CA211B, 0xE0CA2127, 0xE07D6929, 0xE0B9672D, 0xE07C8329, 0xE07545F5, 0xE0819A09)
# focus_store_api after its first word: the file calls, in order (crop_ratio.py STORE_API); None: the mod's own function.
STORE_API = (0xE07E1E4B, None, 0xE07E2111, 0xE07E2D6F, 0xE07E207D, 0xE07E1F0B, 0xE07F068B, 0xE07E283F, 0xE07F0719, 0xE07E40EF)
STORE_PATH = b"B:/R5FPS.CFG\0"
SYMBOLS = (*(h[3] for h in HOOKS), *(("focus_burst_step",) if LOG else ()), *(("focus_memory_step", "focus_memory_ask", "focus_memory_name", "focus_memory_areas") if MEMORY else ()), *(("focus_gate_mode", "focus_gate_picture", "focus_gate_reader", "focus_gate_size", "focus_gate_raw", "focus_gate_measure", "focus_gate_no_photo", "focus_gate_shown", "focus_gate_ring", "focus_gate_movie", "focus_gate_plays", "focus_gate_choose", "focus_gate_name") if GATE else ()), "focus_bracket_lock", "focus_bracket_row", "focus_bracket_params", "focus_bracket_timing", "focus_bracket_key",
           "focus_bracket_drive", "focus_bracket_info_key", "focus_zebra_setting", "focus_zebra_look", "focus_clog2_shown", "focus_badge_font", "focus_badge_picture", "focus_badge_text", "focus_clog2_base", "focus_colour_table", "focus_models_start", "focus_models_result", "focus_models_auto", "focus_models_picture", "focus_models_next", "focus_models_layout", "focus_models_rows", "focus_models_fifth", "focus_models_chosen", "focus_models_pick", "focus_models_seen", "focus_ahead_shown", "focus_buttons_get", "focus_buttons_shown", "focus_buttons_invoke", "focus_buttons_ahead", "focus_ahead_review", "focus_ahead_space", "focus_buttons_say", "focus_buttons_pictures", "focus_buttons_picture", "focus_buttons_icon", "focus_limit_open", "focus_limit_get", "focus_auto_library", "focus_auto_choose", "focus_auto_refused", "focus_auto_allowed", "focus_auto_lost", "focus_auto_people_only", "focus_auto_count", "focus_auto_priority", "focus_auto_taken_1_entry", "focus_auto_taken_2_entry", "focus_auto_runs", "focus_auto_hold", "focus_auto_runs_entry", "focus_auto_hold_entry", "focus_auto_frame", "focus_auto_arrows", "focus_track_method", "focus_track_start", "focus_track_button", "focus_track_released", "focus_track_stopped", "focus_track_begins", "focus_track_single", "focus_track_shown", "focus_eye_person", "focus_eye_target", "focus_eye_late", "focus_eye_followed", "focus_eye_found", "focus_eye_target_entry", "focus_eye_late_entry", "focus_eye_followed_entry", "focus_eye_found_entry", "focus_eye_first_entry", "focus_eye_look", "focus_eye_show", "focus_eye_choose", "focus_eye_blocked", "focus_track_over", "focus_track_place", "focus_track_line", "focus_track_look", "focus_track_show", "focus_track_choose", "focus_models_step", "focus_engine_start", "focus_engine_between", "focus_tracker_caught", "focus_engine_ended", "focus_engine_step", "focus_engine_name", "focus_engine_all_name", "focus_models_here", "focus_models_ready", "focus_tracker_ready", "focus_engine_newer", "focus_engine_wanted", "focus_tracker_row", "focus_tracker_plan", "focus_tracker_start", "focus_tracker_ended", "focus_tracker_take", "focus_tracker_put", "focus_tracker_follow", "focus_tracker_colour", "focus_tracker_follow_entry", "focus_tracker_colour_entry", "focus_tracker_step", "focus_tracker_name", "focus_models_choose", "focus_models_name", "focus_colour_step", "focus_colour_room", "focus_clog2_list", "focus_clog2_texts", "focus_clog2_label", "focus_zebra_name", "focus_zebra_step", "focus_sensor_step", "focus_sound_step", "focus_sensor_name", "focus_menu_open",
           "focus_long_key", "focus_fast_limit", "focus_zone", "focus_zone_eye", "focus_zone_shown", "focus_stack_chosen", "focus_flash_on", "focus_flash_orders", "focus_flash_sync", "focus_flash_ready", "focus_flash_way", "focus_flash_time", "focus_flash_refresh", "focus_format", "focus_subject_key", "focus_key_step", "focus_face", "focus_face_key", "focus_face_job", "focus_movie_sample", "focus_movie_limit", "focus_movie_frames", "focus_movie_left", "focus_movie_split", "focus_movie_break", "focus_movie_raw_break", "focus_movie_sound", "focus_ahead_burst", "focus_ahead_post", "focus_ahead_step", "focus_ahead_exposed", "focus_ahead_exposures", "focus_ahead_name", "focus_ahead_next", "focus_ahead_filling", "focus_ahead_quiet", "focus_ahead_half", "focus_ahead_full", "focus_subject_icon", "focus_shutter_icon", "focus_picture", "focus_iso_auto", "focus_menu_info", "focus_menu_ask", "focus_menu_shown", "focus_star", "focus_star_raw", "focus_frames", "focus_frames_format", "focus_body", "focus_bulb_dial", "focus_bulb_slower", "focus_bulb_refresh", "focus_bulb_text", "focus_far_reached", "focus_lens_step", "focus_far_choose", "focus_far_mark", "focus_far_shots", "focus_far_pulses", "focus_far_width", "focus_front_name",
           "focus_bracket_name",
           "focus_bracket_wait_bits", "focus_bracket_busy", "focus_bracket_let_go", "focus_bracket_step", "focus_store_step", "focus_store_api", "focus_bracket_api", "focus_bracket_state", "fb_rows", "fb_words")
STATE_BYTES = 4 * (8 + 9 + 23 + 64 + 2)

RECORDS = {0x00: 0xE1CD92D8, 0x41: 0xE1CDCE28}  # sequence ID -> record; its phase rows start at +0xDC
PHASES = ("ENTER", "AFTER", "CONTI", "AFTER", "EXIT", "CANCEL")
STEP = struct.Struct("<IIQQII")                 # handler, 0, predecessors, successors, name, 0
NOTHING = ()
# phase -> (LvNormal steps to drop, {FocusShift step to add, or step to extend: steps it must also wait for})
EDITS = {
    "ENTER": (("AeReCalcExposureParam_Kick",), {
        "AeLockForFocusShift": NOTHING,
        "LensEnterFocusShift": NOTHING,
        "LvAfFocusShiftStartPosition": ("LensEnterFocusShift", "LvStop"),
        "LensFocusShiftGetFirstAv": ("LvAfFocusShiftStartPosition",),
        "AeReCalcExposureParam": ("AeLockForFocusShift", "LensFocusShiftGetFirstAv"),
        "PoCreateJob": ("AeReCalcExposureParam",),
        "LensNotifyReleaseEmdPrecision": ("LensEnterFocusShift",),
        "MechaReleaseStart_Kick": ("AeReCalcExposureParam",),  # do not hold the armed shutter while the lens moves
    }),
    "AFTER": (("AeReCalcExposureParam_Check",), {
        "LvAfFocusShiftNextPosition": ("ShootTransendCheck",),
        "LensFocusShiftGetNewAv": ("LvAfFocusShiftNextPosition",),
        "AeUpdateExposureCompensationApex": ("LensFocusShiftGetNewAv",),
        # Live view restarts while the lens moves, with the exposure of the frame just taken: it copies that before the new one is written.
        "AeReCalcOrLockExposureParam": ("AeUpdateExposureCompensationApex", "LvAeGetSimpleLvAv"),
        "LvAfPredictDriveStartForLv": ("LvAfFocusShiftNextPosition",),  # one focus drive at a time
        "PoEventShootEnd": ("AeReCalcOrLockExposureParam",),
    }),
    "CONTI": (("AeReCalcExposureParam_Kick",), {}),
    "EXIT": ((), {
        "AeLockCancelForFocusShift": NOTHING,
        "AeClearExposureCompensationApex": ("AeLockCancelForFocusShift",),
        "PoFocusShiftEnd": NOTHING,
        "LensExitFocusShift": ("LensReleaseEnd",),
    }),
    "CANCEL": ((), {"LensExitFocusShift": NOTHING}),
}


def admit_choice(choice: str | None) -> str:
    choice = OFF if choice is None else choice
    if choice not in CHOICES:
        raise ValueError(f"unknown {FLAG} {choice!r}; choose one of {', '.join(CHOICES)}")
    return choice


def enabled(choice: str) -> bool:
    return choice != OFF


def facts(choice: str) -> dict:
    if not enabled(admit_choice(choice)):
        raise ValueError(f"focus bracket facts need {FLAG} {MECHANICAL}")
    return {"choice": choice, "sequence": "0x41", "writes_camera_state": False, "hardware_verified": False}


def name_at(rom: bytes, va: int) -> str:
    raw = rom[va - BASE:rom.index(b"\0", va - BASE)]
    if not re.fullmatch(rb"\w{4,}", raw):
        raise ValueError(f"focus bracket: no step name at {hex(va)}")
    return raw.decode()


def phase_row(rom: bytes, sequence: int, phase: str) -> tuple[int, int, int]:
    """(first step, count, name) of Canon's phase, checked against the name it must have."""
    record = RECORDS[sequence] - BASE
    if struct.unpack_from("<I", rom, record)[0] != sequence:
        raise ValueError("focus bracket: sequence record")
    first, count, name = struct.unpack_from("<3I", rom, record + 0xDC + 12 * PHASES.index(phase))
    if name_at(rom, name) != {0x00: "LvNormal_", 0x41: "LvFocusShift_"}[sequence] + phase:
        raise ValueError(f"focus bracket: {hex(sequence)} {phase} is not the expected list")
    return first, count, name


def graph(rom: bytes, sequence: int, phase: str) -> dict:
    """step name -> (handler, names it waits for, name pointer), in ROM order; both link directions checked."""
    first, count, _ = phase_row(rom, sequence, phase)
    rows = [STEP.unpack_from(rom, first - BASE + STEP.size * i) for i in range(count)]
    names = [name_at(rom, r[4]) for r in rows]
    if len(set(names)) != count or any(r[1] or r[5] or not r[0] & 1 for r in rows):
        raise ValueError(f"focus bracket: {phase} steps")
    for i, a in enumerate(rows):
        if a[2] >> count or a[3] >> count or any((a[3] >> j & 1) != (rows[j][2] >> i & 1) for j in range(count)):
            raise ValueError(f"focus bracket: {phase} links")
    return {n: (r[0], {names[j] for j in range(count) if r[2] >> j & 1}, r[4]) for n, r in zip(names, rows)}


def ancestors(g: dict) -> dict:
    """name -> every step that must finish first; a cycle would hang the camera."""
    done: dict = {}

    def visit(n, path):
        if n in path:
            raise ValueError(f"focus bracket: cycle at {n}")
        if n not in done:
            done[n] = set().union(*({p} | visit(p, path | {n}) for p in g[n][1]))
        return done[n]

    for n in g:
        visit(n, frozenset())
    return done


def lost_order(original: dict, merged: dict) -> list:
    """Pairs (first, then) the original guarantees and the merged list does not."""
    old, new = ancestors(original), ancestors(merged)
    return [(p, n) for n in old if n in new for p in sorted(old[n]) if p in new and p not in new[n]]


def merge(normal: dict, focus: dict, drop: tuple, add: dict) -> dict:
    out = {n: (h, set(before) - set(drop), p) for n, (h, before, p) in normal.items() if n not in drop}
    for n, before in add.items():
        if n not in out:
            out[n] = (focus[n][0], set(), focus[n][2])
        out[n][1].update(before)
    if len(out) > 64 or not all(b <= out.keys() for _, b, _ in out.values()):
        raise ValueError("focus bracket: merged list")
    if lost_order(normal, out):
        raise ValueError("focus bracket: the merged list loses an ordering of LvNormal")
    return out


def pack(g: dict) -> bytes:
    bit = {n: 1 << i for i, n in enumerate(g)}
    return b"".join(STEP.pack(h, 0, sum(bit[p] for p in before), sum(bit[m] for m in g if n in g[m][1]), name, 0)
                    for n, (h, before, name) in g.items())


def merged_lists(rom: bytes) -> dict:
    """phase -> (packed steps, step count, Canon's name pointer of the FocusShift phase)."""
    out = {}
    for phase, (drop, add) in EDITS.items():
        for sequence in RECORDS:  # the packer must reproduce Canon's own lists byte for byte
            first, count, _ = phase_row(rom, sequence, phase)
            if pack(graph(rom, sequence, phase)) != rom[first - BASE:first - BASE + STEP.size * count]:
                raise ValueError(f"focus bracket: {phase} does not round-trip")
        g = merge(graph(rom, 0x00, phase), graph(rom, 0x41, phase), drop, add)
        out[phase] = pack(g), len(g), phase_row(rom, 0x41, phase)[2]
    return out


def lists_header(rom: bytes) -> str:
    """fb_words and fb_rows for focus_bracket.c, one row per phase in Canon's order."""
    data, start, lists = b"", {}, merged_lists(rom)
    for phase, (steps, _, _) in lists.items():
        start[phase] = len(data) // 4
        data += steps
    words = struct.unpack(f"<{len(data) // 4}I", data)
    rows = [f"{{(uint32_t)(uintptr_t)&fb_words[{start[p]}],{lists[p][1]}u,{hex(lists[p][2])}u}}" for p in PHASES]
    return (
        "/* Generated from the selected ROM; never commit. */\n"
        f"const uint32_t fb_words[{len(words)}] DATA __attribute__((aligned(8))) = {{\n"
        + "".join(",".join(hex(w) + "u" for w in words[i:i + 8]) + ",\n" for i in range(0, len(words), 8))
        + "};\nconst struct fb_row fb_rows[FB_PHASES] DATA = {\n" + ",\n".join(rows) + "\n};\n"
    )


def check_hooks(hooks: list[dict], *, selected: bool) -> None:
    names = {h[3] for h in HOOKS}
    found = sorted((int(h["va"], 16), h["length"], h["original_hex"].lower(), h["destination"])
                   for h in hooks if h["destination"] in names)
    if found != (sorted(HOOKS) if selected else []):
        raise ValueError(f"focus bracket hook inventory disagrees with {FLAG}")


def verify_linked(data: bytes, symbols: dict, sizes: dict, t: dict, hooks: list[dict], rom: bytes, *,
                  minimum_user_left: int, remaining_user_bytes: int) -> dict:
    """Check the finalized image; return the linked record."""
    missing = [n for n in SYMBOLS if n not in symbols]
    if missing:
        raise ValueError("focus bracket symbols missing from opt-in build: " + ", ".join(missing))
    if remaining_user_bytes < minimum_user_left:
        raise ValueError("focus bracket Canon heap floor")
    check_hooks(hooks, selected=True)
    state = symbols["focus_bracket_state"]
    if state % 4 or sizes.get("focus_bracket_state") != STATE_BYTES or not (
            symbols["_bss_start"] <= state <= state + STATE_BYTES <= symbols["_bss_objects_end"]):
        raise ValueError("focus_bracket_state outside owned BSS")
    for name in SYMBOLS:
        if name != "focus_bracket_state" and not (
                symbols["_resident_start"] <= symbols[name] < symbols["_resident_data_end"]):
            raise ValueError(name + " outside resident initialized section")
    at = lambda name: symbols["_resident_load_offset"] + symbols[name] - symbols["_resident_start"]
    if struct.unpack_from(f"<{len(API)}I", data, at("focus_bracket_api")) != API:
        raise ValueError("linked focus bracket API table mismatch")
    own = lambda v: v & 1 and symbols["_resident_start"] <= v < symbols["_resident_data_end"]
    idle, *calls = struct.unpack_from(f"<{1 + len(STORE_API)}I", data, at("focus_store_api"))
    if not own(idle) or any(not own(got) if want is None else got != want for got, want in zip(calls, STORE_API)) or (
            data.count(STORE_PATH) != 1):
        raise ValueError("focus bracket: the settings file's calls or name differ")
    for va, length, before, name in HOOKS:
        if data.count(struct.pack("<3I", va, symbols[name] | 1, length) + bytes.fromhex(before)) != 1:
            raise ValueError(f"focus bracket: the patch record of {hex(va)} differs")
    lists = merged_lists(rom)
    for i, phase in enumerate(PHASES):
        first, count, name = struct.unpack_from("<3I", data, at("fb_rows") + 12 * i)
        steps, expected, expected_name = lists[phase]
        offset = at("fb_words") + first - symbols["fb_words"]
        if first % 8 or (count, name) != (expected, expected_name) or data[offset:offset + len(steps)] != steps:
            raise ValueError(f"focus bracket: linked {phase} list differs")
    return {**t, "state_address": state, "steps": {p: v[1] for p, v in lists.items()},
            "lists_sha256": hashlib.sha256(b"".join(v[0] for v in lists.values())).hexdigest(),
            "remaining_user_bytes": remaining_user_bytes}
