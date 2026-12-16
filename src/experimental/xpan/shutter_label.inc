/* Issue #42, opt-in --shutter-count: the two menu string ids inside a hook on Canon's string getter
 * E0B5D22C. Shared by q_label_hooks.S (with the XPan crop) and shutter_label_hook.S (without it).
 * The including file provides q_label_original_getter or its equivalent as the macro's argument. */
#define SC_ASM_ID_TOTAL 0x150a /* = shutter_count.h SC_ID_TOTAL, SC_ID_MECH; tests compare them */
#define SC_ASM_ID_MECH 0x0899
/* Entered with {r1,lr} pushed. Leaves flags and every register but r1 unchanged when neither id matches. */
.macro shutter_label_test target
#if R5_SHUTTER_COUNT == 2
 subw r1,r0,#SC_ASM_ID_MECH
 cbz r1,\target
#endif
 movw r1,#SC_ASM_ID_TOTAL
 eor.w r1,r1,r0
 cbz r1,\target
.endm
/* An ordinary call of Canon's getter (r0 = id; r1-r3, r12 and flags are the callee's, as in Canon's own), then
 * shutter_count_text(id, Canon's pointer) chooses the pointer to return. */
.macro shutter_label_serve original
 ldmia.w sp!,{r1,lr}
 push {r4,lr}
 mov r4,r0
 bl \original
 mov r1,r0
 mov r0,r4
 bl shutter_count_text
 pop {r4,pc}
.endm
