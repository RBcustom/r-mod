/* Issue #34 (preview_fix.h). Each entry calls one C function and then runs the Canon instructions it replaced.
 * Canon's two sets of steps differ only in addresses. */
.syntax unified
.cpu cortex-a9
.thumb
.section .resident_text,"ax",%progbits

.macro ENTRY name
.balign 4
.thumb_func
.global \name
.type \name,%function
\name:
.endm
.macro DONE name
.size \name,.-\name
.ltorg
.endm

/* Resize job entry, 10 bytes: push {r4,lr}; mov r4,r0; mov r1,r0; ldr r0,=copy; movs r2,#48. r0 = job,
 * r4 = the caller's request. */
.macro RESIZE copy,resume
 mov r2,r4
 mov r3,lr
 mov r4,r0
 bl xpan_preview_resize
 mov r1,r4
 ldr r0,=\copy
 movs r2,#48
 ldr pc,=\resume
.endm
ENTRY xpan_preview_resize_entry /* E0CD95EA */
 push {r4,lr}
 movs r1,#0
 RESIZE 0x00183870,0xe0cd95f5
DONE xpan_preview_resize_entry
ENTRY xpan_preview_resize2_entry /* E01672AC */
 push {r4,lr}
 ldr r1,=0x0003080c /* the path kind */
 ldr r1,[r1]
 RESIZE 0x001838a0,0xe01672b7
DONE xpan_preview_resize2_entry

/* Tail of the thumbnail resize, 10 bytes: mov r0,sp; bl engine; add sp,#124; pop {r4-r7,pc}. SP = the request. */
.macro THUMB engine
 mov r0,sp
 bl xpan_preview_thumb
 mov r0,sp
 ldr r3,=\engine
 blx r3
 add sp,#124
 pop {r4,r5,r6,r7,pc}
.endm
ENTRY xpan_preview_thumb_entry /* E0CD87D6 */
 THUMB 0xe0d06775
DONE xpan_preview_thumb_entry
ENTRY xpan_preview_thumb2_entry /* E0CD8AB4 */
 THUMB 0xe0181f07
DONE xpan_preview_thumb2_entry

/* Preview encoder with its record chosen, 8 bytes: ldr r0,[r4,#12]; ldrd r1,r2,[r4]; subs r0,r0,#1.
 * r4 = record, r5 = job. */
.macro ENCODE resume
 mov r0,r4
 mov r1,r5
 bl xpan_preview_record
 mov r4,r0
 ldr r0,[r4,#12]
 ldrd r1,r2,[r4]
 subs r0,r0,#1
 ldr pc,=\resume
.endm
ENTRY xpan_preview_encode_entry /* E0CD8C7C */
 ENCODE 0xe0cd8c85
DONE xpan_preview_encode_entry
ENTRY xpan_preview_encode2_entry /* E0CD8D7C */
 ENCODE 0xe0cd8d85
DONE xpan_preview_encode2_entry
.section .note.GNU-stack,"",%progbits
