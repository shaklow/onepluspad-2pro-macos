/* SPDX-License-Identifier: BSD-2-Clause-Patent */
.section .text.entry,"ax",%progbits
.global _start
.type _start,%function
_start:
    ldr x8, =REQUEST_BASE
    mov w9, #REQUEST_SLOTS
    ldr x10, =ANDROID_REQUEST
    ldr x11, =MACOS_REQUEST
    mov w12, wzr                // an Android request takes priority
    mov w13, wzr                // a macOS request was seen
    mov w14, wzr                // a macOS request did not clear
.Lscan:
    ldr x15, [x8]
    cmp x15, x10
    cset w16, eq
    orr w12, w12, w16
    cmp x15, x11
    b.ne .Lnext
    mov w13, #1
    str xzr, [x8]
    dsb sy
    ldr x15, [x8]
    cmp x15, xzr
    cset w16, ne
    orr w14, w14, w16
.Lnext:
    add x8, x8, #REQUEST_STRIDE
    subs w9, w9, #1
    b.ne .Lscan
    orr w12, w12, w14
    cbnz w12, .Lnormal
    cbz w13, .Lnormal
    adr x16, _start
    ldr x17, =MACOS_DELTA
    add x16, x16, x17
    br x16
.Lnormal:
    // Pass the ABL arguments to the original Mu/Android dispatcher intact.
    adr x16, _start
    ldr x17, =MU_DELTA
    sub x16, x16, x17
    br x16
.size _start, .-_start
.section .note.GNU-stack,"",%progbits
