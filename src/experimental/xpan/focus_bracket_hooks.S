/* Opt-in --focus-bracket: the windows of focus_bracket.h. Each replays the instructions it replaced. */
.syntax unified
.cpu cortex-a9
.thumb
.section .resident_text,"ax",%progbits
.macro entry name
.balign 4
.global \name
.type \name,%function
.thumb_func
\name:
.endm

/* E077176E, 12 bytes: ldr.w r0,[r4,#0x108]; cmp r0,#1; beq E07717D4; bl E077138A
 * then E077177A: cbnz r0,E07717D4 (electronic); b E0771794 (Canon's choice by the shutter setting).
 * r4 is the context, r7 the shooting mode, r2 is live. */
entry focus_bracket_lock_entry
 ldr.w r0,[r4,#0x108]
 cmp r0,#1
 beq 1f
 push {r0-r3,r12,lr}
 mov r0,r4
 mov r1,r7
 bl focus_bracket_lock
 str r0,[sp]
 pop {r0-r3,r12,lr}
 cbz r0,2f
1:
 ldr pc,=0xe07717d5
2:
 ldr pc,=0xe0771795

/* E03CD1EC, 8 bytes: mov.w sb,#0; ldr.w r0,[r2,#0x918], then cbnz r0,E03CD258 (electronic). r0 is reloaded at E03CD1F6. */
entry focus_bracket_shutter_rule_entry
 mov.w r9,#0
 ldr pc,=0xe03cd1f7

/* E03AE882, 10 bytes: ldr.w r2,[r4,#0x534]; ldr.w r0,[r2,#0x918]; cbz r0,E03AE8AC. Always as without bracketing;
 * r0 is reloaded there and r1 before each use. */
entry focus_bracket_drive_rule_entry
 ldr.w r2,[r4,#0x534]
 ldr pc,=0xe03ae8ad

/* E03E4FCA, 10 bytes: ldr.w r2,[r4,#0x534]; ldr.w r0,[r2,#0xb98]; cmp r0,#3, then beq E03E500A ("off").
 * r4 is Canon's settings store + 0x3000, r2 the settings: +8 shooting mode, +0x918 bracketing (property 0x8002006D),
 * +0xB98 shutter type, 3 electronic; [r4+0x5b8]: high-resolution shot on, 1 (property 0x800000E1). r0 and r3 are dead.
 * All of Canon's checks up to E03E4FF6, without bracketing (outside bulb) and, with the switch and a flash, without those two. */
entry focus_bracket_firing_entry
 ldr.w r2,[r4,#0x534]
 ldr.w r3,[r4,#0x5b8]
 ldr r3,[r3]
 ldr.w r0,[r2,#0xb98]
 cmp r0,#3
 it ne
 cmpne r3,#1
 bne 3f
 ldr r3,=focus_bracket_state
 ldr r3,[r3,#72]  /* options */
 lsrs r3,r3,#11   /* FB_FLASH_SHIFT */
 beq 2f
 ldr r3,=0x1259c  /* FB_CTX_SLOT */
 ldr r3,[r3]
 cmp r3,#0
 beq 2f
 ldrb.w r3,[r3,#0x264] /* FB_CTX_EXTERNAL: a flash is attached and on */
 cmp r3,#0
 beq 2f
 ldr r3,[r2,#8]
 cmp r3,#3        /* P, Tv, Av, M */
 bls 3f
 cmp r3,#0x37     /* Fv */
 bne 2f
3:
 ldr.w r0,[r2,#0x918]
 cmp r0,#1
 bne 1f
 ldr r0,[r2,#8]
 cmp r0,#4
 beq 2f
1:
 ldrb.w r0,[r2,#0x4ec]
 cbnz r0,2f
 ldr.w r0,[r2,#0x4f4]
 cmp r0,#4
 beq 2f
 ldr pc,=0xe03e4ff7
2:
 ldr pc,=0xe03e500b
1:
 ldr pc,=0xe03e4fd7

/* E07A48DA, 10 bytes: bl E07DB6EA (bracketing on?); cmp r0,#1; bne E07A490A (allowed); cmp r4,#0x12, then beq "refused".
 * r4 is the drive mode asked about; r0-r3, r12, lr are dead. */
entry focus_bracket_drive_list_entry
 cmp r4,#4
 beq 1f
 cmp r4,#5
 beq 1f
 cmp r4,#0x12
 beq 1f
 ldr r3,=0xe07db6eb
 blx r3
 cmp r0,#1
 bne 1f
 cmp r4,#0x12
 ldr pc,=0xe07a48e5
1:
 ldr pc,=0xe07a490b

/* E0B19B3C, 8 bytes: mov r2,r5; mov r1,r6; mov r0,r8; blx r3. r3 is one of the menu line's conditions, r7 the line's
 * record, which starts with its number. */
entry focus_bracket_menu_entry
 ldr r12,=0xe0a8947d
 cmp r3,r12
 bne 1f
 ldr r0,[r7]
 cmp.w r0,#0x118
 beq 2f
1:
 mov r2,r5
 mov r1,r6
 mov r0,r8
 blx r3
2:
 ldr pc,=0xe0b19b45

/* E0C9CEB6, 10 bytes: push {r4,r5,r6,lr}; mov r5,r1; mov r6,r0; bl E0C9C494. r0 sequence, r1 phase. */
entry focus_bracket_row_entry
 push {r0,r1,r2,lr}
 bl focus_bracket_row
 cbz r0,1f
 add sp,#12
 pop {pc}
1:
 pop {r0,r1,r2,lr}
 push {r4,r5,r6,lr}
 mov r5,r1
 mov r6,r0
 ldr r3,=0xe0c9c495
 blx r3
 ldr pc,=0xe0c9cec1

/* E0C9C210, 10 bytes: push.w {r4-r10,lr}; movs r4,#0; ldr.w r8,=E1CD92D8. r0 sequence, r1 shutter mode.
 * r2 a third key. The caller gets the block focus_bracket_params returns, or for 0 Canon's own. */
entry focus_bracket_params_entry
 push {r0-r3,r12,lr}
 bl focus_bracket_params
 cbz r0,1f
 add sp,#20
 pop {pc}
1:
 pop {r0-r3,r12,lr}
 b.w focus_bracket_timing

/* E0C7D6C0, 10 bytes: bl E0772A48; cbz r0,E0C7D6CA; bic.w r7,r7,#0x20. r7: wait bits; r0-r3, r12, lr are dead. */
entry focus_bracket_loop_entry
 ldr r3,=0xe0772a49
 blx r3
 cbz r0,1f
 bic.w r7,r7,#0x20
1:
 bl focus_bracket_wait_bits
 orrs r7,r7,r0
 ldr pc,=0xe0c7d6cb

/* E0C7DC86, 10 bytes: mvn r0,#0x4000; bl E0CA20C0 (0: the lens cannot go further); cbz r0,E0C7DCE0 (end the stack).
 * Only reached while bracketing; r0-r3, r12, lr are dead. */
entry focus_bracket_hold_entry
 bl focus_bracket_let_go
 cbnz r0,1f
 mvn r0,#0x4000
 ldr r3,=0xe0ca20c1
 blx r3
 cbz r0,1f
 ldr pc,=0xe0c7dc91
1:
 ldr pc,=0xe0c7dce1

/* E0C7DA28, 10 bytes: ldr r1,[r4]; ldr r0,[r0,#0xe60]; str r0,[r1,#0x88]: Number of shots to the release manager. r0-r3, r12, lr are dead behind it. */
entry focus_far_shots_entry
 ldr r0,[r0,#0xe60]
 bl focus_far_shots
 ldr r1,[r4]
 str r0,[r1,#0x88]
 ldr pc,=0xe0c7da33

/* E0AB8012, 12 bytes: movs r0,#0; str r0,[sp,#4]; ldrh r0,[r4,#2]; str r5,[sp,#0xc]; strh.w r0,[sp,#8]. The move before the first photo, to the
 * autofocus: {width, aperture, callback} at sp + 4. r4: the user's width, a byte, and the aperture. Canon puts 0 for the width. r0-r3, r12, lr are dead. */
entry focus_far_width_entry
 ldrb r0,[r4]
 bl focus_far_width
 str r0,[sp,#4]
 ldrh r0,[r4,#2]
 str r5,[sp,#0xc]
 strh.w r0,[sp,#8]
 ldr pc,=0xe0ab801f

/* E0A2D0EA, 10 bytes: bl E076C7E8 (LensIf_ResetFpc: the lens counts from 0); ldr r0,[r4,#4]; cmp r0,#0; beq E0A2D0FA; then that is called. */
entry focus_far_restart_entry
 bl focus_far_restart
 ldr r3,=0xe076c7e9
 blx r3
 ldr r0,[r4,#4]
 cbz r0,1f
 ldr pc,=0xe0a2d0f5
1:
 ldr pc,=0xe0a2d0fb

/* E09BB716, 10 bytes: ldr r1,[r4,#8]; add sp,#0xc; mov r0,r5; pop {r4-r9,lr}; then Canon moves the lens by r0. r4: {width, aperture, callback}. */
entry focus_far_pulses_entry
 mov r0,r5
 ldr r1,[r4]
 bl focus_far_pulses
 ldr r1,[r4,#8]
 add sp,sp,#0xc
 pop {r4-r9,lr}
 ldr pc,=0xe09bb721

/* E0C98E34, 10 bytes: movs r0,#2; bl E0C98D2E; bl E0770E44. r1: Canon's "strobo busy"; r0, r2, r3, r12, lr are dead. */
entry focus_bracket_flash_entry
 mov r0,r1
 bl focus_bracket_busy
 mov r1,r0
 movs r0,#2
 ldr r3,=0xe0c98d2f
 blx r3
 ldr r3,=0xe0770e45
 blx r3
 ldr pc,=0xe0c98e3f
/* Canon's E0C9C210 from its start, past the hook above. */
entry focus_bracket_timing
 push.w {r4-r10,lr}
 movs r4,#0
 ldr r8,=0xe1cd92d8
 ldr pc,=0xe0c9c21b

/* E0771662, 10 bytes: ldr r1,[r4,#0x14]; mov.w ip,#0x10; cmp r1,#0x18; str r1,[r4,#0x10], then bhs on the flags.
 * r4 is the context: +0x14 the user's drive mode, +0x10 the one in use. r0 and r3 are live. */
entry focus_bracket_drive_entry
 push {r0,r2,r3,lr}
 ldr r0,[r4,#0x14]
 bl focus_bracket_drive
 mov r1,r0
 pop {r0,r2,r3,lr}
 mov.w r12,#0x10
 str r1,[r4,#0x10]
 cmp r1,#0x18
 ldr pc,=0xe077166d

/* E0B44628, 8 bytes: mov r5,r3; ldr.w r8,[sp,#0x28]; mov r4,r2. r2 is the event; r0, r1, r12 and lr are dead. */
entry focus_bracket_key_entry
 mov r5,r3
 ldr.w r8,[sp,#0x28]
 mov r4,r2
 ldr r12,=0x1000000e
 cmp r2,r12
 bne 1f
 push {r2,r3}
 bl focus_bracket_key
 pop {r2,r3}
1:
 ldr pc,=0xe0b44631

/* E0B5D238, 8 bytes: ldr r5,[pc,#72] (= E1D3A340); cbz r4,E0B5D24A; bl E07E14A6 (language, used at E0B5D240).
 * r4 is the string's number; from E0B5D24C on it is the text. */
entry focus_bracket_name_entry
 mov r0,r4
 bl focus_bracket_name
 cbz r0,1f
 mov r4,r0
 ldr pc,=0xe0b5d24d
1:
 ldr r5,=0xe1d3a340
 cbz r4,2f
 ldr r3,=0xe07e14a7
 blx r3
 ldr pc,=0xe0b5d241
2:
 ldr pc,=0xe0b5d24b

/* E0B9622E, 10 bytes: movw r1,#0x813; ldr r5,=0x36454; movs r6,#0; ldr r7,[sp,#0x20]. r2 is the event; r0 and r3 are live. */
entry focus_bracket_info_key_entry
 ldr r12,=0x1000000e
 cmp r2,r12
 bne 1f
 push {r0,r2,r3,lr}
 bl focus_bracket_info_key
 pop {r0,r2,r3,lr}
1:
 movw r1,#0x813
 ldr r5,=0x36454
 movs r6,#0
 ldr r7,[sp,#0x20]
 ldr pc,=0xe0b96239

/* E08198A6, 10 bytes: push.w {r4-r11,lr}; mov r5,r1; sub sp,#0x2c; mov r4,r0. r0 the setting, r1 the display, r2 the live view
 * state, r3 "movie", which is used in one test only (E08198F8). */
entry focus_zebra_setting_entry
 push {r0-r3,r12,lr}
 mov r1,r3
 bl focus_zebra_setting
 str r0,[sp,#12]
 pop {r0-r3,r12,lr}
 push.w {r4-r11,lr}
 mov r5,r1
 sub sp,#0x2c
 mov r4,r0
 ldr pc,=0xe08198b1

/* E01BDBA2, 10 bytes: push.w {r0-r8,lr}; movs r6,#0; ldrd r5,r4,[sp,#0x2c]. The second word on the stack is the width; r12 is dead. */
entry focus_zebra_width_entry
 push {r0-r3,r12,lr}
 bl focus_zebra_look
 str r0,[sp,#16]
 pop {r0-r3,r12,lr}
 cmp.w r12,#0
 beq 1f
 and r12,r12,#7
 str.w r12,[sp,#4]
1:
 push.w {r0-r8,lr}
 movs r6,#0
 ldrd r5,r4,[sp,#0x2c]
 ldr pc,=0xe01bdbad

/* E01BDC16, 10 bytes: push {r3,r4,r5,lr}; movs r5,#0; ldr r4,[sp,#0x10]; cbz r0,E01BDC30; cmp r0,#1.
 * r2 Y, r3 Cb, on the stack (r4 from here) Cr; r12 is dead. */
entry focus_zebra_colour_entry
 push {r0-r3,r12,lr}
 bl focus_zebra_look
 str r0,[sp,#16]
 pop {r0-r3,r12,lr}
 push {r3,r4,r5,lr}
 movs r5,#0
 ldr r4,[sp,#0x10]
 cmp.w r12,#0
 beq 1f
 ubfx r2,r12,#24,#8
 ubfx r3,r12,#16,#8
 ubfx r4,r12,#8,#8
1:
 cbz r0,2f
 cmp r0,#1
 ldr pc,=0xe01bdc21
2:
 ldr pc,=0xe01bdc31

/* E038ABF4, 8 bytes: cmp r4,r6; beq E038ABFE; mov.w r0,#0x300 (then b E038AB9A). r4 is the slowest Tv: go on as for bulb. */
entry focus_long_limit_entry
 push {r0,r1}
 ldr r0,=focus_bracket_state
 ldr r0,[r0,#72]  /* options */
 lsls r0,r0,#29   /* FB_NO_LONG */
 pop {r0,r1}
 bpl 1f
 cmp r4,r6
 beq 1f
 mov.w r0,#0x300
 ldr pc,=0xe038abfd
1:
 ldr pc,=0xe038abff

/* E0C8D45C, 8 bytes: push {r4,lr}; ldr r1,[sp,#0x28]; ldr r0,[sp,#0x40]; cbnz r0,E0C8D46C. r1 the temperature, r0 Canon's Wi-Fi setting.
 * With Wi-Fi on Canon takes the battery table for frost, which has no full speed (12/s) at all. From 10 degrees up: its table for the cold,
 * one step stricter than without Wi-Fi. Below 10 degrees as Canon. */
entry focus_wifi_speed_entry
 push {r4,lr}
 ldr r1,[sp,#0x28]
 ldr r0,[sp,#0x40]
 cbz r0,1f
 sxtb r0,r1
 cmp r0,#10
 blt 2f
 ldr pc,=0xe0c8d481
2:
 ldr pc,=0xe0c8d46d
1:
 ldr pc,=0xe0c8d465

/* E0C8D55C, 8 bytes: push.w {r4-r8,lr}; mov r4,r0; ldr r6,=0x202f4. r0 the key; r1-r3 are loaded later. */
entry focus_long_key_entry
 push {r4-r8,lr}
 bl focus_long_key
 mov r4,r0
 ldr r6,=0x202f4
 ldr pc,=0xe0c8d565

/* E0C113C2, 12 bytes: movs r3,#0; mov r1,r4; bl E0A04D98 (FormatDrive); bl E07C4A38. r0 the card, r2 the callback, r4 low level. */
entry focus_format_entry
 mov r1,r4
 bl focus_format
 ldr r3,=0xe07c4a39
 blx r3
 ldr pc,=0xe0c113cf

/* E060086A, 10 bytes: mov.w r8,#0; ldr r1,=0x10000018; ldr r6,=0x16ad0; subs r0,r4,r1 (then cmp r4,r1). r4 the event,
 * r10 the window; r0-r3 are free. */
entry focus_subject_live_entry
 mov r0,r4
 mov r1,r10
 bl focus_subject_key
 mov.w r8,#0
 ldr r1,=0x10000018
 ldr r6,=0x16ad0
 subs r0,r4,r1
 ldr pc,=0xe0600875

/* E0AAB154, 8 bytes: ldr r6,=0x22d9c; movw r1,#0x811; cmp r4,r1. The flags are used after the return. r4 and r0-r3 as above. */
entry focus_subject_info_entry
 mov r0,r4
 movs r1,#0
 bl focus_subject_key
 ldr r6,=0x22d9c
 movw r1,#0x811
 cmp r4,r1
 ldr pc,=0xe0aab15d

/* E038AA00, 8 bytes: ldr r1,[sp]; cbnz r1,E038AA08; ldr r1,[r4,#12]; str r1,[sp]. The new ISO; r0 the context, needed after,
 * r4 clicks/ISO/highest/lowest, r6 movie; r1-r3 are free. */
entry focus_iso_auto_entry
 ldr r1,[sp]
 cbnz r1,1f
 push {r0,r7}
 mov r1,r0
 mov r0,r4
 mov r2,r6
 bl focus_iso_auto
 mov r1,r0
 pop {r0,r7}
 str r1,[sp]
1:
 ldr pc,=0xe038aa09

/* E062DD60, 8 bytes: pop.w {r4-r8,lr}; b.w E0628472. Canon's way to the drawing of item 0x126 (rule 0x8A), the only one: r0 the window, r1 draw anyway. */
entry focus_subject_icon_entry
 pop.w {r4,r5,r6,r7,r8,lr}
 push {r0,r1,r4,lr}
 bl focus_subject_icon
 cmp r0,#0
 pop.w {r0,r1,r4,lr}
 beq 1f
 bx lr
1:
 ldr pc,=0xe0628473

/* E09F33EC, 8 bytes: push.w {r0-r11,lr}; cmp r2,#0x14; sub sp,#0xc. The callback of a menu page: r0 the window, r2 the event. The flags are used
 * after the return; r12 is free. */
entry focus_menu_entry
 ldr r12,=0x1000000e
 cmp r2,r12
 bne 1f
 push {r0-r3,r12,lr}
 bl focus_menu_info
 cmp r0,#0
 pop {r0-r3,r12,lr}
 beq 1f
 movs r0,#0
 bx lr
1:
 push.w {r0-r11,lr}
 cmp r2,#0x14
 sub sp,#0xc
 ldr pc,=0xe09f33f5

/* E062DBD0, 8 bytes: cbz r4,.; cmp r0,#3; beq .; movs r2,#0. r4: the item may be seen, r5 the window, r0 the shutter mode just read. */
entry focus_shutter_icon_entry
 cbz r4,1f
 mov r1,r0
 mov r0,r5
 bl focus_shutter_icon
 cbz r0,1f
 ldr pc,=0xe062dbdd
1:
 movs r2,#0
 ldr pc,=0xe062dbd9

/* E026AD98, 8 bytes: push {r4,lr}; mov r4,r0; ldr r0,=0x68d0; ldr r0,[r0,#0x1c]. r0 the picture; returns its drawing. */
entry focus_picture_entry
 push {r4,lr}
 mov r4,r0
 bl focus_picture
 cbz r0,1f
 pop {r4,pc}
1:
 ldr r0,=0x68d0
 ldr r0,[r0,#0x1c]
 ldr pc,=0xe026ada1

/* E0A78ED0, 8 bytes: ldr r1,=0x518c; mov r2,r0; ldr r0,=-0x7800; ldr r1,[r1]. r1 the shutter setting: 0 and 2 replace r0 after the return,
 * any other gives it back. */
entry focus_flash_sync_entry
 ldr r1,=0x518c
 mov r2,r0
 ldr r1,[r1]
 ldr r0,=0xffff8800
 cmp r1,#3
 bne 1f
 push {r1-r4,r12,lr}
 mov r0,lr
 bl focus_flash_sync
 pop {r1-r4,r12,lr}
1:
 ldr pc,=0xe0a78ed9

/* E0CA92B6, 10 bytes: bl E0770E44; ldr.w r0,[r0,#0x2fc]; b E0CA92C8. r4 the shot + 0x88, r7 the job, at sp the message; r0-r3, r12, lr are dead. */
entry focus_flash_ready_entry
 sub.w r0,r4,#0x88
 mov r1,sp
 bl focus_flash_ready
 ldr r3,=0xe0770e45
 blx r3
 ldr.w r0,[r0,#0x2fc]
 ldr pc,=0xe0ca92c9

/* E0BAB794, 10 bytes, getting the flash ready in normal sync: ldrb.w r0,[r8]; movs r5,#0; lsls r0,r0,#27; bpl E0BAB6F4. Bit 4: the contact failed;
 * then Canon goes on with r5 = 3. r4, r6-r8 are live; r0-r3, r12, lr are dead. */
entry focus_flash_way_entry
 ldrb.w r0,[r8]
 ubfx r0,r0,#4,#1
 bl focus_flash_way
 movs r5,#0
 cbnz r0,1f
 ldr pc,=0xe0bab6f5
1:
 ldr pc,=0xe0bab79f

/* E0BAB740, 10 bytes, getting the flash ready: ldr r1,[r4,#0x44]; sub.w r8,r8,#0xc0; bl E0BA96F8, which chooses the orders the flash is told with (D900381C).
 * r5: the way of firing, 3 on the signal. If the setting asks for it, do its first steps here and enter it where it goes on for a flash without the newer orders. */
entry focus_flash_orders_entry
 ldr r1,[r4,#0x44]
 sub.w r8,r8,#0xc0
 cmp r5,#3
 bne 1f
 push {r0-r3}
 bl focus_flash_orders
 cmp r0,#0
 pop {r0-r3}
 beq 1f
 ldr r12,=0xffa0
 ldr.w r12,[r12,#0x2c]
 cmp.w r12,#0
 beq 1f
 ldr lr,=0xe0bab74b
 push {r4-r8,lr}
 ldr r5,=0xffa0
 mov r4,r1
 mov r1,r12
 mov r6,r2
 mov r7,r3
 str r0,[r5,#8]
 ldr r0,=0xd900381c
 ldr pc,=0xe0ba9753
1:
 ldr lr,=0xe0bab74b
 ldr pc,=0xe0ba96f9

/* E0BA0D4C, 8 bytes, the row Flash firing of External Speedlite control: cmp.w r9,#0; beq E0BA0D5E; movs r3,#0xb.
 * r9: focus bracketing; 0xb: that reason for a grey row. It stays in Bulb, where the firing rule keeps the flash off too. r0-r3, r12, lr are dead. */
entry focus_flash_stack_row_entry
 cmp.w r9,#0
 beq 1f
 ldr r0,=0x1259c  /* FB_CTX_SLOT */
 ldr r0,[r0]
 ldr r0,[r0,#4]
 cmp r0,#4
 bne 1f
 movs r3,#0xb
 ldr pc,=0xe0ba0d55
1:
 ldr pc,=0xe0ba0d5f

/* E0BA0D70, 8 bytes, the row Flash firing of External Speedlite control: cmp r7,#3; bne E0BA0D80; movs r3,#0x1a; movs r2,#0x1e.
 * r7: the shutter mode; 0x1a: the reason "shutter mode" for a grey row. r0-r3, r12, lr are dead. */
entry focus_flash_row_entry
 cmp r7,#3
 bne 1f
 bl focus_flash_on
 cbnz r0,1f
 movs r3,#0x1a
 movs r2,#0x1e
 ldr pc,=0xe0ba0d79
1:
 ldr pc,=0xe0ba0d81

/* E0CA9408, 8 bytes: mov r3,r8; ldr r2,=E0CA8D17; mov r1,sp; mov r0,r5. r8 the job, at sp the two times; r0-r3, r12, lr are dead. */
entry focus_flash_time_entry
 mov r0,r8
 ldr r3,=0xe06f070b
 blx r3
 mov r1,sp
 bl focus_flash_time
 mov r3,r8
 ldr r2,=0xe0ca8d17
 mov r1,sp
 mov r0,r5
 ldr pc,=0xe0ca9411

.ltorg

/* E038AC70, 8 bytes: mov r0,r4; pop.w {r4,lr}; b E038AACC (Canon's further limits). r4 the fastest Tv of the user's range; not in movies. */
entry focus_fast_limit_entry
 mov r0,r4
 bl focus_fast_limit
 pop.w {r4,lr}
 ldr pc,=0xe038aacd

/* E03AEE82, 12 bytes: mov r0,r6; bl E0746BCA; cmp r0,#1; bne E03AEF12 (keep the upper limit); b E03AEF0C (perhaps leave it out). r5 the new Tv;
 * r0-r3, r12, lr are dead. */
entry focus_fast_clamp_entry
 cmp.w r5,#0x2700
 bgt 1f
 mov r0,r6
 ldr r3,=0xe0746bcb
 blx r3
 cmp r0,#1
 bne 1f
 ldr pc,=0xe03aef0d
1:
 ldr pc,=0xe03aef13

/* E084EDE0, 8 bytes: cmp.w r0,#0x3600; bls E084EDF2; movs r0,#0 (the check's arguments). r0 is Tv + 0xF00, as in the next two. */
entry focus_fast_timing_entry
 cmp.w r0,#0x3900
 bls 1f
 movs r0,#0
 ldr pc,=0xe084ede9
1:
 ldr pc,=0xe084edf3

/* E084F120, 10 bytes: cmp.w r1,#0x3600; bhi E084F12E; bl E0BF6DB8. r0 Tv; r2, r3, r12, lr are dead. */
entry focus_fast_silent_entry
 cmp.w r1,#0x3900
 bhi 1f
 ldr r3,=0xe0bf6db9
 blx r3
 ldr pc,=0xe084f12b
1:
 ldr pc,=0xe084f12f

/* E084F276, 10 bytes: cmp.w r1,#0x3600; bhi E084F294; bl E0BF6DB8. As above. */
entry focus_fast_curtain_entry
 cmp.w r1,#0x3900
 bhi 1f
 ldr r3,=0xe0bf6db9
 blx r3
 ldr pc,=0xe084f281
1:
 ldr pc,=0xe084f295

/* E080C096, 10 bytes: push.w {r4-r10,lr}; mov r6,r0; mov r7,r3; mov r5,r2. The Tv is the first word on the stack; r12 is free. */
entry focus_fast_dark_entry
 push.w {r4-r10,lr}
 mov r6,r0
 mov r7,r3
 mov r5,r2
 ldr.w r12,[sp,#0x20]
 cmp.w r12,#0x2700
 ble 1f
 mov.w r12,#0x2700
 str.w r12,[sp,#0x20]
1:
 ldr pc,=0xe080c0a1

/* E080C308, 8 bytes: push.w {r4-r8,lr}; mov r7,r1; mov r5,r0. r1 the Tv. */
entry focus_fast_dark_row_entry
 push.w {r4-r8,lr}
 mov r7,r1
 mov r5,r0
 cmp.w r7,#0x2700
 ble 1f
 mov.w r7,#0x2700
1:
 ldr pc,=0xe080c311

/* E05F7898, 8 bytes: add.w r0,r1,r0,lsl #3; add.w r0,r0,r4,lsl #3, then the end of the function. r0 the record for AF zone r5 (1: Zone AF), r2 the
 * number of its table; r1-r3, r12, lr are dead. */
entry focus_zone_entry
 add.w r0,r1,r0,lsl #3
 add.w r0,r0,r4,lsl #3
 cmp r5,#1
 bne 1f
 mov r1,r2
 bl focus_zone
1:
 ldr pc,=0xe05f78a1

/* E06D2170, 8 bytes: mov r2,r0; ldr.w r0,[r9]; mov r4,r9. Live view is about to send the autofocus the message at r1, complete by now. */
entry focus_zone_eye_entry
 push {r0,r1}
 mov r0,r1
 bl focus_zone_eye
 pop {r0,r1}
 mov r2,r0
 ldr.w r0,[r9]
 mov r4,r9
 ldr pc,=0xe06d2179

/* E019CCDC, 8 bytes: ldrh.w r0,[r5,#0xae]; strh.w r0,[r4,#0x65a]. Live view (r4) keeps the place of the focus point from the result (r5). */
entry focus_zone_shown_entry
 ldrh.w r0,[r5,#0xae]
 strh.w r0,[r4,#0x65a]
 mov r0,r4
 mov r1,r5
 bl focus_zone_shown
 ldr pc,=0xe019cce5

/* E06F12C4, 8 bytes: push {r2-r6,lr}; mov r5,r1; ldr r1,=0x126e4; mov r4,r0. A switch changed: r0 its number, r1 where the value is, r2 its length. */
entry focus_face_entry
 push {r2-r6,lr}
 mov r5,r1
 mov r4,r0
 mov r6,r2
 bl focus_face
 mov r2,r6
 ldr r1,=0x126e4
 ldr pc,=0xe06f12cd

/* E05F2158, 10 bytes: push.w {r4-r8,lr}; movs r4,#0; sub.w sp,#0x6a8. A direction key for the AF frame, r0. */
entry focus_face_key_entry
 push {r0-r2,lr}
 bl focus_face_key
 pop {r0-r2,lr}
 push.w {r4-r8,lr}
 movs r4,#0
 sub.w sp,sp,#0x6a8
 ldr pc,=0xe05f2163

/* E05C0BEA, 10 bytes: push {r4,lr}; ldr r4,=0x12690; ldr r0,[r4]; ldr.w r1,[r0,#0x940]. What does the joystick do? */
entry focus_face_job_entry
 push {r4,lr}
 bl focus_face_job
 cbz r0,1f
 pop {r4,pc}
1:
 ldr r4,=0x12690
 ldr r0,[r4]
 ldr.w r1,[r0,#0x940]
 ldr pc,=0xe05c0bf5

/* E0B0BD6C, 8 bytes: cbnz r0,E0B0BD7E; bl E07700C6; cmp r0,r4. Each second of a movie, r4 its time in ms: is it the limit? */
entry focus_movie_limit_entry
 cbnz r0,1f
 ldr r3,=0xe07700c7
 blx r3
 mov r1,r4
 bl focus_movie_limit
 cmp r0,r4
 ldr pc,=0xe0b0bd75
1:
 ldr pc,=0xe0b0bd7f

/* E04F5BE0, 8 bytes: bl E07700C6; mov.w r1,#0x3e8. The time shown before a movie, no longer than the limit in ms. */
entry focus_movie_left_entry
 ldr r3,=0xe07700c7
 blx r3
 bl focus_movie_left
 mov.w r1,#0x3e8
 ldr pc,=0xe04f5be9

/* E036FA98, 8 bytes: ldr r1,[r0,r5]; ldr.w r0,[r4,#0x244]; ldr r7,[r7,r5]. r1:r2 the most bytes, r0 how many before it to change, r7 the bytes now.
 * With r1:r2 = r0 any byte is too many. */
entry focus_movie_split_entry
 ldr r1,[r0,r5]
 ldr.w r0,[r4,#0x244]
 ldr r7,[r7,r5]
 push {r0-r3,r12,lr}
 mov r0,r5
 bl focus_movie_split
 cmp r0,#0
 pop {r0-r3,r12,lr}
 itt ne
 movne r2,r0
 movne r1,#0
 ldr pc,=0xe036faa1

/* E0614D7E, 12 bytes: ldr.w r1,[r4,#0x6f4]; mov r2,r6; bics r6,r1; add.w r1,r4,r6,lsl #2. r4 the writer, r5 the kind of change, r7 its picture. */
entry focus_movie_break_entry
 mov r0,r4
 mov r1,r5
 mov r2,r7
 bl focus_movie_break
 ldr.w r1,[r4,#0x6f4]
 mov r2,r6
 bics r6,r1
 add.w r1,r4,r6,lsl #2
 ldr pc,=0xe0614d8b

/* E0627312, 10 bytes: str.w sb,[r0,#0x654]; str.w r8,[r0,#0x658]; movs r0,#0. The same for RAW, all written: r4 the writer, r3 the kind, r6 the picture. */
entry focus_movie_raw_break_entry
 str.w r9,[r0,#0x654]
 str.w r8,[r0,#0x658]
 mov r0,r4
 mov r1,r3
 mov r2,r6
 bl focus_movie_raw_break
 movs r0,#0
 ldr pc,=0xe062731d

/* E061025C, 10 bytes: mov r1,r0; add.w r2,r8,#1; ldr.w r0,[r5,#0xb08]; then r1*r2*r0/10 to E0610270. */
entry focus_movie_sound_entry
 add.w r1,r8,#1
 ldr.w r2,[r5,#0xb08]
 bl focus_movie_sound
 ldr pc,=0xe0610271

/* E0610CB8, 10 bytes: ldr.w r2,[r4,#0xb24]; mov r1,r0; ldr.w r0,[r4,#0xb08]; then r1*(r2+1)*r0/10 to E0610CCE. */
entry focus_movie_mute_entry
 ldr.w r1,[r4,#0xb24]
 adds r1,#1
 ldr.w r2,[r4,#0xb08]
 bl focus_movie_sound
 ldr pc,=0xe0610ccf

/* E03D550C, 8 bytes: push.w {r2-r10,lr}; mov r9,r3; movs r7,r0. A piece of picture or sound goes to a movie's file. */
entry focus_movie_sample_entry
 push {r0-r3,r12,lr}
 bl focus_movie_sample
 pop {r0-r3,r12,lr}
 push.w {r2-r10,lr}
 mov r9,r3
 movs r7,r0
 ldr pc,=0xe03d5515

/* E08E1B9A, 10 bytes: ldr r2,=A030; cmp r0,#0x14; push {r3-r5,lr}; ldr r2,[r2]; beq E08E1BCC. The player: r0 pictures a second, r1 pictures. */
entry focus_movie_frames_entry
 push {r0,r1,r2,lr}
 mov r0,r1
 bl focus_movie_frames
 mov r1,r0
 pop {r0}
 add sp,#8
 pop {lr}
 ldr r2,=0xa030
 cmp r0,#0x14
 push {r3-r5,lr}
 ldr r2,[r2]
 beq 1f
 ldr pc,=0xe08e1ba5
1:
 ldr pc,=0xe08e1bcd

/* E07DB862, 10 bytes: ldr r1,=171D8; movw r2,#0x20c4; ldr r1,[r1,#4]; str r0,[r2,r1]. The menu, or a button's job, sets focus bracketing to r0. */
entry focus_stack_entry
 push {r0,lr}
 bl focus_stack_chosen
 pop {r0,lr}
 ldr r1,=0x171d8
 movw r2,#0x20c4
 ldr r1,[r1,#4]
 str r0,[r2,r1]
 ldr pc,=0xe07db86d

/* E07F8EFC, 8 bytes: push.w {r0-r11,lr}; mov r4,r0; sub sp,#0xc. Gives a new shot its processing steps: r0 the job. */
entry focus_frames_entry
 push {r0-r3,r12,lr}
 bl focus_frames
 pop {r0-r3,r12,lr}
 push.w {r0-r11,lr}
 mov r4,r0
 sub sp,#0xc
 ldr pc,=0xe07f8f05

/* E03E5C98, 10 bytes: movs r0,#1; strb.w r0,[r1,#0xc9]; ldr.w r0,[r4,#0x534]. r1 the settings; card 1's image quality becomes JPEG. */
entry focus_frames_card1_entry
 push {r1,r2}
 bl focus_frames_format
 pop {r1,r2}
 strb.w r0,[r1,#0xc9]
 ldr.w r0,[r4,#0x534]
 ldr pc,=0xe03e5ca3

/* E03E5FEE, 10 bytes: str r7,[sp]; bl E073ABB4; ldr.w r1,[r4,#0x534]. Card 2, one step earlier: the store itself lies on the end of the page. */
entry focus_frames_card2_entry
 str r7,[sp]
 ldr r12,=0xe073abb5
 blx r12
 bl focus_frames_format
 ldr.w r1,[r4,#0x534]
 cmp r0,#1
 bne 1f
 ldr pc,=0xe03e5ff9
1:
 strb.w r0,[r1,#0xcf]
 ldr pc,=0xe03e5fff

/* E0804380, 8 bytes: ldr r0,[r5,#0x3c]; str r0,[r4,#4]; ldr r0,[r5,#0x40]; str r0,[r4,#0xc]. r4 the job that merges the frames; Canon pops lr next. */
entry focus_merge_entry
 ldr r0,[r5,#0x3c]
 str r0,[r4,#4]
 ldr r0,[r5,#0x40]
 str r0,[r4,#0xc]
 mov r0,r4
 bl focus_merge
 ldr pc,=0xe0804389

/* E06F9CBC, 10 bytes: push.w {r2-r10,lr}; mov r4,r0; bl E06F9134. r0 the mode for the stabiliser in the camera; nothing else comes in. */
entry focus_body_entry
 push {r3,lr}
 bl focus_body
 pop {r3,lr}
 push.w {r2-r10,lr}
 mov r4,r0
 ldr r12,=0xe06f9135
 blx r12
 ldr pc,=0xe06f9cc7

/* E06D5B8E, 10 bytes: push {r3,r4,r5,lr}; mov r4,r1; mov r5,r0; bl E071B45E. A function: r0 what a dial changes, r1 the dial. */
entry focus_bulb_dial_entry
 push {r0,r1,r4,lr}
 bl focus_bulb_dial
 cmp r0,#0
 pop.w {r0,r1,r4,lr}
 beq 1f
 bx lr
1:
 push {r3,r4,r5,lr}
 mov r4,r1
 mov r5,r0
 ldr r12,=0xe071b45f
 blx r12
 ldr pc,=0xe06d5b99

/* E038A12A, 10 bytes: push.w {r3-r9,lr}; mov r4,r0; ldr.w r8,=0x1266c. A function without effects: r0 its six words. */
entry focus_bulb_slower_entry
 push.w {r3-r9,lr}
 mov r4,r0
 bl focus_bulb_slower
 mov r0,r4 /* Canon reads its words through it next */
 ldr.w r8,=0x1266c
 ldr pc,=0xe038a135

/* E062C4C0, 8 bytes: push {r4-r7,lr}; mov r4,r1; sub sp,#0x34; mov r5,r0. A function: r0 room for the text of the exposure time; returns 1. */
entry focus_bulb_text_entry
 push {r0,r1,r4,lr}
 bl focus_bulb_text
 cmp r0,#0
 pop.w {r0,r1,r4,lr}
 beq 1f
 movs r0,#1
 bx lr
1:
 push {r4,r5,r6,r7,lr}
 mov r4,r1
 sub sp,#0x34
 mov r5,r0
 ldr pc,=0xe062c4c9

/* E093D5FC, 8 bytes: push.w {r0-r11,lr}; mov r6,r0; sub sp,#0xb4. Writes the XMP text of a JPEG or HEIF: r2 the rating, r3 the shot. Two callers
 * are for new photos (E091C1F4, E091F552; rating 0), the third is editing in the camera and stays as it is. */
entry focus_star_jpeg_entry
 cbnz r2,2f
 ldr r12,=0xe091c1f9
 cmp lr,r12
 beq 1f
 ldr r12,=0xe091f557
 cmp lr,r12
 bne 2f
1:
 push {r0-r3,r12,lr}
 mov r0,r3
 bl focus_star
 str r0,[sp,#8]
 pop {r0-r3,r12,lr}
2:
 push.w {r0-r11,lr}
 mov r6,r0
 sub sp,#0xb4
 ldr pc,=0xe093d605

/* E093DD96, 10 bytes: mov r3,r6; mov r2,r7; mov r1,r5; mov r0,r4; bl E093DB1A (its first half). That writes the XMP text of a RAW: r5 the text, r7 its
 * room, r6 the shot. */
entry focus_star_raw_entry
 mov r3,r6
 mov r2,r7
 mov r1,r5
 mov r0,r4
 ldr r12,=0xe093db1b
 blx r12
 mov r0,r5
 mov r1,r7
 mov r2,r6
 bl focus_star_raw
 ldr pc,=0xe093dda3

/* E0B16DA2, 10 bytes: push {r4,lr}; bl E0B16D7A; bl E0AB00BE. Opens Canon's menu, any of its pages; ours comes on top when all of it is there. */
entry focus_menu_shown_entry
 push {r4,lr}
 bl 1f
 bl focus_menu_shown
 movs r0,#0
 pop {r4,pc}
1:
 push {r4,lr}
 ldr r12,=0xe0b16d7b
 blx r12
 ldr r12,=0xe0ab00bf
 blx r12
 ldr pc,=0xe0b16dad

#if FB_LOG
/* E06F0408, 8 bytes: push.w {r3-r11,lr}; mov r4,r0; ldr r0,[r0,#4]. A step (r1) of one of Canon's flows (r0) is done. */
entry focus_burst_entry
 push {r0,r1,r2,lr}
 ldr r2,[r0,#4]
 ldr r3,=0xe1f7b4b8
 cmp r2,r3
 it ne
 ldrne r3,=focus_dark /* or the mod's copy without live view */
 cmp r2,r3
 bne 1f
 ldr r3,=0xe07cee49
 blx r3
 mov r2,r0
 ldrd r0,r1,[sp]
 bl focus_burst_step
1:
 pop {r0,r1,r2,lr}
 push.w {r3-r11,lr}
 mov r4,r0
 ldr r0,[r0,#4]
 ldr pc,=0xe06f0411
#endif

/* E07AFB4C, 8 bytes: ldr r2,=22A2C; ldr r1,[r2,#0x3c]; cmp r1,#2; blo E07AFB5E (bx lr). r0 where the answer goes; r1-r3 are free. */
entry focus_movie_told_entry
 push {r0,lr}
 bl focus_movie_told
 pop {r0,lr}
 ldr r2,=0x22a2c
 ldr r1,[r2,#0x3c]
 cmp r1,#2
 it lo
 bxlo lr
 ldr pc,=0xe07afb55

/* E06236AE, 12 bytes: add.w r0,r9,#1; movs.w r9,r0; beq.w E06232C2. The end of the loop over the files (r9) in the RAW writer's set-up; r6 the writer.
 * The start of the loop makes all it needs from r5, r6, r9, r11 and the stack; r0-r3 are free at both ends. */
entry focus_movie_raw_lists_entry
 mov r0,r6
 mov r1,r9
 bl focus_movie_raw_lists
 add.w r9,r9,#1
 cmp r0,#0
 ite eq
 ldreq r0,=0xe06236bb
 ldrne r0,=0xe06232c3
 bx r0

/* E041F27C, 8 bytes: push.w {r0,r1,r2,r4-r11,lr}; mov r4,r0; sub sp,#0x30. A photo's file (r1) is ready for the card; r0 the stage. The answer of all
 * these functions is the word at 971C, the stage's state. */
entry focus_ahead_entry
 push {r0,r1,r2,lr}
 mov r0,r1
 bl focus_ahead_post
 cmp r0,#0
 pop {r0,r1,r2,lr}
 bne 1f
 ldr r0,=0x971c
 ldr r0,[r0]
 bx lr
1:
 push.w {r0,r1,r2,r4-r11,lr}
 mov r4,r0
 sub sp,#0x30
 ldr pc,=0xe041f285

/* E029AEF4, 10 bytes: ldr r1,=0x128c8; cmp r0,#1; ldr r1,[r1]; strb.w r0,[r1,#0xdf]. The shutter button is half down (r0 1) or not; the rest sends that to
 * the camera's control (E0287CAE) as the last thing. */
entry focus_half_entry
 push {r4,lr}
 mov r4,r0
 cmp r0,#1
 beq 1f
 movs r0,#0
 bl focus_ahead_half
1:
 ldr r1,=0x128c8
 ldr r1,[r1]
 strb.w r4,[r1,#0xdf]
 cmp r4,#1
 ite eq
 ldreq r0,=0x20000400
 ldrne r0,=0x20000800
 ldr r3,=0xe0287caf
 blx r3
 cmp r4,#1
 bne 2f
 push {r0,r1}
 movs r0,#1
 bl focus_ahead_half
 pop {r0,r1}
2:
 pop {r4,pc}

/* E029AF0A, 10 bytes: the same for fully down, strb.w r0,[r1,#0xe0]. */
entry focus_full_entry
 push {r4,lr}
 mov r4,r0
 ldr r1,=0x128c8
 ldr r1,[r1]
 strb.w r4,[r1,#0xe0]
 cmp r4,#1
 ite eq
 moveq r0,#1
 movne r0,#0
 bl focus_ahead_full
 cbz r0,1f
 cmp r4,#1
 ite eq
 ldreq r0,=0x20001000
 ldrne r0,=0x20002000
 pop {r4,lr}
 ldr pc,=0xe0287caf
1:
 pop {r4,pc}

/* E0AC000E, 10 bytes: push {r4,r5,r6,lr}; mov r5,r0; bl E07E8BFE; mov r6,r0. Canon's white border round the picture: r0 1 shown, 0 hidden. */
entry focus_border_entry
 push {r4,r5,r6,lr}
 mov r5,r0
 bl focus_ahead_quiet
 cmp r0,#0
 it ne
 movne r5,#0
 ldr r3,=0xe07e8bff
 blx r3
 mov r6,r0
 ldr pc,=0xe0ac0019

/* E07EBE48, 8 bytes: push.w {r1-r9,lr}; mov r5,r0; mov r4,r3. A step in the making of a photo takes the next one off its list (r1). */
entry focus_ahead_next_entry
 push {r0,r1,r2,r3,r12,lr}
 mov r0,r1
 mov r1,r2
 bl focus_ahead_next
 cmp r0,#0
 pop {r0,r1,r2,r3,r12,lr}
 bne 1f
 push.w {r1,r2,r3,r4,r5,r6,r7,r8,r9,lr}
 mov r5,r0
 mov r4,r3
 ldr pc,=0xe07ebe51
1:
 movs r0,#0
 bx lr

/* E08684BE, 10 bytes: ldr r0,[r4,#8]; bl E07ECD76; cmp r0,#1; bne E08684DA. ColorReg (r4): photo r5 has come to its list; the only one: it begins with it. */
entry focus_ahead_came_entry
 ldr r0,[r4,#8]
 mov r1,r4
 bl focus_ahead_came
 cbz r0,1f
 mov r5,r0
 ldr pc,=0xe08684c9
1:
 ldr pc,=0xe08684db

/* E077295E, 12 bytes: ldr r0,=0x1259c; ldr r0,[r0]; add.w r0,r0,#0x1000; ldr.w r1,[r0,#0xa14]. + 1 for the photos of the camera's life; all of it. */
entry focus_count_entry
 b focus_ahead_exposed

/* E0721B9A, 10 bytes: add.w r2,r0,#0x730; str r2,[r1]; movw r2,#0x11cc. A small function with ten callers. Only the one that returns to E04CCA42 is
 * ours: there r7 is the start of the colour data, used once, after this, and r0 the settings of the picture. r2, r12 and the flags are dead. */
entry focus_clog2_entry
 ldr r12,=0xe04cca43
 cmp lr,r12
 bne 1f
 push {r0,r1,r3,lr}
 mov r1,r0
 mov r0,r7
 bl focus_clog2_base
 mov r7,r0
 pop {r0,r1,r3,lr}
1:
 add.w r2,r0,#0x730
 str r2,[r1]
 movw r2,#0x11cc
 ldr pc,=0xe0721ba5

/* E0C0AE86, 10 bytes: mov r0,r4; bl E0C5F638; bl E0C5F694. A list of the menu opens, r4 its number: Canon has found its two records. r4 and lr are saved. */
entry focus_clog2_list_entry
 mov r0,r4
 ldr r3,=0xe0c5f639
 blx r3
 mov r0,r4
 bl focus_clog2_list
 ldr r3,=0xe0c5f695
 blx r3
 ldr pc,=0xe0c0ae91

/* E0BC1DF2, 10 bytes: push {r4,r5,r6,lr}; movs r1,#0; ldr r4,=0xe1fe39d4; mov r5,r1; adds r4,#0x2c. r0 is the log that is on; r4 the table of its texts. */
entry focus_clog2_text_entry
 push {r4,r5,r6,lr}
 mov r6,r0
 bl focus_clog2_texts
 mov r4,r0
 mov r0,r6
 movs r1,#0
 movs r5,#0
 ldr pc,=0xe0bc1dfd

/* E069E748, 10 bytes: ldr r3,[r5]; cmp r3,#2; beq E069E76C; cmp r3,#3; beq E069E772. The log's number for a new file. r0 to r3, r12 and lr are free. */
entry focus_clog2_label_entry
 ldr r0,[r5]
 bl focus_clog2_label
 cbnz r0,3f
 ldr r3,[r5]
 cmp r3,#2
 beq 1f
 cmp r3,#3
 beq 2f
 ldr pc,=0xe069e753
1:
 ldr pc,=0xe069e76d
2:
 ldr pc,=0xe069e773
3:
 ldr pc,=0xe069e775

/* E08E2488, 10 bytes: ldr.w r3,[r4,#0x178]; cbz r3,E08E24A4; cmp r3,#1; beq E08E24A8. The log's number in a file that is played: C-Log2 is read as C-Log3,
 * the nearest that this camera knows. */
entry focus_clog2_play_entry
 ldr.w r3,[r4,#0x178]
 cmp r3,#2
 it eq
 moveq r3,#3
 cbz r3,1f
 cmp r3,#1
 beq 2f
 ldr pc,=0xe08e2493
1:
 ldr pc,=0xe08e24a5
2:
 ldr pc,=0xe08e24a9

/* E0359398, 10 bytes: ldr r0,[r5]; ldr r1,[r0]; str r1,[r4]; ldr r1,[r0,#4]; str r1,[r4,#4]. r5 points to what Canon found out about the colour table for
 * C-Log3, r4 is the copy for the caller; only the address in that copy may become ours. Right after a call: r0 to r3, r12 and the flags are free, lr is saved. */
entry focus_colour_entry
 ldr r0,[r5]
 ldr r0,[r0]
 bl focus_colour_table
 str r0,[r4]
 ldr r0,[r5]
 ldr r1,[r0,#4]
 str r1,[r4,#4]
 ldr pc,=0xe03593a3

/* E026ADE4, 10 bytes: push {r4,r5,r6,lr}; mov r5,r0; ldr r0,=0x68d0; mov.w r4,#-1. r0 a font, its size is returned. E044FCC8 asks, to load the font at its
 * own r4: for the small font of symbols r4 becomes ours there. */
entry focus_font_entry
 push {r4,r5,r6,lr}
 mov r5,r0
 ldr r1,=0x11000009
 cmp r0,r1
 bne 1f
 ldr r1,=0xe044fccd
 cmp lr,r1
 bne 1f
 sub sp,#8
 mov r0,sp
 bl focus_badge_font
 mov r1,r0
 ldr r0,[sp]
 add sp,#8
 cbz r1,1f
 pop {r4,r5,r6,lr}
 mov r4,r1
 bx lr
1:
 ldr r0,=0x68d0
 mov r4,#-1
 ldr pc,=0xe026adef

/* E0A57ABE, 10 bytes: ldr r0,[r4,#0x5c]; bl E0A8D848 (the model for the engine); ldrh r1,[r4]; movs r2,#0x14. r4 is what the run gets, r5 is live, lr saved. */
entry focus_models_start_entry
 mov r0,r4
 bl focus_tracker_start
 bl focus_models_start
 ldr r3,=0xe0a8d849
 blx r3
 ldrh r1,[r4]
 movs r2,#0x14
 ldr pc,=0xe0a57ac9

/* E0A57B60, 8 bytes: bl E0A8D86A; ldr r6,=0x1822b0; ldrh r0,[r6,#0x18]. The engine's lists are copied. r4 and r5 are live, lr saved. */
entry focus_models_result_entry
 bl focus_models_result
 bl focus_tracker_ended
 bl focus_engine_ended
 ldr r3,=0xe0a8d86b
 blx r3
 ldr r6,=0x1822b0
 ldrh r0,[r6,#0x18]
 ldr pc,=0xe0a57b69

/* E0A57DCE, 14 bytes: bl E0A8D80E (starts the engine; r0 = sp, r1 = who hears that it is ready, r2 = 0); ldr r0,[r4,#8]; movw r1,#0xbb8; bl E0809F34 (waits for it).
 * Then only r0 counts: 0, it is ready. r4 is live, lr saved. */
/* E093AAA4, 8 bytes (the second; the first is E0A31EE8, 8 bytes: movs r5,#1; ldr r1,=0x2f510; movs r4,#0; mov r0,r6): push {r4-r8,lr}; mov r6,r2; mov r7,r1 (Canon has found a fault). */
entry focus_engine_between_entry
 bl focus_engine_between
 movs r5,#1
 ldr r1,=0x2f510
 movs r4,#0
 mov r0,r6
 ldr pc,=0xe0a31ef1

entry focus_tracker_caught_entry
 push {r4-r8,lr}
 push {r0-r3}
 mov r3,sp
 bl focus_tracker_caught
 cmp r0,#0
 pop {r0-r3}
 bne 1f
 mov r6,r2
 mov r7,r1
 ldr pc,=0xe093aaad
1: /* back to who found the fault */
 pop {r4-r8,pc}

entry focus_engine_start_entry
 bl focus_engine_start
 ldr pc,=0xe0a57ddd

/* 5CA2C and 5B28C in Canon's detection library, which runs from memory (focus_auto.c calls these instead): ldr.w r0,[r12,#0x1b0] and ldr.w r1,[r9,#0x1b0].
 * All else is live. */
entry focus_auto_taken_1_entry
 push {r1-r4,r12,lr}
 ldr.w r0,[r12,#0x1b0]
 bl focus_auto_priority
 pop {r1-r4,r12,pc}

entry focus_auto_taken_2_entry
 push {r0,r2-r4,r12,lr}
 ldr.w r0,[r9,#0x1b0]
 bl focus_auto_priority
 mov r1,r0
 pop {r0,r2-r4,r12,pc}

/* 4DA7C, the same way: ldr.w r0,[r2,r0,lsl #2]. r0 the subject of the menu, r1 the first or second picture, r2 the rows, r3 the state, r5 the data, r7 the run.
 * All but r0 is live. */
entry focus_auto_runs_entry
 push {r1-r4,r12,lr}
 ldr.w r0,[r2,r0,lsl #2]
 add r1,r1,r1,lsl #1
 adds r2,r1,r7
 mov r1,r3
 mov r3,r5
 bl focus_auto_runs
 pop {r1-r4,r12,pc}

/* 48684: ldr r0,[r4,#0x7c]; ldr r0,[r0,#0x58]. sp is the camera's movement; only r4 is live. */
entry focus_tracker_follow_entry
 mov r0,sp
 b focus_tracker_follow

/* 4AE00: bl 5EC14 (the distances of a picture). r0 is the picture, r5 where the answer goes, on the stack r4, r5, r6 and the way back of the whole function. */
entry focus_tracker_colour_entry
 push {r0,lr}
 mov r1,r5
 bl focus_tracker_colour
 mov r3,r0
 pop {r0,lr}
 cbnz r3,1f
 ldr pc,=0x5ec15
1:
 pop {r4,r5,r6,pc}

/* E0A721EE, 10 bytes: ldr r1,[sp,#0x48]; add r2,sp,#0xf4; ldr r0,[sp,#0xe4]; add r0,r1; ldr r1,[sp,#0x58]. sp+0xe4 and +0xe8: where the engine's picture begins; r4 to r7 are live, lr saved. */
entry focus_tracker_put_entry
 add r0,sp,#0xe4
 bl focus_tracker_put
 ldr r1,[sp,#0x48]
 add r2,sp,#0xf4
 ldr r0,[sp,#0xe4]
 add r0,r1
 ldr r1,[sp,#0x58]
 ldr pc,=0xe0a721f9

/* 6D206: mov.w r7,#0xb4. The flags are live too. */
entry focus_auto_hold_entry
 push {r0-r3,r12,lr}
 mrs r7,apsr
 bl focus_auto_hold
 msr apsr_nzcvq,r7
 mov r7,r0
 pop {r0-r3,r12,pc}

/* E05EA196, 10 bytes: push.w {r4-r10,lr}; movs r5,#0; ldr r0,[r0,#0x68]; subs r6,r5,#1. The start of a function: r0 the face tracking, r1 to, r2 from. */
entry focus_auto_arrows_entry
 push {r0-r2,lr}
 bl focus_auto_arrows
 cmp r0,#0
 blt 1f
 add sp,#12
 pop {pc}
1:
 pop {r0-r2,lr}
 push.w {r4-r10,lr}
 movs r5,#0
 ldr r0,[r0,#0x68]
 subs r6,r5,#1
 ldr pc,=0xe05ea1a1

/* E0986D8C, 8 bytes: cmp r2,#2; beq E0986D94; cmp r2,#3; bne E0986DAA. r0 the face tracking, r2 the kind of subject (2 to 5), lr saved. E0986DC8: a frame. */
entry focus_auto_frame_entry
 push {r0,r2}
 bl focus_auto_frame
 mov r3,r0
 pop {r0,r2}
 cbz r3,1f
 subs r3,r2,#2
 cmp r3,#3
 bhi 1f
 ldr pc,=0xe0986dc9
1:
 cmp r2,#2
 beq 2f
 cmp r2,#3
 beq 2f
 ldr pc,=0xe0986dab
2:
 ldr pc,=0xe0986d95

/* E026AD12, 10 bytes: ldr r1,=0x68d0; subs r0,#1; ldr r1,[r1,#0x30]; adds r2,r1,#4; ldr r3,[r1]. r0 a layout's number; no stack here, lr is the way back. */
entry focus_models_layout_entry
 push {r4,lr}
 mov r4,r0
 bl focus_models_layout
 cbz r0,1f
 pop {r4,pc}
1:
 subs r0,r4,#1
 pop {r4,lr}
 ldr r1,=0x68d0
 ldr r1,[r1,#0x30]
 adds r2,r1,#4
 ldr r3,[r1]
 ldr pc,=0xe026ad1d

/* Canon's page of the subjects, lr saved in all of these. E0BBEAB6, 10 bytes: str r0,[sp,#4] (0); movw r2,#0x256d; mov r1,r4; mov r0,r5. */
entry focus_models_people_entry
 str r0,[sp,#4]
 movs r0,#0
 bl focus_models_rows
 cmp r0,#0
 ite eq
 movweq r2,#0x256d
 movwne r2,#0x1cd1
 movs r3,#2
 mov r1,r4
 mov r0,r5
 ldr pc,=0xe0bbeac1

/* E0BBEB30, 8 bytes: ldr r0,=0x400003cf; movs r3,#4; add r2,sp,#4; mov r1,r4. r4 and r5 (the window) are live. */
entry focus_models_page_entry
 mov r0,r5
 bl focus_models_fifth
 ldr r0,=0x400003cf
 movs r3,#4
 add r2,sp,#4
 mov r1,r4
 ldr pc,=0xe0bbeb39

/* E0BBEB64, 8 bytes: ldr r3,=0xe0bbe9d5; movs r2,#4; ldr r1,=0xe1fe3518; ldr r0,[r4]. Four rows, for the keys. */
entry focus_models_rows_entry
 movs r0,#0
 bl focus_models_rows
 movs r1,r0
 ite ne
 movne r2,#5
 moveq r2,#4
 it eq
 ldreq r1,=0xe1fe3518
 ldr r3,=0xe0bbe9d5
 ldr r0,[r4]
 ldr pc,=0xe0bbeb6d

/* E0BBEB70, 8 bytes: ldr r1,=0xe1fe3518; movs r2,#4; ldr r0,[r4]; adds r1,#8. Four rows, for touch. */
entry focus_models_touch_entry
 movs r0,#1
 bl focus_models_rows
 movs r1,r0
 ite ne
 movne r2,#5
 moveq r2,#4
 it eq
 ldreq r1,=0xe1fe3520
 ldr r0,[r4]
 ldr pc,=0xe0bbeb79

/* E0BBE9F0, 8 bytes: cmp r0,#2; beq E0BBEA04; cmp r0,#3; beq E0BBEA04. r0 a row that is touched or shown; r1 and r2 go on; no stack here. */
entry focus_models_row_entry
 cmp r0,#2
 beq 1f
 cmp r0,#3
 beq 1f
 cmp r0,#6
 bne 2f
 push {r0,r1,r2,lr}
 movs r0,#0
 bl focus_models_rows
 mov r3,r0
 pop {r0,r1,r2,lr}
 cbz r3,2f
1:
 ldr pc,=0xe0bbea05
2:
 ldr pc,=0xe0bbe9f9

/* E0BBEA7E, 10 bytes: ldr r0,[r5]; mov r1,r4; bl E0748288; mov r1,sp. r4 the row of the setting now, r5 and r6 are live. */
entry focus_models_chosen_entry
 mov r0,r4
 bl focus_models_chosen
 mov r1,r0
 ldr r0,[r5]
 ldr r3,=0xe0748289
 blx r3
 mov r1,sp
 ldr pc,=0xe0bbea89

/* E0BBE990, 8 bytes: mov r0,sp; str r1,[sp]; bl E07D773C. r4 the row that was chosen, r1 its setting. */
entry focus_models_pick_entry
 mov r0,r4
 bl focus_models_pick
 str r0,[sp]
 mov r0,sp
 ldr r3,=0xe07d773d
 blx r3
 ldr pc,=0xe0bbe999

/* Canon's page "Customize buttons" (focus_buttons.c).
 * E0C43716, 10 bytes: push.w {r4-r8,lr}; movs r1,#0; ldr r2,=0x3de20; ldr r4,=0xe2043d4c. (where the record goes, or 0): how many functions the button has. */
entry focus_buttons_list_entry
 push {r4,lr}
 sub sp,#8
 mov r4,r0
 mov r0,sp
 bl 2f
 cbz r0,1f
 ldr r0,[sp]
 bl focus_buttons_record
 cbz r4,3f
 str r0,[r4]
3:
 ldr r0,[r0,#0x1c]
1:
 add sp,#8
 pop {r4,pc}
2:
 push.w {r4-r8,lr}
 movs r1,#0
 ldr r2,=0x3de20
 ldr r4,=0xe2043d4c
 ldr pc,=0xe0c43721

/* E0B9CD5E, 10 bytes: push.w {r4-r8,lr}; mov r6,r0; mov r5,r2; movs r4,#0. (record, function, item): the picture of a button's function. */
entry focus_buttons_drawn_entry
 push.w {r4-r8,lr}
 mov r5,r2
 mov r4,r1
 bl focus_buttons_shown
 mov r6,r0
 mov r1,r4
 movs r4,#0
 ldr pc,=0xe0b9cd69

/* E0B9CAE4, 8 bytes: mov r3,r0; ldr r0,[r4,#0x1c]; movs r1,#0; b E0B9CB0C. r0 the function, r4 the record, r5 its list; lr is saved. Its name. */
entry focus_buttons_guide_entry
 mov r5,r0
 mov r1,r0
 mov r0,r4
 bl focus_buttons_shown
 mov r3,r5
 ldr r5,[r0,#0x18]
 ldr r0,[r0,#0x1c]
 movs r1,#0
 ldr pc,=0xe0b9cb0d

/* E0C44E78, 8 bytes: ldr r5,[r0]; ldr r6,[r4,#0x20]; cmp r5,#0x89; beq E0C44EA4. r0 the chosen entry, r4 the page's data; r1-r3 are free, lr is saved. */
entry focus_buttons_chosen_entry
 ldr r6,[r4,#0x20]
 ldr r1,[r0]
 ldr r2,[r4,#0x1c]
 mov r0,r6
 bl focus_buttons_choose
 mov r5,r0
 cmp r5,#0x89
 beq 1f
 ldr pc,=0xe0c44e81
1:
 ldr pc,=0xe0c44ea5

/* E0729304, 8 bytes: mov r3,r0; ldr r0,=0x13eda4; push {r4,lr}; movs r4,#0. (button): its function in photos. */
entry focus_buttons_get_entry
 push {r0,lr}
 bl 1f
 pop {r1,r2}
 mov lr,r2
 b focus_buttons_get
1:
 mov r3,r0
 ldr r0,=0x13eda4
 push {r4,lr}
 movs r4,#0
 ldr pc,=0xe072930d

/* E0B164F6, 10 bytes: cmp r4,#0x44; mov.w r8,#1; movw r7,#0x2002, then beq. Canon's start of a button's function, after its tests: r4 the function, r6 the
 * event; r0-r3 are free. E0B1652E: done. */
entry focus_buttons_invoke_entry
 mov r0,r4
 mov r1,r6
 bl focus_buttons_invoke
 cbnz r0,1f
 mov.w r8,#1
 movw r7,#0x2002
 cmp r4,#0x44
 ldr pc,=0xe0b16501
1:
 ldr pc,=0xe0b1652f

/* E07D43B6, 10 bytes: ldr r1,=0x171d8; mov r2,r0; movs r0,#1; cmp r2,#1; ldr r1,[r1,#4], then beq. (which): one of four settings, 1 "Image review". */
entry focus_ahead_review_entry
 push {r0-r3,r12,lr}
 mov r1,lr
 bl focus_ahead_review
 cmp r0,#0
 pop {r0-r3,r12,lr}
 bne 1f
 ldr r1,=0x171d8
 mov r2,r0
 movs r0,#1
 ldr r1,[r1,#4]
 cmp r2,#1
 ldr pc,=0xe07d43c1
1:
 movs r0,#0
 bx lr

/* E0724104, 8 bytes: push.w {r4-r8,lr}; mov r6,r1; ldr r1,=0xe1700540. (card, KB free, the rest). */
entry focus_ahead_space_entry
 push {r0,r1,r4,lr}
 mov r4,lr
 bl 1f
 mov r3,r0
 ldr r0,[sp]
 ldr r1,[sp,#4]
 mov r2,r4
 str r3,[sp]
 bl focus_ahead_space
 pop {r0,r1,r4,pc}
1:
 push.w {r4-r8,lr}
 mov r6,r1
 ldr r1,=0xe1700540
 ldr pc,=0xe072410d

/* "Limit subject to detect" in Canon's page for "Limit AF methods" (focus_limit.c).
 * E0A31578, 8 bytes: push {r4,r5,r6,lr}; mov r5,r1; ldr r4,=0xe1cfd018; mov r1,r0. (line, to): how its page is opened, 1 if it has one. */
entry focus_limit_opener_entry
 push {r4,r5,r6,lr}
 mov r5,r1
 mov r4,r0
 bl focus_limit_opener
 cbz r0,1f
 pop {r4,r5,r6,pc}
1:
 mov r1,r4
 ldr r4,=0xe1cfd018
 ldr pc,=0xe0a31581

/* E0AB08D8, 10 bytes: push {r4,r5,r6,lr}; movs r5,r1; mov r3,r0; mov.w r4,#1. (line, to): the page opens. The flags of r5 are used after the return. */
entry focus_limit_open_entry
 push {r4,r5,r6,lr}
 mov r5,r1
 mov r6,r0
 bl focus_limit_open
 cbz r0,1f
 pop {r4,r5,r6,pc}
1:
 mov r3,r6
 mov.w r4,#1
 movs r5,r5
 ldr pc,=0xe0ab08e3

/* E0AB0A40, 8 bytes: ldr r2,=0xe1feec78; push {r4,lr}; movs r4,#0; adds r2,#0x88. (setting): how many boxes. */
entry focus_limit_count_entry
 push {r4,lr}
 mov r4,r0
 bl focus_limit_count
 cbz r0,1f
 pop {r4,pc}
1:
 mov r0,r4
 ldr r2,=0xe1feec78
 movs r4,#0
 adds r2,#0x88
 ldr pc,=0xe0ab0a49

/* E0AB0A6A, 10 bytes: push {r4,r5,r6,lr}; movs r5,#0; ldr r4,=0xe1feec78; mov r2,r5; adds r4,#0x88. (setting, box): its name. */
entry focus_limit_name_entry
 push {r4,r5,r6,lr}
 mov r5,r0
 mov r6,r1
 movs r2,#0
 bl focus_limit_box
 cbz r0,1f
 pop {r4,r5,r6,pc}
1:
 mov r0,r5
 mov r1,r6
 movs r5,#0
 ldr r4,=0xe1feec78
 mov r2,r5
 adds r4,#0x88
 ldr pc,=0xe0ab0a75

/* E0AB0AB0, 8 bytes: push {r4,r5,r6,lr}; movs r5,#0; ldr r4,=0xe1feec78; mov r2,r5. (setting, box): its picture. */
entry focus_limit_picture_entry
 push {r4,r5,r6,lr}
 mov r5,r0
 mov r6,r1
 movs r2,#1
 bl focus_limit_box
 cbz r0,1f
 pop {r4,r5,r6,pc}
1:
 mov r0,r5
 mov r1,r6
 movs r5,#0
 ldr r4,=0xe1feec78
 mov r2,r5
 ldr pc,=0xe0ab0ab9

/* E0AB0C7C, 8 bytes: cmp r0,#3; beq E0AB0C98; cmp r0,#7; beq E0AB0C9E. (setting, value) was chosen. */
entry focus_limit_set_entry
 push {r0,r1,r4,lr}
 bl focus_limit_set
 mov r2,r0
 pop.w {r0,r1,r4,lr}
 cbz r2,1f
 bx lr
1:
 cmp r0,#3
 beq 2f
 cmp r0,#7
 beq 3f
 ldr pc,=0xe0ab0c85
2:
 ldr pc,=0xe0ab0c99
3:
 ldr pc,=0xe0ab0c9f

/* E0AB0CB0, 8 bytes: push {r4,lr}; movs r4,#0; cmp r0,#3; beq E0AB0CC8. (setting): its value. */
entry focus_limit_get_entry
 push {r4,lr}
 mov r4,r0
 mov r1,lr
 bl focus_limit_get
 cbz r0,1f
 pop {r4,pc}
1:
 mov r0,r4
 movs r4,#0
 cmp r0,#3
 beq 2f
 ldr pc,=0xe0ab0cb9
2:
 ldr pc,=0xe0ab0cc9

/* E0AB0B58, 8 bytes: mov r3,r0; movs r0,#0; cmp r2,#0; beq E0AB0B6C. (setting, item, items): Canon's third box, "1-point AF", keeps its tick. None of ours does. */
entry focus_limit_locked_entry
 push {r0,r1,r2,lr}
 bl focus_limit_count
 cmp r0,#0
 pop.w {r0,r1,r2,lr}
 bne 1f
 mov r3,r0
 movs r0,#0
 cmp r2,#0
 beq 2f
 ldr pc,=0xe0ab0b61
1:
 movs r0,#0
2:
 bx lr

/* E0AB0F0E, 12 bytes: ldr r2,=0xe1feec78; push {r4,lr}; movs r4,#0; mov r1,r4; add.w r3,r1,r1,lsl #2. (setting): INFO, Canon's help. Ours has none. */
entry focus_limit_help_entry
 push {r4,lr}
 mov r4,r0
 bl focus_limit_count
 cbz r0,1f
 movs r0,#0
 pop {r4,pc}
1:
 mov r0,r4
 ldr r2,=0xe1feec78
 movs r4,#0
 mov r1,r4
 add.w r3,r1,r1,lsl #2
 ldr pc,=0xe0ab0f1b

/* Whole area tracking (focus_track.c).
 * E039BCAE, 12 bytes: ldr.w r0,[r4,#0x534]; beq E039BCDE; ldr r0,[r0,#8]; bl E07465D8. The flags: button 3 has the AF method. Any r0 but 0: Face+Tracking.
 * lr is saved in the function. */
entry focus_track_method_entry
 ldr.w r0,[r4,#0x534]
 beq 1f
 ldr r0,[r0,#8]
 bl focus_track_method
 ldr pc,=0xe039bcbb
1:
 ldr pc,=0xe039bcdf

/* E06D5D6A, 10 bytes: movs r2,#0; movs r1,#4; mov r0,sp; bl E06DB36A: AF starts. r6 is 1 when it has to; r4 and r5 are live, lr is saved. */
entry focus_track_start_entry
 mov r0,r6
 bl focus_track_start
 cbnz r0,1f
 movs r2,#0
 movs r1,#4
 mov r0,sp
 ldr r3,=0xe06db36b
 blx r3
1:
 ldr pc,=0xe06d5d75

/* E06D747A, 10 bytes: push {r0-r6,lr}; mov r4,r0; ldr r5,=0x12694; mov r2,r0; mov r1,sp. r0 the button's function: 10 AF-ON, 9. */
entry focus_track_button_entry
 push {r0-r6,lr}
 mov r4,r0
 bl focus_track_button
 ldr r5,=0x12694
 mov r0,r4
 mov r2,r4
 mov r1,sp
 ldr pc,=0xe06d7485

/* E06D76D0, 8 bytes: bl E02FBE10; pop.w {r0-r8,pc}. r4 the function that was let go. */
entry focus_track_released_entry
 mov r0,r4
 bl focus_track_released
 ldr r3,=0xe02fbe11
 blx r3
 pop.w {r0-r8,pc}

/* E06D5DF4, 10 bytes: bl E06DB3BC (sp, 4, 0: AF stops); ldr r0,[r5,#4]; ldr.w r1,[r0,#0xc10]. */
entry focus_track_stopped_entry
 ldr r3,=0xe06db3bd
 blx r3
 bl focus_track_stopped
 ldr r0,[r5,#4]
 ldr.w r1,[r0,#0xc10]
 ldr pc,=0xe06d5dff

/* E06D1860, 14 bytes: add.w r0,r0,#0x2000; ldr.w r1,[r0,#0xb98]; cbnz r1,E06D1876; ldr.w r0,[r0,#0x820]: the initial AF point. lr is saved. */
entry focus_track_frame_entry
 add.w r0,r0,#0x2000
 ldr.w r1,[r0,#0xb98]
 cbnz r1,1f
 ldr.w r0,[r0,#0x820]
 bl focus_track_begins
 ldr pc,=0xe06d186f
1:
 ldr pc,=0xe06d1877

/* E05E86B8, 8 bytes: strd r2,r1,[sp]; movs r1,#2; str r0,[sp,#8]. r0 the initial AF point, r1 the AF operation, r2 the AF method, r4 the answer; lr is saved. */
entry focus_track_follow_entry
 strd r2,r1,[sp]
 str r0,[sp,#8]
 mov r0,r2
 mov r2,r4
 bl focus_track_single
 mov r4,r0
 ldrd r2,r1,[sp]
 ldr r0,[sp,#8]
 movs r1,#2
 ldr pc,=0xe05e86c1

/* E05ECA04, 8 bytes: ldr r2,=0xe0e36cf8; movw r1,#0x65a; mov r0,r4. r4 the tracker's state, r6 the flags; lr is saved. */
entry focus_track_shown_entry
 mov r0,r6
 mov r1,r4
 bl focus_track_shown
 mov r6,r0
 ldr r2,=0xe0e36cf8
 movw r1,#0x65a
 mov r0,r4
 ldr pc,=0xe05eca0d

/* E05ED9DC, 10 bytes: ldr.w r8,=0x8b24; movs r7,#0; str.w r7,[r4,#0x150]. r4 the tracker's state; lr is saved, r8 and r7 are set here. */
entry focus_track_over_entry
 mov r0,r4
 bl focus_track_over
 ldr.w r8,=0x8b24
 movs r7,#0
 str.w r7,[r4,#0x150]
 ldr pc,=0xe05ed9e7

/* The line in Canon's menu. E0A5624E, 12 bytes: movs r0,#0xdb; nop; movs r5,#0; mov r7,r0; mov.w sb,#0x10: how many lines there are. */
entry focus_track_count_entry
 movs r0,#0xe0
 movs r5,#0
 mov r7,r0
 mov.w sb,#0x10
 ldr pc,=0xe0a5625b

/* E0A5625C, 10 bytes: mov r2,sb; mov r1,sp; mov r0,r5; bl E0B2F2C8: line r5, to the stack. */
entry focus_track_place_entry
 mov r0,r5
 mov r1,sp
 bl focus_track_place
 ldr pc,=0xe0a56267

/* E0B2F2F8, 8 bytes: push {r4,r5,r6,lr}; cmp r2,#0x10; mov r3,r2; bhs .. : (line, to, bytes). */
entry focus_track_line_entry
 push {r4,r5,r6,lr}
 mov r4,r0
 mov r5,r1
 mov r6,r2
 bl focus_track_line
 cbz r0,1f
 movs r0,#0
 pop {r4,r5,r6,pc}
1:
 mov r0,r4
 mov r1,r5
 mov r2,r6
 cmp r2,#0x10
 bhs 2f
 mov r3,r2
 ldr pc,=0xe0b2f301
2:
 ldr pc,=0xe0b2f30d

/* E0B2F3C4, 8 bytes: push {r4,r5,r6,lr}; cmp r2,#0x18; mov r5,r1; mov r4,r0. */
entry focus_track_look_entry
 push {r4,r5,r6,lr}
 mov r4,r0
 mov r5,r1
 mov r6,r2
 cmp r2,#0x18
 blo 1f
 bl focus_track_look
 cbz r0,1f
 movs r0,#0
 pop {r4,r5,r6,pc}
1:
 mov r0,r4
 mov r1,r5
 mov r2,r6
 cmp r2,#0x18
 ldr pc,=0xe0b2f3cd

/* E0A81D98, 12 bytes: bl E0B2F40A; mov r2,r8; mov r1,sp; bl E0B2F38C. r0 a line; lr is saved. */
entry focus_track_page_look_entry
 mov r5,r0
 mov r1,sp
 bl focus_track_look
 cbnz r0,1f
 mov r0,r5
 ldr r3,=0xe0b2f40b
 blx r3
 mov r2,r8
 mov r1,sp
 ldr r3,=0xe0b2f38d
 blx r3
1:
 ldr pc,=0xe0a81da5

/* E0A55CD6, 10 bytes: push.w {r0-r8,sb,sl,lr}; movs r4,#0; mov r8,r1; mov r7,r0: (page, line) in which modes it may be used. */
entry focus_track_modes_entry
 sub.w r3,r1,#0x1f0
 cmp r3,#4
 bhi 1f
 movs r0,#5
 ldr pc,=0xe0a55bfd
1:
 push.w {r0-r8,sb,sl,lr}
 movs r4,#0
 mov r8,r1
 mov r7,r0
 ldr pc,=0xe0a55ce1

/* E0A566F8, 8 bytes: push.w {r0,r1,r2,r4-r8,sb,sl,fp,lr}; movs r5,r0; sub sp,#0x1e0. (window, item, line): its value now. */
entry focus_track_show_entry
 sub.w r3,r2,#0x1f0
 cmp r3,#4
 bhi 1f
 cbz r0,1f
 b focus_track_show
1:
 cmp r2,#0xcf
 bne 2f
 cbz r0,2f
 b focus_eye_show
2:
 push.w {r0,r1,r2,r4,r5,r6,r7,r8,sb,sl,fp,lr}
 sub sp,#0x1e0
 movs r5,r0
 ldr pc,=0xe0a56701

/* E0A5B116, 10 bytes: push {r4,lr}; cmp r0,#0xc8; mov r4,r1; beq E0A5B204; bgt E0A5B1B6. (line, which of its values) was chosen. */
entry focus_track_choose_entry
 sub.w r3,r0,#0x1f0
 cmp r3,#4
 bhi 4f
 b focus_track_choose
4:
 cmp r0,#0xcf
 bne 1f
 mov r0,r1
 b focus_eye_choose
1:
 push {r4,lr}
 mov r4,r1
 cmp r0,#0xc8
 beq 2f
 bgt 3f
 ldr pc,=0xe0a5b121
2:
 ldr pc,=0xe0a5b205
3:
 ldr pc,=0xe0a5b1b7

/* E0B5C6D2, 10 bytes: push {r4,lr}; bl E07D8532; cmp r0,#2; beq E0B5C6E0. A whole function: is "Eye detection" grey? */
entry focus_eye_blocked_entry
 b focus_eye_blocked

/* In Canon's detection library, as focus_auto_taken_1_entry (focus_auto.c calls these). 7908E: bl 78E2C, r0 and r4 the person. 790C2: after the way for a chosen eye. */
entry focus_eye_target_entry
 push {r4,lr}
 bl focus_eye_target
 cmp r0,#0
 pop {r4,lr}
 beq 1f
 movw lr,#0x90c3
 movt lr,#7
1:
 bx lr

/* 79548: ldr.w r1,[r0,#0x1e4]. */
entry focus_eye_late_entry
 push {r0,r2,r3,r12,lr}
 sub sp,#4
 ldr.w r0,[r0,#0x1e4]
 bl focus_eye_late
 mov r1,r0
 add sp,#4
 pop {r0,r2,r3,r12,pc}

/* 6E01A: ldr.w r0,[r5,#0xd40]. r4 the thing. */
entry focus_eye_followed_entry
 push {r1-r3,lr}
 mov r0,r4
 ldr.w r1,[r5,#0xd40]
 bl focus_eye_followed
 pop {r1-r3,pc}

/* 6DC90: ldr.w r2,[r4,#0xd64]. r0 and r1 the two eyes' finds, their places 8 on; r6 the first eye of the thing. 6DC1E: they stay so, 6DCD0: change them. */
entry focus_eye_found_entry
 push {r0,r1,r3,lr}
 add.w r2,r1,#8
 add.w r1,r0,#8
 sub.w r0,r6,#0x7c
 bl focus_eye_found
 mov r2,r0
 pop {r0,r1,r3,lr}
 cmp r2,#1
 beq 1f
 bhi 2f
 ldr.w r2,[r4,#0xd64]
 bx lr
1:
 movw lr,#0xdc1f
 b 3f
2:
 movw lr,#0xdcd1
3:
 movt lr,#6
 bx lr

/* 6DD54: bl 6DB0C: (place, place, x, y): is the first one to stay the first? r6 the first eye of the thing. */
entry focus_eye_first_entry
 push {r0-r3,r4,lr}
 mov r2,r1
 mov r1,r0
 sub.w r0,r6,#0x7c
 bl focus_eye_found
 mov r12,r0
 pop {r0-r3,r4,lr}
 cmp.w r12,#1
 beq 1f
 bhi 2f
 movw r12,#0xdb0d
 movt r12,#6
 bx r12
1:
 movs r0,#1
 bx lr
2:
 movs r0,#0
 bx lr

/* Open gate (focus_gate.c), only in a build with FB_GATE.
 * E06E5A3A, 10 bytes: ldr r0,[r5]; movs r1,#3; mov r3,r6; adr r2,E06E5D68; str r0,[sp]. r4 the state, r5 where the mode is, r6 the core, r10 a movie's lookup. */
#if FB_GATE
entry focus_gate_mode_entry
 mov r0,r4
 mov r1,r5
 mov r2,r6
 mov r3,r10
 bl focus_gate_mode
 ldr r0,[r5]
 movs r1,#3
 mov r3,r6
 ldr r2,=0xe06e5d68
 str r0,[sp]
 ldr pc,=0xe06e5a45

/* E034B098, 8 bytes: mov r4,r0; ldr.w r5,[r0,#0x21c]; movs r1,#3. r0 to r3 are saved for room only. */
entry focus_gate_picture_entry
 mov r4,r0
 ldr.w r5,[r0,#0x21c]
 mov r0,r5
 bl focus_gate_picture
 mov r0,r4
 movs r1,#3
 ldr pc,=0xe034b0a1

/* E0587FD8, 8 bytes: push {r4,lr}; bl E09FA3EC; ldr r2,[r0]. Gives the address of a row. */
entry focus_gate_reader_entry
 push {r4,lr}
 mov r4,r0
 bl focus_gate_reader
 cbz r0,1f
 pop {r4,pc}
1:
 mov r0,r4
 ldr r1,=0xe09fa3ed
 blx r1
 ldr r2,[r0]
 ldr pc,=0xe0587fe1

/* E07F63FA, 10 bytes: add.w r0,r0,r0,lsl #4; add.w r2,r0,r0,lsl #1; ldr r0,=E0F31BB0. */
entry focus_gate_size_entry
 push {r0,r1,r2,lr}
 bl focus_gate_size
 cmp r0,#0
 pop {r0,r1,r2,lr}
 it ne
 bxne lr
 add.w r0,r0,r0,lsl #4
 add.w r2,r0,r0,lsl #1
 ldr r0,=0xe0f31bb0
 ldr pc,=0xe07f6405

/* E037D448, 8 bytes: push {r4,r5,r6,lr}; cmp r2,#0xb; mov.w r4,#0xf00. Canon's runs whole, then ours sees what it gave. The branch after it needs the flags of cmp. */
entry focus_gate_shown_entry
 push {r0,r1,r2,lr}
 bl 1f
 pop {r0,r1}
 bl focus_gate_shown
 pop {r2,pc}
1:
 push {r4,r5,r6,lr}
 cmp r2,#0xb
 mov.w r4,#0xf00
 ldr pc,=0xe037d451

/* E03833F6, 10 bytes: ldr r3,=000273EC; push {r4,r5}; subs r3,#0x44; ldr r3,[r3,#0xc]; cbz r3,E0383448. Canon's runs whole, then ours sees what it gave. */
entry focus_gate_raw_entry
 push {r0,r1,r2,lr}
 bl 1f
 pop {r0,r1}
 bl focus_gate_raw
 pop {r2,pc}
1:
 ldr r3,=0x273b4
 push {r4,r5}
 ldr r3,[r3]
 cbz r3,2f
 ldr pc,=0xe0383401
2:
 ldr pc,=0xe0383449

/* E08EE79E, 10 bytes: push.w {r4-r9,lr}; mov r8,r3; sub sp,#0x14; mov r9,r2. */
entry focus_gate_measure_entry
 push {r1,r2,r3,lr}
 bl focus_gate_measure
 pop {r1,r2,r3,lr}
 push.w {r4,r5,r6,r7,r8,r9,lr}
 mov r8,r3
 sub sp,#0x14
 mov r9,r2
 ldr pc,=0xe08ee7a9

/* E05007A2, 10 bytes: ldr.w r0,[r4,#0xb0]; strh.w r6,[sp,#0x18]; str r7,[sp,#8]. r6, r7: width and height of the ring's pictures; r10: bytes for a small table of each of 10 pictures,
   0x2a00 each at 2704 lines. Canon's 0x15180 is for 2160; its reserved memory has 1 MB left (0x19634f00 at E03A1BD4). */
entry focus_gate_ring_entry
 push {r0,r1,r2,r3,r12,lr}
 mov r0,r6
 mov r1,r7
 bl focus_gate_ring
 mov r7,r0
 movw r1,#2704
 cmp r0,r1
 it eq
 moveq.w r10,#0x1a400
 pop {r0,r1,r2,r3,r12,lr}
 ldr.w r0,[r4,#0xb0]
 strh.w r6,[sp,#0x18]
 str r7,[sp,#8]
 ldr pc,=0xe05007ad

/* E038D098, 8 bytes: push {r4,r5,r6,lr}; mov.w r3,#0x10e0; asrs r4,r3,#1. Canon's runs whole, then ours sees what it gave. */
entry focus_gate_movie_entry
 push {r1,r2,r3,lr}
 bl 1f
 pop {r0,r1}
 bl focus_gate_movie
 pop {r3,pc}
1:
 push {r4,r5,r6,lr}
 mov.w r3,#0x10e0
 asrs r4,r3,#1
 ldr pc,=0xe038d0a1

/* E08E1C26, 10 bytes: push {r3,r4,r5,lr}; cmp.w r0,#0x280; ldr r3,=0xa030; ldr r3,[r3]. The player's check of the size (r0, r1) and pictures a second (r2): 4096 x 2704 passes as 4096 x 2160. */
entry focus_gate_play_entry
 push {r3,r4,r5,lr}
 cmp.w r0,#0x1000
 bne 1f
 cmp.w r1,#2704
 bne 1f
 mov.w r1,#2160
1:
 ldr r3,=0xa030
 ldr r3,[r3]
 cmp.w r0,#0x280
 ldr pc,=0xe08e1c31

/* E03B28F4, 8 bytes: cmp.w r8,#0x1000; beq E03B2946; lsls r1,r1,#1. The encoder looks its size up (r8, r6) and stops the camera at one that it does not know: 4096 x 2704 is number 4 as 4096 x 2160. */
entry focus_gate_encoder_entry
 cmp.w r8,#0x1000
 beq 1f
 lsls r1,r1,#1
 ldr pc,=0xe03b28fd
1:
 cmp.w r6,#2704
 beq 2f
 ldr pc,=0xe03b2947
2:
 movs r7,#4
 ldr pc,=0xe03b297d

/* E0CF51DA, 10 bytes: push {r4,lr}; bl E07C46C8; cmp r0,#0xe; beq E0CF51F4. 1: a photo mode. */
entry focus_gate_photo_entry
 push {r4,lr}
 mov r4,r0
 bl focus_gate_no_photo
 cbz r0,1f
 movs r0,#0
 pop {r4,pc}
1:
 mov r0,r4
 ldr r1,=0xe07c46c9
 blx r1
 cmp r0,#0xe
 beq 2f
 ldr pc,=0xe0cf51e5
2:
 ldr pc,=0xe0cf51f5
#endif

.ltorg

.section .note.GNU-stack,"",%progbits
