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
 * All of Canon's checks up to E03E4FF6, without bracketing (outside bulb) and, with the switch, without those two. */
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

/* E0628472, 10 bytes: push.w {r4-r10,lr}; mov r10,r0; movs r0,#0x8a; sub sp,#0x18. r0 the window, r1 draw even without a change. */
entry focus_subject_icon_entry
 push {r0,r1,r4,lr}
 bl focus_subject_icon
 cmp r0,#0
 pop.w {r0,r1,r4,lr}
 beq 1f
 bx lr
1:
 push.w {r4-r10,lr}
 mov r10,r0
 movs r0,#0x8a
 sub sp,#0x18
 ldr pc,=0xe062847d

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

.section .note.GNU-stack,"",%progbits
