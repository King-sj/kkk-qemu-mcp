# kkk-qemu-mcp

> MCP server 让 Claude Code agent 直接驱动 QEMU + GDB，专为 RISC-V OS 开发。

启动内核、读串口、打断点、单步、读寄存器/CSR/内存——全部以 MCP tool 暴露给 agent，不再手动复制粘贴 gdb 脚本。

## 是什么

把以下两个能力封装成 MCP server：

- **QEMU 控制**：`qemu-system-riscv64` 子进程，带 `-s -S` GDB stub，串口落到文件
- **GDB 控制**：`gdb-multiarch --interpreter=mi3` 子进程（用 [pygdbmi](https://github.com/cs01/pygdbmi)），符号表/DWARF/RSP 全交给 GDB 做

stdio 传输给 Claude Code 本地用，SSE 传输给远程或调试用。

## 为什么

RISC-V OS 开发的常规工作流：编译 → `qemu-system-riscv64 ... -s -S` → 另开终端 `gdb-multiarch -ex "target remote :1234"` → 一堆 `b *0x80200000`、`info reg`、`x/16xb` 命令循环。

让 agent 直接调这些命令的好处：

- 不用反复贴 gdb 脚本
- agent 可以读串口判断 boot 阶段
- 卡在某个 trap 时直接 `gdb_read_regs(group="csr")` 看 mcause/mepc

## 依赖

| 软件 | 用途 | 安装 |
|---|---|---|
| Python ≥ 3.11 | 跑 server | — |
| `uv` | 包管理 | `pip install uv` |
| `qemu-system-riscv64` | 跑内核 | Win: `scoop install qemu` / Linux: `apt install qemu-system-misc` / Mac: `brew install qemu` |
| `gdb-multiarch` 或 `riscv64-unknown-elf-gdb` | GDB 后端 | Linux: `apt install gdb-multiarch` / Mac: `brew install riscv64-elf-gdb` / Win: 用 [xpack riscv-none-elf-gcc](https://github.com/xpack-dev-tools/riscv-none-elf-gcc-xpack) 包里的 gdb |

可通过环境变量 `KKK_QEMU_MCP_GDB` 指定 gdb 二进制。

## 安装 / 运行

```bash
git clone <this repo> kkk-qemu-mcp
cd kkk-qemu-mcp
uv sync                          # 安装依赖
uv run kkk-qemu-mcp --help       # 验证 CLI 可用
```

默认 stdio：

```bash
uv run kkk-qemu-mcp
```

SSE 模式（监听 `127.0.0.1:8765`）：

```bash
uv run kkk-qemu-mcp --transport sse --host 127.0.0.1 --port 8765
```

## 接入 Claude Code

### 直接本机（macOS / Linux / Windows 原生 qemu）

写 `~/.claude.json`（或项目级 `.mcp.json`），加入：

```json
{
  "mcpServers": {
    "kkk-qemu-mcp": {
      "command": "uv",
      "args": ["run", "--directory", "F:/code/self/kkk-qemu-mcp", "kkk-qemu-mcp"]
    }
  }
}
```

### Windows + WSL（推荐：qemu/gdb 装在 WSL 里，server 也在 WSL 里跑）

WSL 里装好 qemu/gdb：

```bash
sudo apt install qemu-system-misc gdb-multiarch
```

Windows 侧 `~/.claude.json` 用 `wsl` 起 server，stdio 自动透传：

```json
{
  "mcpServers": {
    "kkk-qemu-mcp": {
      "command": "wsl",
      "args": [
        "-e", "bash", "-lc",
        "cd /mnt/f/code/self/kkk-qemu-mcp && uv run kkk-qemu-mcp"
      ]
    }
  }
}
```

> ⚠️ 项目目录如果 Windows 和 WSL 都要 `uv sync`，会互相覆盖 `.venv/`（一个是 Win 版含 pywin32 + `Scripts/`，一个是 Linux 版含 `bin/`）。建议**只在使用方一侧** sync。本项目代码本身在两侧都能跑，问题只在 venv。一个干净的做法：在 WSL 里改用独立 venv 路径 `UV_PROJECT_ENVIRONMENT=$HOME/.venvs/kkk-qemu-mcp uv sync`。

重启 Claude Code，`/mcp` 可看到上线，列出 20 个工具。

## 快速试跑

```bash
cd examples/hello_uart
make                  # 产出 hello.elf
```

然后在 Claude Code 里：

```
qemu_launch(kernel="<abs path>/hello.elf", freeze=true)
gdb_attach(elf="<abs path>/hello.elf")
gdb_break("main")
gdb_continue()
gdb_read_regs(group="general")
gdb_read_regs(group="csr")
gdb_continue(timeout_s=2)
serial_read()           # → "Hello, RISC-V!"
qemu_stop()
```

详见 `examples/hello_uart/README.md`。

## 工具速查

| 工具 | 说明 |
|---|---|
| `qemu_launch` / `qemu_stop` / `qemu_status` | QEMU 生命周期 |
| `serial_read` / `serial_clear` | 串口（增量读） |
| `gdb_attach` / `gdb_detach` | GDB 生命周期 |
| `gdb_continue` / `gdb_interrupt` / `gdb_step` / `gdb_stepi` | 执行控制 |
| `gdb_break` / `gdb_break_clear` / `gdb_break_list` | 断点 |
| `gdb_read_regs` (`all`/`general`/`csr`) | 寄存器 |
| `gdb_read_mem` / `gdb_write_mem` | 内存 |
| `gdb_eval` / `gdb_backtrace` / `gdb_disasm` | 求值/栈/反汇编 |

参数 schema 由 FastMCP 从 docstring 自动生成。

## 架构 / 已知限制

- 架构详细设计：[docs/architecture.md](docs/architecture.md)
- 待办：[TODO.md](TODO.md)

## License

MIT
