/* QEMU virt with `-bios default` runs OpenSBI which jumps to 0x80200000.
 * We link the kernel to that address so OpenSBI hands control directly to
 * _start.
 */

OUTPUT_ARCH(riscv)
ENTRY(_start)

MEMORY {
    RAM (rwx) : ORIGIN = 0x80200000, LENGTH = 16M
}

SECTIONS {
    . = ORIGIN(RAM);

    .text : {
        KEEP(*(.text._start))
        *(.text*)
    } > RAM

    .rodata : {
        *(.rodata*)
    } > RAM

    .data : {
        *(.data*)
    } > RAM

    .bss : {
        *(.bss*)
        *(COMMON)
    } > RAM

    /DISCARD/ : {
        *(.note*)
        *(.comment*)
        *(.eh_frame*)
        *(.riscv.attributes)
    }
}
