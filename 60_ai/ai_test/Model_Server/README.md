# Model Server

## 模型服务启动经验 - Qwen 4

本目录用 `model_service.py` 启停 `Qwen4-35B-A3B` 服务，支持两种推理引擎：

- `--engine seppia`：直接 `seppia.exe serve`，吞吐参数由本目录 `config.json` 与 CLI 控制（默认引擎，1M 上下文保 vision 最优档）。
- `--engine strata`：启动 Strata 自己的 `serve/server.py --engine strata`，**模型参数直接取 Strata UI 写入的 `C:\Users\Jackie-Desktop\AppData\Local\Strata\install\strata-qwen4-35b-a3b-ud-iq4_xs.json`**（`args` / `user_args` / `env` / `model_name`）。

两种引擎**沿用同一套 Strata 端口、API Key 与模型名别名**，使 VS Code 等已有 OpenAI 兼容客户端无需改动即可在 Seppia 与 Strata 之间切换。开机自启采用 **Windows 任务计划程序（At log on）**。

---

### 1. 目录文件

| 文件 | 作用 |
| --- | --- |
| `model_service.py` | **统一服务控制脚本**（纯标准库）：`start`（默认）/ `stop` / `restart` / `status` / `sync`；`--engine seppia\|strata` 选择引擎；解析配置与 CLI 参数，拉起或关停对应引擎及其子进程，并按需派生/清理 Strata 的 `trunk40` 视图 |
| `config.json` | 默认参数覆盖文件，含 `"engine"`、`"single_copy": false` 与 `"strata"` 段；`port` / `api_key` 为 `null` 表示运行时从 Strata 读取，`model_id` 固定为 `qwen4-35b-a3b-ud-iq4_xs` |
| `logs/model_server.log` | **唯一固定日志文件**（旧的 `seppia_server.log` 首次运行自动迁移），每次启停追加、不截断；含会话分隔头、生效的 CLI 覆盖、引擎自身输出 |
| `logs/model_server.lock` | 记录当前引擎 PID（分离模式）或监督启动器 PID（`--supervise`），防止重复启动（`stop` 后自动清理；兼容旧 `seppia_server.lock`） |

服务地址：`http://127.0.0.1:7831/v1`（`/v1/models`、`/v1/chat/completions`、`/metrics`、`/` 内置 Chat UI）。

---

### 2. 配置来源与优先级

**优先级（高 → 低）**：命令行参数 > `config.json` > 本机 Strata 配置 > 脚本内置默认值。

| 项 | Strata 来源 | 当前值 |
| --- | --- | --- |
| 端口 | `%LOCALAPPDATA%\Strata\shell-prefs.json` → `port` | `127.0.0.1:7831` |
| API Key | `~\.strata\data\state.json` → `serving.apiKey` | `sk-strata-…`（与 VS Code 配置一致） |
| 模型名（Seppia） | `config.json` → `model_id`（未设置时用脚本内置 `DEFAULT_MODEL_ID`） | `qwen4-35b-a3b-ud-iq4_xs` |
| Strata UI 运行配置 | `%LOCALAPPDATA%\Strata\install\strata-qwen4-35b-a3b-ud-iq4_xs.json` | `model_name=qwen4-35b-a3b-ud-iq4_xs` |

VS Code 的 `%APPDATA%\Code\User\chatLanguageModels.json` 中自定义端点模型 `id` 已同步为 `qwen4-35b-a3b-ud-iq4_xs`，两引擎与 VS Code 统一使用同一名称。

Strata 引擎的 `args` 由 UI 维护：`--pack ...\qwen4-35b-a3b-ud-iq4_xs --native ...\trunk40-UD-IQ4_XS.gguf --ple-gguf ...-00002-of-00002.gguf --kv int8 --vision --spec 2 --max-context 1048576 --kv-resident 16384 --vram-reserve-mib 128`；`user_args`（`--vram-reserve-mib 128`）在每次启动时覆盖生成的 `args`，`env` 含 `STRATA_ADAPT_LAG=0`、`STRATA_ADAPT_FETCH=0`。本脚本只追加 `--host`、`--port`、`--api-key`，不会改写 UI 配置文件。注意 UI JSON 里 `"port": 8080` 会被本脚本的 `--port`（默认 7831）覆盖，所以两引擎与 VS Code 共用 7831。

模型路径：`D:\Jackie\Models\Qwen4-35B-A3B-GGUF\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf`（另需同目录 `00002-of-00002.gguf` 与 `mmproj-F16.gguf`；三文件 SHA-256 与 ModelScope 官方一致）。Seppia 可执行文件：`D:\Portable\seppia\bin\seppia.exe`（v0.8.6，Windows `cu134` 包，bin 已加入用户 PATH）。

---

### 3. 脚本用法与双引擎对比

#### 3.1 脚本用法

```powershell
$S = "D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\model_service.py"

# 启动（默认动作，读取 config.json + Strata 配置；默认 engine=seppia）
python $S
python $S start

# 用 Strata 引擎启动（直接读取 UI 配置文件，不改 UI 配置）
python $S start --engine strata
python $S start --engine strata --strata-config "C:\Users\Jackie-Desktop\AppData\Local\Strata\install\strata-qwen4-35b-a3b-ud-iq4_xs.json"

# 关停 / 重启 / 查看状态（status 退出码 0=运行中，3=已停止；stop 两种引擎都适用）
python $S stop
python $S restart --engine strata
python $S status
python $S --stop          # 等价的 flag 写法

# Strata 透传 server.py 原始 flag / 环境变量
python $S start --engine strata --strata-arg --any-model --strata-env STRATA_RAM_KEEP_GIB=0

# 只打印最终命令或关停目标，不实际执行
python $S start --dry-run
python $S start --engine strata --dry-run
python $S stop --dry-run
python $S --help
```

**后台静默启动（无控制台窗口，关掉终端不停止）**：`model_service.py` 是前台常驻启动器，直接用 `python.exe` 跑会占用当前终端；后台运行请用 `pythonw.exe` + `Start-Process`：

```powershell
Start-Process -FilePath 'D:\Portable\Python\Python310\pythonw.exe' -ArgumentList '"D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\model_service.py"'
# 指定 Strata 引擎：在 ArgumentList 后追加 'start --engine strata'
# 查看状态 / 关停仍用 python model_service.py status / stop
```

`pythonw.exe` 无控制台，但 `seppia.exe` / `strata.exe` 属于 Windows 控制台子系统程序，若不加 `CREATE_NO_WINDOW`，系统会在子进程启动时另开一个 `conhost.exe` 黑色命令行窗口。脚本已对所有子进程统一传入 `creationflags=CREATE_NO_WINDOW`（`NO_WINDOW_FLAGS`），stdout/stderr 仍追加到 `logs/model_server.log`，并已对 `pythonw` 做异常兜底；实测后台启动后 `seppia.exe` 下无 `conhost.exe` 子进程，全程静默。不要用 PowerShell `Start-Job`（会随当前会话退出）。

**Strata 引擎专属项**：`--strata-config PATH`（默认 UI 的 `strata-qwen4-35b-a3b-ud-iq4_xs.json`，支持 `old-models/` 归档回退）、`--strata-python PATH`、`--strata-server PATH`、`--strata-arg FLAG`（可重复，追加给 `serve/server.py`）、`--strata-env KEY=VALUE`（可重复，注入子进程环境变量）。`config.json` 中也可写 `"strata": {"config": ..., "env": {...}}` 等价于 `strata_*` 平铺键。启动 Strata 时工作目录自动设为 `D:\Portable\Strata\control`，Seppia 专属调优参数会被忽略。

**关停说明**：`stop` 同时识别两种引擎——匹配本服务端口（`--port 7831`）或模型路径的 `seppia.exe`，匹配 `--config <strata 配置>` / `--port` 的 Strata `serve/server.py` 及其子进程 `strata.exe` / `strata-vision.exe`，以及本目录的 `model_service.py` 启动器进程；先尝试温和终止，6 秒内端口未释放再强制结束（Strata 用 `taskkill /T` 结束整棵进程树），并清理锁文件。它不会误杀其他实例；若端口被 Strata 桌面版等外部进程占用，`stop` 会打印占用者的 PID / 进程名并拒绝终止。其他通用参数：`--host`、`--port`、`--api-key`、`--model-id`、`--model`、`--seppia-exe`、`--startup-delay`、`--log-level`、`--lang`、`--config PATH`、`--extra-arg FLAG`（可重复透传原始 flag）。

**启动模式（默认分离）**：`start` / `restart` 以 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` 拉起引擎，等待 `/v1/models` 变为 `ready`（默认最多 180 s，可由 `--wait-ready-sec` / `--no-wait-ready` 调整）后**自动结束命令**，引擎独立存活、锁文件记录引擎 PID，`status` / `stop` 照常工作；这样后台任务、脚本与计划任务不会因常驻监督进程而挂起。如需旧版「启动器常驻并监督子进程直到退出」模式，加 `--supervise`。

#### 3.2 统一测速口径（1M 上下文，保留 vision）

8003 端口、同一组 6 条中英混合长文本提示 × 2 轮 = 12 个样本、`temperature=0`、`enable_thinking=false`、`max_tokens=256`，取引擎日志里的纯 decode 吞吐（`strata serve: ... generated in ... ms (... tok/s)` 与 `[seppia:perf] generated/decode_s`）。全程 1M 上下文（两引擎 `/v1/models` 均 `max_model_len=1048576`）、保留 vision（Strata `input_modalities=["text","image"]`，Seppia `--vision dynamic`），以 ABBA 配对抵消时间漂移。脚本：`D:\tmp\engine_bench.py`、`D:\tmp\run_batch.py`、`D:\tmp\make_strata_variants.py`，逐轮结果 `D:\tmp\strata_bench\results.json`。

#### 3.3 Seppia 内部优化（1M + vision）

先把原 `kv=seal2` 的 `--ctx` 直接改成 1048576：可启动，但 KV 预留把常驻 MoE 压到 5/40，256 tok 仅 25.1 tok/s，且 `--kv-resident` 与 sealed KV 互斥。改 `--quant kv=int8 --kv-resident 32768 --kv-host-budget auto` 后以确定性 greedy + ABBA 配对逐轮寻优：

| 阶段（相对前一步） | 变化与机制 | 确定性 decode tok/s |
| --- | --- | --- |
| 1M 基线：`kv=int8, kv-resident 32768, prefill 512` | `kv_res=ON(W=2048, hit≈97.8%)`，12/40 常驻 MoE，加载 22–24 s | 53.31（score） |
| **`--kv-resident 65536`** | VRAM 窗口 W=2048 → **4096**，保持 MTP-3 与 12/40 常驻 MoE，主机内存流式稀疏 KV 命中率 ≈98% | 56.80 / 54.37（score 55.08，+3.3%） |
| **`--vision dynamic`** | 视觉塔按需加载而非常驻，省 ~0.44 GiB 显存、MoE 专家槽 3009 → 3280，加载 24–28 s；识图请求 HTTP 200 返回正确颜色（`--vision off` 虽快 ~2–3% 但失去识图，按约束排除） | 63.05 → 64.36（+1.4%~+3%） |
| **`--moe-host-budget 16gb`** | pinned host MoE 预算略低于 auto 的 16.70 GiB：前 4 层获 256/256 全量 GPU 专家槽，其余 36 层 65–66 槽，总常驻容量 3418 vs 3100（+10%），保留 `moe_mma` 与 `spill_mode=gpu` | **67.34**（vs 同基线 65.25，再 +3.2%，累计 +6.8%） |
| `--moe-host-budget 15gb` | 与 16gb 差 0.17% <1%，判定收敛 | 65.21 vs 65.10 |

其他 1M + vision 约束下的负收益项：`--quant vision=nvfp4/int8`（降视觉精度或组合无收益）、`kv-resident 49152 / 32768 / 81920 / 98304`、`draft-tokens 4 / 5`、`prefill 1024 / 2048`、`kv-disk auto`、`min-confidence 0`、`itl-target-ms 0`、`max-batch 1`、`checkpoint-slots 2`、`qcache off`、`cache-isolation off`。

**最终 1M 配置（已写入 `config.json`）**：`--vram-budget 12gb --quant kv=int8 --ctx 1048576 --kv-resident 65536 --kv-host-budget auto --moe-host-budget 16gb --kv-disk off --draft-tokens 3 --vram-reserve off --lm-head-q6 on --prefill-chunk 512 --ple-io mmap --embed-host --vision dynamic`。`model_service.py` 新增 `--vision` 与 `--moe-host-budget` 参数及对应 config.json 字段（含 `old-models/` 配置归档回退）。8003 端口端到端实测：`/v1/models` 为 `max_model_len=1048576`、`input_modalities=["text", "image"]`，模型名 `qwen4-35b-a3b-ud-iq4_xs` 文本请求与 1×1 红色 PNG 识图请求均 HTTP 200（回答「红色」），加载 22.5 s。逐轮数据：`D:\tmp\seppia_1m_iter_v2.log`、`D:\tmp\seppia_ab_1m.log`；脚本：`D:\tmp\seppia_sweep_1m_v2.py`、`D:\tmp\seppia_ab_1m.py`。

#### 3.4 Strata 内部优化（1M + vision）

UI 基线为 `--max-context 1048576 --kv int8 --vision --spec 2 --kv-resident 16384 --vram-reserve-mib 512`，30+ 候选最后以 ABBA 配对确认：

| 配置（相对 UI 基线） | 吞吐 tok/s | 判定 |
| --- | --- | --- |
| UI 基线（`--vram-reserve-mib 512`、无 adapt env） | 55.32（早期）/ 64.05–65.04（ABBA 同期） | 基线 |
| **`--vram-reserve-mib 128` + `env.STRATA_ADAPT_LAG=0` + `STRATA_ADAPT_FETCH=0`（最终采纳）** | **65.94 / 66.79 / 67.14**（ABBA 均值 66.62，同期基线均值 64.55） | **+3.2%，稳定 >1%，已写入 UI JSON** |
| 同上但 `--vram-reserve-mib 0 / 256` | 66.61 / 67.56 | 与 128 差 <1.5%，收敛 |
| 仅 `STRATA_ADAPT_LAG=0` + `STRATA_ADAPT_FETCH=0` | 66.85（快档）/ 55.39（慢档） | 主要提速项，但 512 reserve 易受 WDDM 分页影响 |
| 仅 `--vram-reserve-mib 128` / `--expert-cache off` / `STRATA_KVA=1` | 60.50 / 58.05 / 56.52 | +1%~+9% 但未配对，弱于组合 |
| `--spec 3` / `--spec 4` / `--lookup-max-t 0` / `--prefill 2048` / `STRATA_KQP_PARALLEL=0` | 52.06 / — / 53.51 / 53.26 / 52.11 | 负收益 |
| `STRATA_ROUTE_PRIOR=1.5` / `STRATA_ROUTE_TAIL_SKIP=7` / 两者 | 52.47 / 53.82 / 53.81 | 旧版路由提速开关在 0.1.97 GGUF 引擎上负收益 |
| `STRATA_RAM_KEEP_GIB=0` / `--kv-resident 32768/8192/4096` / `--expert-cache off + 128` | 55.13 / 54.41 / 55.89 / 55.31 / 62.54 | 无稳定增益或弱于最终组合 |

提速机制：`--vram-reserve-mib 128` 让引擎运行时保有 ~876–933 MiB 空闲显存（512 档仅 ~636–663 MiB，低于 WDDM 960 MiB 安全线会触发分页，`link_gbps` 从 12.2 掉到 11.6、PCIe 专家读取比例 0.5%→1.8%）；关闭 `ADAPT_LAG/ADAPT_FETCH` 减少自适应专家预取开销（`STRATA_ADAPT_FETCH=0` 与逐 bit 一致的文本略有差异）。最终 UI 配置备份：`strata-qwen4-35b-a3b-ud-iq4_xs.json.opt-backup-20261230-ud`。

#### 3.5 同数据双引擎对比与结论

同一系统状态下交替运行、各 3 次 × 12 样本：

| 引擎 | tok/s（3 次） | 均值 | 加载时间 | 结论 |
| --- | --- | --- | --- | --- |
| **Seppia**（`config.json` 1M + vision dynamic + moe-host 16gb） | 63.80 / 65.20 / 63.92 | **64.31** | 28–101 s | **更快 +16.5%，启动快 3–6×，登录自启选它** |
| Strata（优化后 UI JSON） | 54.66 / 56.27 / 54.74 | 55.22 | 142–174 s | 相同数据下较慢且对 PCIe/WDDM 状态更敏感 |

在 Strata 的“快档”（PCIe 12.2 GB/s、空闲显存 ≥876 MiB）里它可到 66–67 tok/s，与 Seppia 接近，但本机状态会偶发切换到“慢档”（54–56 tok/s），而 Seppia 三次均在 63.8–65.2，稳定性也更好。故 `config.json` 保持 `"engine": "seppia"`，登录任务运行 `model_service.py`（默认 Seppia）。

#### 3.6 单份数据零转换统一（当前方案）

**结论：两引擎现在直接读同一份物理 GGUF，切引擎的文件转换耗时 3 min → 0 s**（切换只剩引擎停机/启动本身）。

关键发现（2026-12-31）：Seppia 既能读合并张量，也能读 Strata 的拆分张量；Strata 的 GGUF 读取器也支持「带 in-file MTP 尾部的 41 层几何」（`attention.compress_ratios` 按 trunk 40 层校验）。于是把 `trunk40` 的 40 层拆分张量 + 原分片 1 的 `blk.40.*`（30 个张量、566 MiB）合成 **41 层拆分布局**，原地写回 `Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf`（20,516,290,624 B，1051 张量），并保持头部字节长度不变、仅原地补齐 `split.count=2 / split.no=0 / split.tensors.count=1052`（分片 2 同步改为 1052）：

- **Seppia**：`config.json` 的 `model` 指向分片 1，加 `--ple-path ...00002-of-00002.gguf`；原生 `MTP-3 (q4)` 照常启用（NLL 与原分片 1 精确一致：`1.642422` / `ppl 5.167672`）。
- **Strata**：UI 配置 `--native` / `--native-dense-gguf` / `vision.model` 同样指向分片 1，`--ple-gguf` 指向分片 2；引擎按分片 1 of 2 校验通过。
- **单一入口**：两引擎最终共用同一个文件名，不再需要 `unified-41.gguf` 或 NTFS 硬链接；`trunk40` 与旧 pack 已删除。
- **pack 偏移**：新分片 1 的数据段起点比原 `trunk40` 晚 1984 B，故 `packs/qwen4-35b-a3b-ud-iq4_xs-unified/native_experts.txt` 仅把 `gate_off/up_off/down_off` 三列 +1984（其余文件硬链接复用，~0.8 GiB）；UI 配置的 `--pack` 与 `tokenizer` 同步指向该目录。

物理磁盘占用 **31.43 GiB**（单份 dense 19.11 + PLE 10.73 + mmproj 0.84 + pack 0.75 + profile 0.08）。`model_service.py` 中的 `single_copy`（按需派生/清理 `trunk40`）已改为 `false`，仅作为回退机制保留；`sync` 动作仍可用于手动管理旧式派生视图。

---

### 4. 开机自启：任务计划程序

#### CMD 一行创建

```cmd
schtasks /Create /TN "Seppia Model Server" /TR "\"D:\Portable\Python\Python310\pythonw.exe\" \"D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\model_service.py\"" /SC ONLOGON /RL LIMITED /F
```

`/SC ONLOGON` 在用户登录后以当前用户启动（可正常获取桌面/GPU 会话），`/F` 表示同名任务已存在则覆盖；`pythonw.exe` 无控制台窗口，脚本自带 `--startup-delay 5` 等待桌面与 GPU 就绪。

#### 任务运维命令

```cmd
schtasks /Query /TN "Seppia Model Server" /V /FO LIST
schtasks /Run    /TN "Seppia Model Server"
schtasks /End    /TN "Seppia Model Server"
schtasks /Delete /TN "Seppia Model Server" /F
```

---

### 5. 日志与常见排查

- 所有启动器消息与引擎输出都**追加**到 `logs/model_server.log`，每次启动有 `[launcher] Session started (PID ..., engine ...)` 分隔，API Key 在命令行日志中显示为 `<redacted>`。
- 不带 API Key 请求 `/v1/models` 返回 `401`，带 Strata Key 返回 `200` 且 `id=qwen4-35b-a3b-ud-iq4_xs`，属预期。
- 端口被 Strata 桌面版或其他服务占用时脚本直接跳过并写日志（不会抢端口）；`stop` 会打印占用者 PID/进程名且不误杀外部进程。需要共存时给其中一个传 `--port 8003`。
- 停止服务：`python model_service.py stop`；或 `taskkill /F /IM seppia.exe`，启动器检测到子进程退出后自动清理锁文件并结束；也可用 `schtasks /End /TN "Seppia Model Server"`。
- 若日志出现 `Seppia exited with code 3221225786`（`0xC000013A`，STATUS_CONTROL_C_EXIT）或临时终端会话报 `exit code 127`，说明承载它的控制台会话关闭时向进程组发了 Ctrl+C，不是模型或配置故障；用 `pythonw.exe` + `CREATE_NO_WINDOW` 后台启动或任务计划程序可避免。
- 冷启动（重启电脑后首次）若用 `--ple-io mmap`，11.5 GB PLE 表会通过 page fault 推迟到首次推理，首请求 TTFT 可能变长；追求首请求稳定可改用 `--ple-io ram`（加载多约 50 s）。
- **`context_length_exceeded` / 客户端 502 报错**：`/v1/models` 的 `max_model_len = ctx - 240`；先确认客户端连着当前 1M 实例而非旧的小上下文实例，或调小客户端上下文/开启新会话。
- **VS Code Copilot `502 No BYOK model found for customendpoint/Local/...`**：模型名统一后，Copilot 记住的旧会话模型 ID 不在 `%APPDATA%\Code\User\chatLanguageModels.json` 的 `Local` 端点 `models` 列表里。可在该文件的 `Local.models` 中补一条同 URL 的旧 ID 别名（如在 `qwen4-35b-a3b-ud-iq4_xs` 之外保留 `qwen4-35b-a3b-compact`），或在 Copilot 模型选择器里改选 `qwen4-35b-a3b-ud-iq4_xs`；引擎会忽略请求体中的 `model`，统一以 `qwen4-35b-a3b-ud-iq4_xs` 应答。

---

### 6. 关联文档

- Seppia 安装、SHA-256 与加载优化实测：`..\..\Seppia.md`
- Strata 端口与 API Key 机制：`..\..\Strata.md`
