# Hello UART example for QEMU virt machine (riscv64).
#
# Toolchain: clang + ld.lld (works cross-platform incl. Windows + LLVM).
# If you'd rather use the GNU toolchain, see the alternative recipe below.

CC      ?= clang
LD      ?= ld.lld
OBJCOPY ?= llvm-objcopy

# Compiler-specific flags. clang needs --target=, gcc doesn't.
# Override CFLAGS_TARGET="" when using a riscv-prefixed gcc.
CFLAGS_TARGET ?= --target=riscv64
CFLAGS  ?= $(CFLAGS_TARGET) -march=rv64gc -mabi=lp64d -mno-relax \
           -ffreestanding -nostdlib -fno-pie -g -O0
LDFLAGS ?= -T linker.ld --no-relax -nostdlib

SRC := hello.S
OBJ := hello.o
ELF := hello.elf
BIN := hello.bin

all: $(ELF) $(BIN)

$(OBJ): $(SRC)
	$(CC) $(CFLAGS) -c $< -o $@

$(ELF): $(OBJ) linker.ld
	$(LD) $(LDFLAGS) $(OBJ) -o $@

$(BIN): $(ELF)
	$(OBJCOPY) -O binary $< $@

clean:
	rm -f $(OBJ) $(ELF) $(BIN)

# Convenience: launch QEMU manually (without going through the MCP server).
run: $(ELF)
	qemu-system-riscv64 -machine virt -nographic -bios default -kernel $(ELF)

# Same, frozen for GDB attach.
debug: $(ELF)
	qemu-system-riscv64 -machine virt -nographic -bios default \
	    -kernel $(ELF) -S -gdb tcp::1234

.PHONY: all clean run debug

# ----- GNU toolchain alternative -----
# CC=riscv64-unknown-elf-gcc LD=riscv64-unknown-elf-ld \
#   OBJCOPY=riscv64-unknown-elf-objcopy CFLAGS_TARGET= make
