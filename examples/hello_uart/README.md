# hello_uart

最小可调试的 RISC-V 内核示例，用来验证 `kkk-qemu-mcp` 端到端能跑通。

## 做了什么

- 链接到 `0x80200000`（QEMU `virt` + `-bios default` 的 OpenSBI 跳转目标）
- 直接往 NS16550 UART (`0x10000000`) 写字符串 `Hello, RISC-V!\n`
- 然后 `wfi` 死循环

## 编译

```bash
cd examples/hello_uart
make           # 产出 hello.elf 和 hello.bin
```

需要 `clang`、`ld.lld`、`llvm-objcopy`（LLVM 套件自带）。GNU 工具链方案见 Makefile 注释。

## 手动跑一遍（不经过 MCP）

```bash
make run       # 直接看到 "Hello, RISC-V!"  (Ctrl-A X 退出 qemu)
```

## 经过 MCP 跑一遍

在 Claude Code 里依次调：

```
qemu_launch(kernel="<absolute path to hello.elf>", freeze=true)
gdb_attach(elf="<absolute path to hello.elf>")
gdb_break("main")
gdb_continue()                # 在 main 停下
gdb_read_regs(group="general")
gdb_read_regs(group="csr")    # 看 mstatus / satp 等
gdb_continue(timeout_s=2)     # 跑完进死循环 -> 超时返回 running
serial_read()                 # 应该看到 "Hello, RISC-V!"
qemu_stop()
```
