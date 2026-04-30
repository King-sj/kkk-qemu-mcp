// Minimal "Hello, RISC-V!" for QEMU virt machine.
//
// Boot entry is at the linker-script entry symbol `_start`.
// QEMU virt's NS16550 UART is at 0x10000000 — writing a byte to the THR
// (offset 0) prints it on the console. We bypass OpenSBI's printf and poke
// the UART directly to keep the example tiny.

    .section .text._start
    .globl _start
    .globl main
_start:
    la      sp, _stack_top
    call    main
    // fall through to hang

    .globl hang
hang:
1:  wfi
    j       1b

    // void uart_putc(char c)
    .globl uart_putc
uart_putc:
    li      t0, 0x10000000
    sb      a0, 0(t0)
    ret

    // void main(void)  -- prints "Hello, RISC-V!\n" then jumps to hang.
main:
    la      a0, hello_msg
1:  lb      a1, 0(a0)
    beqz    a1, 2f
    li      t0, 0x10000000
    sb      a1, 0(t0)
    addi    a0, a0, 1
    j       1b
2:  j       hang

    .section .rodata
hello_msg:
    .asciz "Hello, RISC-V!\n"

    .section .bss
    .align 4
    .globl _stack_bottom
_stack_bottom:
    .skip 4096
    .globl _stack_top
_stack_top:
