/* Opt-in --crop-ratio (crop_menu.h).
 *   E0BC6284  stmdb sp!,{r4-r8,lr}; mov r4,r0; ldr r5,[pc,#972] @ literal E0BC6658 = 0x00037250   2de9f0410446f34d
 *   E09B1096  stmdb sp!,{r4-r11,lr}; mov.w r11,#0; sub sp,#292                                    2de9f04f4ff0000bc9b0
 * No branch lands inside either. */
#include "crop_menu.h"
.syntax unified
.cpu cortex-a9
.thumb
.section .resident_text,"ax",%progbits
/* The page's callback, r0 = event. Only three events call C; all but a used trash or INFO press go on to Canon unchanged. */
.balign 4
.thumb_func
.global crop_menu_page_entry
.type crop_menu_page_entry,%function
crop_menu_page_entry:
 push {r0-r3,r12,lr}
 cmp r0,#CROP_MENU_EVENT_TOP
 beq 1f
 ldr r12,=CROP_MENU_EVENT_TRASH
 cmp r0,r12
 beq 1f
 ldr r12,=CROP_MENU_EVENT_INFO
 cmp r0,r12
 bne 2f
1:
 bl crop_menu_event
 cbnz r0,3f
2:
 pop {r0-r3,r12,lr}
 stmdb sp!,{r4-r8,lr}
 mov r4,r0
 ldr r5,=CROP_MENU_PAGE
 ldr pc,=CROP_MENU_CALLBACK_RESUME
3:
 pop {r0-r3,r12,lr}
 movs r0,#CROP_MENU_CONSUMED
 bx lr
.size crop_menu_page_entry,.-crop_menu_page_entry
.ltorg
/* Canon's store function for typed text, r0 = type, r1 = text. Always goes on to Canon. */
.balign 4
.thumb_func
.global crop_menu_store_entry
.type crop_menu_store_entry,%function
crop_menu_store_entry:
 push {r0-r3,r12,lr}
 bl crop_menu_store
 pop {r0-r3,r12,lr}
 stmdb sp!,{r4-r11,lr}
 mov.w r11,#0
 sub sp,#292
 ldr pc,=CROP_MENU_STORE_RESUME
.size crop_menu_store_entry,.-crop_menu_store_entry
.ltorg
