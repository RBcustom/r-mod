/* Opt-in --crop-ratio (crop_ratio.h): the Quick Control screen's event handler, E0B44620, 8 bytes 2de9fc478146454e:
 *   E0B44620  stmdb sp!,{r2-r10,lr}
 *   E0B44624  mov r9,r0
 *   E0B44626  ldr r6,[pc,#276]      @ literal E0B4473C = 0x000359B8
 * No branch lands inside. r2 = event. Only the INFO event calls C; then, as for every event, Canon's code runs. */
.syntax unified
.cpu cortex-a9
.thumb
.section .resident_text,"ax",%progbits
.balign 4
.thumb_func
.global crop_ratio_entry
.type crop_ratio_entry,%function
crop_ratio_entry:
 push {r0-r3,r12,lr}
 ldr r12,=0x1000000e
 cmp r2,r12
 bne 1f
 mov r0,r2
 bl crop_ratio_key
1:
 pop {r0-r3,r12,lr}
 stmdb sp!,{r2-r10,lr}
 mov r9,r0
 ldr r6,=0x000359b8
 ldr pc,=0xe0b44629
.size crop_ratio_entry,.-crop_ratio_entry
.ltorg
