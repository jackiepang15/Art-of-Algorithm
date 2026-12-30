# Model Server

## Qwen 4 — Seppia 模型服务启动经验

本目录用 `seppia_service.py` 启停 Seppia 的 `Qwen4-35B-A3B-UD-IQ4_XS` 服务，并**沿用 Strata 的端口、API Key 与模型名**，使 VS Code 等已有 OpenAI 兼容客户端无需改动即可从 Strata 切换到 Seppia。开机自启采用 **Windows 任务计划程序（At log on）**，不使用 VBS / 启动文件夹。

---

### 1. 目录文件

| 文件 | 作用 |
| --- | --- |
| `seppia_service.py` | **服务控制脚本**（纯标准库，英文注释）：`start`（默认）/ `stop` / `restart` / `status`；解析配置与 CLI 参数，拉起或关停 `seppia.exe serve` |
| `config.json` | 默认参数覆盖文件；`port` / `api_key` / `model_id` 为 `null` 表示运行时从 Strata 读取 |
| `logs/seppia_server.log` | **唯一固定日志文件**，每次启停追加、不截断；含会话分隔头、生效的 CLI 覆盖、Seppia 自身输出 |
| `logs/seppia_server.lock` | 记录当前启动器 PID，防止重复启动（`stop` 后自动清理） |

服务地址：`http://127.0.0.1:7831/v1`（`/v1/models`、`/v1/chat/completions`、`/metrics`、`/` 内置 Chat UI）。

---

### 2. 配置来源与优先级

**优先级（高 → 低）**：命令行参数 > `config.json` > 本机 Strata 配置 > 脚本内置默认值。

| 项 | Strata 来源 | 当前值 |
| --- | --- | --- |
| 端口 | `%LOCALAPPDATA%\Strata\shell-prefs.json` → `port` | `127.0.0.1:7831` |
| API Key | `~\.strata\data\state.json` → `serving.apiKey` | `sk-strata-…`（与 VS Code 配置一致） |
| 模型名 | `%LOCALAPPDATA%\Strata\install\strata-qwen4-35b-a3b-compact.json` → `model_name` | `qwen4-35b-a3b-compact` |

模型路径：`D:\Jackie\Models\Qwen4-35B-A3B-GGUF\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf`（另需同目录 `00002-of-00002.gguf` 与 `mmproj-F16.gguf`；三文件 SHA-256 与 ModelScope 官方一致）。Seppia 可执行文件：`D:\Portable\seppia\bin\seppia.exe`（v0.8.6，Windows `cu134` 包，bin 已加入用户 PATH）。

---

### 3. 脚本用法与 tok/s 关键参数

```powershell
$S = "D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\seppia_service.py"

# 启动（默认动作，读取 config.json + Strata 配置）
python $S
python $S start

# 关停 / 重启 / 查看状态（status 退出码 0=运行中，3=已停止）
python $S stop
python $S restart
python $S status
python $S --stop          # 等价的 flag 写法

# 显式指定吞吐参数启动
python $S start --draft-tokens 3 --vram-reserve off --lm-head-q6 --prefill-chunk 512 --ple-io mmap

# 只打印最终命令或关停目标，不实际执行
python $S start --dry-run
python $S stop --dry-run
python $S --help
```

**关停说明**：`stop` 只匹配本服务端口（`--port 7831`）或模型路径的 `seppia.exe`，以及本目录的 `seppia_service.py` 启动器进程；先尝试温和终止，6 秒内端口未释放再强制结束，并清理锁文件。它不会误杀其他 Seppia 实例。若要阻止下次登录自动拉起，另需在管理员终端执行 `Disable-ScheduledTask -TaskName "Seppia Model Server"`（或 `schtasks /Change /TN "Seppia Model Server" /DISABLE`）。

> **⚠️ 当前计划任务待改指（2026-12-30）**：`start_seppia.py` 兼容封装已删除，但既有任务 `\Seppia Model Server` 的 Action 因 UAC 限制（`Set-ScheduledTask` 返回 `Access is denied`）仍指向该已删除文件，**下次登录将无法自动启动**。请在**管理员终端**执行下面一行改指后再验证：
>
> ```powershell
> Set-ScheduledTask -TaskName "Seppia Model Server" -Action (New-ScheduledTaskAction -Execute 'D:\Portable\Python\Python310\pythonw.exe' -Argument '"D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\seppia_service.py"')
> (Get-ScheduledTask -TaskName 'Seppia Model Server').Actions | Select-Object Execute,Arguments
> ```

**吞吐/显存关键 args**（均由 18 轮实测收敛得出）：

| 参数 | 作用与推荐值 |
| --- | --- |
| `--draft-tokens 3` | MTP-3 投机解码，相对默认 MTP-2 **+9.8%** |
| `--vram-reserve off` | 去掉显存安全余量，常驻 MoE 层 10 → 13/40，累计约 **+16%** |
| `--lm-head-q6` / `--no-lm-head-q6` | Q6 量化 lm_head 回收显存到 14/40 层，长输出再提升；默认 on |
| `--prefill-chunk 512` | 缩减 prefill scratch 约 360 MiB → 15/40 层；默认 512 |
| `--quant kv=int8` | 1M 上下文档（与 Strata `--kv int8` 一致）；只有非 sealed KV 支持 `--kv-resident`。32K 上下文下 `kv=seal2` 更快 |
| `--kv-resident 65536` / `--kv-host-budget auto` | 主机内存流式稀疏 KV：1M 下实际 VRAM 窗口 `W=4096`，其余 KV 放 pinned host RAM，`kv_res=ON` 命中率约 98%，保留 MTP-3 与 12/40 常驻 MoE；1M 上下文保速的最优档 |
| `--ple-io {ram,mmap,direct}` | `mmap` 加载快 40%（123.6 → 73.0 s），推理仅 -1.9%；`ram` 推理最快但加载多 ~50 s |
| `--vram-budget 12gb` / `--ctx 1048576` / `--kv-disk off` | 12 GB 显存、**1M 上下文**（API `max_model_len=1048576`）、禁用 NVMe KV 落盘 |
| `--embed-host` / `--no-embed-host` | BF16 embedding 放 pinned host RAM；默认 on |

其他：`--host`、`--port`、`--api-key`、`--model-id`、`--model`、`--seppia-exe`、`--startup-delay`、`--log-level`、`--lang`、`--config PATH`、`--extra-arg FLAG`（可重复透传原始 flag）。日志会记录本次生效的 CLI 覆盖。

**已排除的负优化**（勿再尝试）：`--spill-mode hybrid`（关闭 `moe_mma` 快路径）、`--min-confidence 0 / 0.5`、`--quant dense=int8`、`--profile 3090`、`--max-batch 1`、`--draft-experts 8`、`--drafter=int8`、`--checkpoint-slots 0`、`--kv-resident off`（32K + seal2 下）、`--cuda-graphs off`。

**1M 上下文实测与 22 轮迭代（2026-12-30，`--ctx 1048576`，评分 = (256 tok 稳态 + 1024 tok 均值)/2）**：

先把原 `kv=seal2` 的 `--ctx` 直接改成 1048576：可启动（`max_model_len=1048336`），但 KV 预留把常驻 MoE 压到 **5/40**，256 tok 仅 **25.1 tok/s**；且 `--kv-resident` 与 sealed KV 互斥。改 `--quant kv=int8 --kv-resident 32768 --kv-host-budget auto`（`kv_res=ON(W=2048,hit=97.8%)`，12/40 常驻层，加载 22–24 s，`max_model_len=1048576`）作为 1M 基线后逐轮迭代：

| 轮次/变体 | 相对基线的改动 | 256 tok | 1024 tok | score | 相对当前最优 |
| --- | --- | --- | --- | --- | --- |
| 基线（2 次均值） | `kv=int8, kv-resident 32768, prefill 512` | 51.82 | 54.79 | 53.31 | — |
| **`kv-resident 65536`（2 次均值，最终）** | VRAM 窗口 W=2048 → **4096**，恢复 MTP-3 | **56.80** | **54.37** | **55.08** | **+3.3%** |
| `kv-resident 65536 + prefill 1024` | 更大 prefill chunk（两次 55.03 / 51.50） | — | — | 53.27 | -3.3% |
| `prefill 256` | 更小 prefill chunk | 53.14 | 54.46 | 53.80 | +0.9% |
| `kv-resident 49152` | 中间窗口 | 52.19 | 54.57 | 53.38 | +0.1% |
| `kv-resident 81920` | 更大窗口 | 50.84 | 55.19 | 53.02 | -3.7% |
| `kv-resident 98304` | 过大窗口（加载 56 s） | 50.59 | 50.10 | 50.34 | -8.6% |
| `draft-tokens 4` | 增加投机草稿 | 51.87 | 53.84 | 52.86 | -4.0% |
| `kv-disk auto` | NVMe KV 落盘 | 48.83 | 56.01 | 52.42 | -4.8% |
| `prefill 2048` | 大 prefill | 50.91 | 52.65 | 51.78 | -6.0% |
| `kv=seal4, kv-resident off` | 4-bit sealed KV（草稿接受率 56.6%） | 49.93 | 52.93 | 51.43 | -6.6% |
| `kv=fp8` | FP8 KV | 49.71 | 52.92 | 51.31 | -6.8% |
| `draft-tokens 2` | MTP-2 | 49.90 | 52.49 | 51.20 | -7.0% |
| `kv-resident 16384` / `auto` | 窗口 W=1024，关闭投机、退回 hybrid spill | 42.16 | 44.61 | 43.39 | -21% |
| `kv-host-budget 16gb` | 固定主机 KV 预算 | 34.88 | 38.33 | 36.61 | -34% |
| `--moe-host-budget 14gb` | 压缩 MoE pinned host | 35.51 | 35.69 | 35.60 | -35% |
| `--min-confidence 0.5` / `--vram-reserve 128m` | 阈值/显存余量 | — | — | 47.57 / 49.58 | -14% / -10% |
| `--ple-io ram` / `kv=k8v4` | 不可行（VRAM/host 不足、格式不支持） | — | — | fail | — |

**收敛判定**：相对基线最高稳定收益为 `+3.3%`（`--kv-resident 65536`），所有其他变体 ≤ +1%，迭代增益已不足 5%；重复采样显示本机单轮波动约 ±3–5 tok/s。最终 1M 配置：`--quant kv=int8 --ctx 1048576 --kv-resident 65536 --kv-host-budget auto --kv-disk off --draft-tokens 3 --vram-reserve off --lm-head-q6 on --prefill-chunk 512 --ple-io mmap --embed-host`。逐轮原始结果留存于 `D:\tmp\seppia_1m_iter.log`，驱动脚本 `D:\tmp\seppia_sweep_1m.py`。

此前 32K 档最终实测（RTX 3060 Laptop 12 GB，`D:\Jackie\Models\...`，同题配对）：
- 256 tok 稳态约 **63–70 tok/s**，1024 tok 约 **67–76 tok/s**；对比 Strata Compact（256 稳态 55.2 / 1024 51.4 wall）快约 17–38%
- `--ple-io mmap` 下加载 `ready_s` 31.6–73 s（系统缓存冷热有别），`--ple-io ram` 下 123.6 s

---

### 4. 开机自启：任务计划程序（推荐）

用 **At log on / ONLOGON**，而不是 At startup / ONSTART：ONSTART 在系统启动阶段、用户登录前以 SYSTEM 运行，拿不到当前用户的桌面/GPU 会话；ONLOGON 在登录后以当前用户启动，CUDA 上下文正常。脚本本身带 `--startup-delay 5`（可在 `config.json` 调整）等待桌面与 GPU 就绪。

**方案 A — CMD 一行创建（推荐）**

```cmd
schtasks /Create /TN "Seppia Model Server" /TR "\"D:\Portable\Python\Python310\pythonw.exe\" \"D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\seppia_service.py\"" /SC ONLOGON /RL LIMITED /F
```

`pythonw.exe` 无控制台窗口；`/F` 表示同名任务已存在则覆盖。

**方案 B — PowerShell（参数更清晰，可设无限运行时长）**

```powershell
$action = New-ScheduledTaskAction -Execute 'D:\Portable\Python\Python310\pythonw.exe' -Argument '"D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\seppia_service.py"'
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'Seppia Model Server' -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force
```

> `-ExecutionTimeLimit (New-TimeSpan -Seconds 0)` 表示**不限制运行时长**（默认 3 天，会把常驻服务强行停掉）；图形界面对应「任务属性 → 设置 → 取消勾选『如果任务运行时间超过以下时间，则停止任务』」。

**方案 C — 图形界面**

`Win+R` → `taskschd.msc` → 右侧「创建任务」：
- 常规：名称 `Seppia Model Server`，勾选「只在用户登录时运行」，不勾「以最高权限运行」
- 触发器 → 新建 → 开始任务：`登录时`
- 操作 → 新建 → 程序：`D:\Portable\Python\Python310\pythonw.exe`；参数：`"D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\seppia_service.py"`
- 设置：取消勾选「如果任务运行时间超过以下时间，则停止任务」；「如果任务已经在运行」选「不启动新实例」

**任务运维命令**（在普通 CMD/PowerShell 中执行）：

```cmd
schtasks /Query /TN "Seppia Model Server" /V /FO LIST
schtasks /Run    /TN "Seppia Model Server"
schtasks /End    /TN "Seppia Model Server"
schtasks /Delete /TN "Seppia Model Server" /F
```

---

### 5. 为什么代理执行被拦截，以及怎么解除

执行 `schtasks.exe` 时 WorkBuddy 返回：

```text
PROGRAM BLOCKED BY SECURITY POLICY - The sandbox prevented a program on the
configured Program Blacklist from starting:
  - schtasks.exe (C:\WINDOWS\system32\schtasks.exe)
This block cannot be approved or bypassed from the current command.
If the user wants to allow this program, they must remove it from
Security Center -> Command Security -> Program Blacklist.
```

- **原因**：这是 WorkBuddy 客户端的**本地命令安全策略**，`C:\WINDOWS\system32\schtasks.exe` 被列在「程序黑名单」中（同类还包括 `wscript.exe` 等可被用来执行任意代码的 LOLBin）。与 Windows 权限、任务计划程序本身无关，因此代理侧无法自行审批或绕过，我也不会用等价方式绕过这条策略。
- **解除方法（任选其一）**：
  1. 在 WorkBuddy 打开 **安全中心（Security Center）→ 命令安全（Command Security）→ 程序黑名单（Program Blacklist）**，删除 / 允许 `C:\WINDOWS\system32\schtasks.exe`，然后告诉我重试，我即可直接帮你创建并验证任务。
  2. 在 WorkBuddy 之外的普通 **CMD / PowerShell** 窗口手动执行第 4 节的命令，不受该黑名单限制（推荐先跑方案 A 一行命令，再重启验证）。

**2026-12-30 实测进展**：移除 `schtasks.exe` 黑名单并关闭沙箱后，`schtasks.exe` 能正常启动，但创建任务仍报 `ERROR: Access is denied`；`Register-ScheduledTask`（含显式解除沙箱）也报 `HRESULT 0x80070005`。此时已排除 WorkBuddy 拦截，根因是 **Windows UAC 提权要求**：当前账号属于 `BUILTIN\Administrators`，但代理进程运行在过滤后的标准令牌（`Group used for deny only` / Medium Mandatory Level），Task Scheduler 对管理员组成员的未提权令牌拒绝在根任务目录创建任务。

**最终结果（已生效）**：用户在 WorkBuddy 之外的管理员终端创建了任务 `\Seppia Model Server`，`Get-ScheduledTask` 验证为 `State=Ready`、`MSFT_TaskLogonTrigger`（AtLogOn）、`Execute=D:\Portable\Python\Python310\pythonw.exe`、`ExecutionTimeLimit=PT0S`（不限时长）、`MultipleInstances=IgnoreNew`。执行 `schtasks /Run /TN "Seppia Model Server"` 返回 `SUCCESS`，启动器日志显示 `Another launcher is already running ... exiting`，证明单实例锁生效且不干扰已运行的 7831 服务。**注意**：兼容封装 `start_seppia.py` 删除后，旧任务的 Arguments 仍指向该已删除文件，需按第 3 节的提示在管理员终端改指 `seppia_service.py` 才能恢复登录自启；当前服务本身读取 `config.json`（1M 上下文），运行正常。

---

### 6. 日志与常见排查

- 所有启动器消息与 Seppia 输出都**追加**到 `logs/seppia_server.log`，每次启动有 `[launcher] Session started (PID ...)` 分隔，API Key 在命令行日志中显示为 `<redacted>`。
- 不带 API Key 请求 `/v1/models` 返回 `401`，带 Strata Key 返回 `200` 且 `id=qwen4-35b-a3b-compact`，属预期。
- 端口被 Strata 或其他服务占用时脚本直接跳过并写日志（不会抢端口）；需要共存时给其中一个传 `--port 8003`。
- 停止服务：`taskkill /F /IM seppia.exe`，启动器检测到子进程退出后自动清理锁文件并结束；或用 `schtasks /End /TN "Seppia Model Server"`。
- 若日志出现 `Seppia exited with code 3221225786`（`0xC000013A`，STATUS_CONTROL_C_EXIT）或启动器所在后台任务报 `exit code 127`，说明启动它的临时控制台/终端会话被关闭并向进程组发了 Ctrl+C，不是模型或配置故障；任务计划程序以无控制台的 `pythonw.exe` 启动可避免这种情况（此时锁文件会自动清理，`schtasks /Run` 或下次登录可重新拉起）。
- 冷启动（重启电脑后首次）若用 `--ple-io mmap`，11.5 GB PLE 表会通过 page fault 推迟到首次推理，首请求 TTFT 可能变长；追求首请求稳定可改用 `--ple-io ram`（加载多约 50 s）。
- 加载慢的历史原因：模型此前放在 E 盘 USB 外置 SSD，但链路实际只跑 ~37–42 MB/s（USB 2.0 速率），32 GB 读取耗时 1047 s；移至内置 SSD `D:\Jackie\Models\...` 后降到 31–140 s。--ple-io mmap 再省约 50 s。
- **`context_length_exceeded` / 客户端 502 报错**：`/v1/models` 的 `max_model_len = ctx - 240`。旧默认 `--ctx 8192` 只给 7952 token，客户端一次发送 18943 token 时返回 `400 prompt has 18943 tokens, which exceeds the model's maximum context length of 7952 tokens`，客户端重试 5 次后包装成 502。当时已把默认上下文提到 `--ctx 32768`（`max_model_len=32528`）；实测 `--ctx 16384 / 24576 / 32768` 均能在 12 GB 卡上启动，常驻层 13–14/40（8192 时为 14/40，32768 下启动器实测 13/40；KV 通过 CUDA VMM 按需增长，初始 512/2048 pages），18,333 prompt token 的请求在 32768 下返回 HTTP 200、无 OOM（但长 prompt 预填充会明显变慢，且 `--kv-resident` 不能与 `seal2` 组合）。若客户端仍报超限，检查是否连着旧的 8192 实例，或调小客户端上下文/开启新会话。

---

### 7. 关联文档

- Seppia 安装、SHA-256、18 轮调优逐轮数据与加载优化实测：`..\..\Seppia.md`
- Strata 端口与 API Key 机制：`..\..\Strala.md`
