# Architecture

## 设计目标

- **agent 友好**：每个 GDB/QEMU 操作都是一个独立、幂等（或显式有副作用）的 MCP tool，docstring 即文档
- **零环境侵入**：不强制安装内核源码、不建子模块；只要本机有 qemu + gdb 就能跑
- **跨平台**：Windows / Linux / macOS 一份代码
- **简单胜过完备**：MVP 只做单 session、固定 riscv64 默认，多目标多会话留给后续

## 非目标

- 不做后台流式串口推送（FastMCP 1.x 资源订阅尚不稳定）
- 不做 watchdog 自动重启
- 不绑定具体 RISC-V OS（rCore / xv6-riscv 由用户配置）
- 不集成构建系统（用户自己 make）

## 进程拓扑

```
+-----------------+      stdio/SSE      +------------------+
|  Claude Code    |  <--------------->  |  kkk-qemu-mcp    |
|  (agent)        |    MCP JSON-RPC     |  (FastMCP)       |
+-----------------+                     +--------+---------+
                                                 |
                              +------------------+------------------+
                              |                                     |
                       +------v-------+                     +-------v------+
                       | qemu-system- |  <-- TCP :1234 -->  | gdb-multiarch|
                       | riscv64      |    GDB RSP          | (MI3, child) |
                       |              |                     |              |
                       |  -nographic  |                     | pygdbmi      |
                       |  -serial     |                     +-------+------+
                       |   file:...   |                             |
                       +------+-------+                             |
                              |                                     |
                              v                                     |
                    .qemu-mcp/session/serial.log <----- read by ----+
                                              SerialReader (file offset)
```

`kkk-qemu-mcp` 同时只持有一个 QEMU 子进程和一个 GDB 子进程；并发 MCP 调用通过 `Session.lock` (`threading.RLock`) 串行化。

## 模块

| 文件 | 职责 |
|---|---|
| `qemu.py` | `QemuProcess`：`subprocess.Popen` 包装 qemu-system-riscv64，跨平台进程管理 |
| `gdb.py` | `GdbDriver`：包 `pygdbmi.GdbController`，提供 attach/exec/break/regs/mem 等 |
| `serial.py` | `SerialReader`：基于文件偏移的增量读取 |
| `session.py` | 进程级单例 Session，组合上面三个组件 + 一把 RLock |
| `server.py` | FastMCP 实例 + 19 个 `@mcp.tool` 定义 |
| `__main__.py` | argparse → `mcp.run(transport=...)` |
| `errors.py` | 统一 `KkkMcpError(code, msg)` |

## 状态机

### QEMU
```
       launch()                stop() / process exit
idle  --------->  running  ----------------->  dead
                    ^                            |
                    |   qemu_launch (新一轮)     |
                    +----------------------------+
```

`qemu_launch` 在 `running` 时拒绝（避免抢端口），需先 `qemu_stop`。

### GDB
```
                attach()             continue() / step()
detached  ---------------->  stopped  ------------------>  running
   ^                          ^                              |
   |                          |   *stopped 通知              |
   |   detach()               +------------------------------+
   +-------------------------+
```

`gdb_continue` 同步等到 `*stopped` 或超时；超时直接返回 `running=true`，agent 应自己决定是否调 `gdb_interrupt`。

## 协议层

```
agent call  ── @mcp.tool ──>  with session.lock:
                                  delegate to QemuProcess / GdbDriver / SerialReader
                                  return dict
```

- 工具实现里所有失败抛 `KkkMcpError(code, msg)`，FastMCP 转 isError
- 二进制串口数据返回时同时给 `text` (utf-8 lossy) + `raw_hex` + `len`，不丢数据

## 关键设计取舍

### 为什么用 GDB/MI 而不是裸 RSP

写 RSP 解析+DWARF 加载至少 2000+ 行 C/Rust 代码，且 `info reg`、`backtrace`、表达式求值都得自己实现。GDB 已经把这些做完，还稳。代价：多一个 gdb 子进程（约 50MB RSS）。

### 为什么串口走文件而不是 socket

- Windows 没有 AF_UNIX socket 兼容（QEMU 在 Win 上 `-serial unix:` 不支持，得走 named pipe，复杂）
- 文件方案：QEMU 写 + 我们读，offset 自然增长，agent 拿 `next_offset` 增量轮询
- 缺点：不能区分实时/历史，但对 OS 调试场景（"我刚才那一段输出是什么"）反而更好

### 为什么 MVP 单 session

支持多 session 需要：端口池、workdir 命名、session_id 路由、并发控制。YAGNI：先验证主路径能跑通，多 session 的需求出现再加。

### 为什么默认 freeze (`-S`)

OS 内核开发的 99% 场景：上电就要打断点。改 `freeze=False` 让 qemu 直接跑也支持，但默认值符合最常见用法。

### 为什么不做后台串口推送

FastMCP 1.x 的 resources 订阅 API 还在演进，且 Claude Code 客户端的 resource 渲染体验一般。串口走 pull (`serial_read(offset=N)`) 简单可靠，agent 想"看到 Hello 才往下走"也能写循环。

## 错误约定

`KkkMcpError(code, message)`：

| code | 触发 |
|---|---|
| `qemu_not_found` / `gdb_not_found` | 工具链缺失 |
| `qemu_already_running` / `gdb_already_attached` | 状态冲突 |
| `kernel_not_found` / `elf_not_found` | 路径错 |
| `qemu_spawn_failed` / `qemu_exited_early` | 启动失败 |
| `gdb_error` | gdb 返回 ^error |
| `gdb_no_result` / `gdb_step_no_stop` | MI 协议异常 |
| `bad_offset` / `bad_max_bytes` / `bad_size` / `bad_hex` / `bad_addr` / `bad_group` | 参数校验 |

agent 拿到 isError 后能按 code 决定下一步（重试 / 切换工具 / 提示用户安装）。

## 跨平台注意

| 项 | Windows | Linux / macOS |
|---|---|---|
| 进程组 | `CREATE_NEW_PROCESS_GROUP` | 默认 |
| 强杀 | `terminate()` → `kill()` | 同 |
| GDB 二进制 | `gdb-multiarch` 通常没有，用 xpack 或 msys2 装 | apt/brew 直装 |
| 路径 | `Path.resolve()` 处理 `\` 与 `/` 混用 | 同 |

## 性能考虑

- 单步：每次 `gdb_step` 一次往返 ≈ 几十 ms（pygdbmi 解析 + IPC）
- 大量单步循环建议用 `gdb_continue` + 临时断点
- `gdb_read_regs(group="all")`：一次 MI 调用拿全部，不要 31 次 `gdb_eval $x1`

## 可观测

MVP 不开 raw MI 日志（避免 stdio 透明传输问题）。后续 TODO：MI 协议日志落 `.qemu-mcp/session/gdb-mi.log`。
