/* Issue #42, opt-in --shutter-count in a build without the XPan crop: the entry of Canon's string getter E0B5D22C,
 * 8 bytes (push {r4,r5,r6,lr}; mov r4,r0; movs r1,#1; movs r0,#14). With the crop, q_label_hooks.S owns this window. */
.syntax unified
.cpu cortex-a9
.thumb
#include "shutter_label.inc"
.section .resident_text,"ax",%progbits
.balign 4
.global shutter_label_entry
.type shutter_label_entry,%function
.thumb_func
shutter_label_entry:
 push {r1,lr}
 shutter_label_test .Lserve
 ldmia.w sp!,{r1,lr}
 b.w shutter_label_original
.Lserve:
 shutter_label_serve shutter_label_original
.size shutter_label_entry,.-shutter_label_entry
.balign 4
.global shutter_label_original
.type shutter_label_original,%function
.thumb_func
shutter_label_original:
 push {r4,r5,r6,lr}
 mov r4,r0
 movs r1,#1
 movs r0,#14
 ldr pc,=0xe0b5d235
.size shutter_label_original,.-shutter_label_original
.ltorg
.section .note.GNU-stack,"",%progbits
