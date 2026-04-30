# TODO

MVP 之外的事项。按预计价值/痛点排序。

## 高价值

- [ ] **多 session 路由**：用 `session_id` 分支多个 (qemu, gdb, workdir) 三元组；端口池
- [ ] **rebuild + relaunch 一步**：`kernel_build_and_launch` 包 make + qemu_launch，错误高亮
- [ ] **watch 表达式自动求值**：每次 stop 后批量 `-data-evaluate-expression`，结果回传
- [ ] **gdb MI raw log 落盘**：`.qemu-mcp/session/gdb-mi.log`，方便排查 agent 卡在哪一步

## 中价值

- [ ] riscv32 默认 profile（教学场景）
- [ ] arm / x86 默认 profile（让该项目跨架构通用）
- [ ] **QMP 通道**：snapshot/restore、注入中断、热加载固件、查看 cpu/mem 拓扑
- [ ] **多串口**：`-serial file:console -serial file:debug`，分别可读
- [ ] gdbserver **重连**：QEMU 重启后 gdb 自动 re-attach
- [ ] OpenSBI / U-Boot 启动模板：fw_jump / fw_payload / fw_dynamic 三种 flow 的 cookbook

## 低价值 / 锦上添花

- [ ] Web UI / TUI 旁路：人类也能看 serial、断点列表，不强 agent 触发
- [ ] 单步性能：批量化 MI 调用、复用 token 流水线
- [ ] Linux runner CI：跑 `examples/hello_uart` 端到端 smoke
- [ ] 一个示例集成 rCore-Tutorial / xv6-riscv 的指南（不内置子模块）
- [ ] 把 `serial_read` 包成 MCP resource（等 FastMCP 订阅 API 成熟）
- [ ] dap-mode/DAP 转换层（让 vscode 也能用本服务）

## 已知坑

- `gdb_continue` 长跑结束后才返回 `*stopped`；若内核进入死循环，靠 `timeout_s` + `gdb_interrupt` 救出。考虑给 `gdb_continue` 加 `until_serial_match` 的辅助参数
- `-data-disassemble` 的 end addr 是字节数，本实现简化为 `count*4`（适合纯 `rv64gc` 非压缩；遇到 `rv64gc+c` 可能截断），需要更准 disasm 时改用 `-data-disassemble -s addr -n count -- 0` (gdb >= 12)
- Windows 下 qemu 输出的 ANSI 序列没法直接渲染，但写到 `serial.log` 没影响
