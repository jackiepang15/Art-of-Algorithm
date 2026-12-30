# Model Server

## Qwen 4 — Seppia / Strata 模型服务启动经验

本目录用 `model_service.py`（原名 `seppia_service.py`）启停 `Qwen4-35B-A3B` 服务，支持两种推理引擎：

- `--engine seppia`：直接 `seppia.exe serve`，吞吐参数完全由本目录 `config.json` 与 CLI 控制（默认引擎，1M 上下文保 vision 最优档）。
- `--engine strata`：启动 Strata 自己的 `serve/server.py --engine strata`，**模型参数直接取 Strata UI 写入的 `C:\Users\Jackie-Desktop\AppData\Local\Strata\install\strata-qwen4-35b-a3b-ud-iq4_xs.json`**（`args` / `user_args` / `env` / `model_name` / `aliases`）。

两种引擎**沿用同一套 Strata 端口、API Key 与模型名别名**，使 VS Code 等已有 OpenAI 兼容客户端无需改动即可在 Seppia 与 Strata 之间切换。开机自启采用 **Windows 任务计划程序（At log on）**，不使用 VBS / 启动文件夹。

---

### 1. 目录文件

| 文件                     | 作用                                                                                                                                                                    |
| ------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `model_service.py`       | **统一服务控制脚本**（纯标准库）：`start`（默认）/ `stop` / `restart` / `status`；`--engine seppia\|strata` 选择引擎；解析配置与 CLI 参数，拉起或关停对应引擎及其子进程 |
| `config.json`            | 默认参数覆盖文件，含 `"engine"` 与 `"strata"` 段；`port` / `api_key` / `model_id` 为 `null` 表示运行时从 Strata 读取                                                    |
| `logs/model_server.log`  | **唯一固定日志文件**（旧的 `seppia_server.log` 首次运行自动迁移），每次启停追加、不截断；含会话分隔头、生效的 CLI 覆盖、引擎自身输出                                    |
| `logs/model_server.lock` | 记录当前启动器 PID，防止重复启动（`stop` 后自动清理；兼容旧 `seppia_server.lock`）                                                                                      |

服务地址：`http://127.0.0.1:7831/v1`（`/v1/models`、`/v1/chat/completions`、`/metrics`、`/` 内置 Chat UI）。

---

### 2. 配置来源与优先级

**优先级（高 → 低）**：命令行参数 > `config.json` > 本机 Strata 配置 > 脚本内置默认值。

| 项                 | Strata 来源                                                                      | 当前值                                                                    |
| ------------------ | -------------------------------------------------------------------------------- | ------------------------------------------------------------------------- |
| 端口               | `%LOCALAPPDATA%\Strata\shell-prefs.json` → `port`                                | `127.0.0.1:7831`                                                          |
| API Key            | `~\.strata\data\state.json` → `serving.apiKey`                                   | `sk-strata-…`（与 VS Code 配置一致）                                      |
| 模型名（Seppia）   | `%LOCALAPPDATA%\Strata\install\strata-qwen4-35b-a3b-compact.json` → `model_name` | `qwen4-35b-a3b-compact`                                                   |
| Strata UI 运行配置 | `%LOCALAPPDATA%\Strata\install\strata-qwen4-35b-a3b-ud-iq4_xs.json`              | `model_name=qwen4-35b-a3b-ud-iq4_xs`，`aliases=["qwen4-35b-a3b-compact"]` |

Strata 引擎的 `args` 由 UI 维护：`--pack ...\qwen4-35b-a3b-ud-iq4_xs --native ...\trunk40-UD-IQ4_XS.gguf --ple-gguf ...-00002-of-00002.gguf --kv int8 --vision --spec 2 --max-context 1048576 --kv-resident 16384 --vram-reserve-mib 128`；`user_args`（`--vram-reserve-mib 128`）在每次启动时覆盖生成的 `args`，`env` 含 `STRATA_ADAPT_LAG=0`、`STRATA_ADAPT_FETCH=0`（2026-12-31 优化）。本脚本只追加 `--host`、`--port`、`--api-key`，不会改写 UI 配置文件。注意 UI JSON 里 `"port": 8080` 会被本脚本的 `--port`（默认 7831）覆盖，所以两引擎与 VS Code 共用 7831。

模型路径：`D:\Jackie\Models\Qwen4-35B-A3B-GGUF\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf`（另需同目录 `00002-of-00002.gguf` 与 `mmproj-F16.gguf`；三文件 SHA-256 与 ModelScope 官方一致）。Seppia 可执行文件：`D:\Portable\seppia\bin\seppia.exe`（v0.8.6，Windows `cu134` 包，bin 已加入用户 PATH）。

---

### 3. 脚本用法与 tok/s 关键参数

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

# 显式指定 Seppia 吞吐参数启动
python $S start --engine seppia --draft-tokens 3 --vram-reserve off --lm-head-q6 --prefill-chunk 512 --ple-io mmap

# Strata 透传 server.py 原始 flag / 环境变量（例：允许任意模型名、关闭 RAM 保底）
python $S start --engine strata --strata-arg --any-model --strata-env STRATA_RAM_KEEP_GIB=0

# 只打印最终命令或关停目标，不实际执行
python $S start --dry-run
python $S start --engine strata --dry-run
python $S stop --dry-run
python $S --help
```

**后台启动（无控制台窗口，关掉终端不停止）**：`model_service.py` 是前台常驻启动器，直接用 `python.exe` 跑会占用当前终端；后台运行请用 `pythonw.exe` + `Start-Process`：

```powershell
Start-Process -FilePath 'D:\Portable\Python\Python310\pythonw.exe' -ArgumentList '"D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\model_service.py"'
# 指定 Strata 引擎：在 ArgumentList 后追加 'start --engine strata'
# 查看状态 / 关停仍用 python model_service.py status / stop
```

`pythonw.exe` 无控制台，但 `seppia.exe` / `strata.exe` 属于 Windows 控制台子系统程序，若不加 `CREATE_NO_WINDOW`，系统会在子进程启动时另开一个 `conhost.exe` 黑色命令行窗口。脚本已对所有子进程统一传入 `creationflags=CREATE_NO_WINDOW`（`NO_WINDOW_FLAGS`），stdout/stderr 仍追加到 `logs/model_server.log`，并已对 `pythonw` 做异常兜底；实测后台启动后 `seppia.exe` 下无 `conhost.exe` 子进程，全程静默。不要用 PowerShell `Start-Job`（会随当前会话退出）。登录自启由计划任务 `\Seppia Model Server` 以同样方式调用 `pythonw.exe`。

**Strata 引擎专属项**：`--strata-config PATH`（默认 UI 的 `strata-qwen4-35b-a3b-ud-iq4_xs.json`，支持 `old-models/` 归档回退）、`--strata-python PATH`、`--strata-server PATH`、`--strata-arg FLAG`（可重复，追加给 `serve/server.py`）、`--strata-env KEY=VALUE`（可重复，注入子进程环境变量）。`config.json` 中也可写 `"strata": {"config": ..., "env": {...}}` 等价于 `strata_*` 平铺键。启动 Strata 时工作目录自动设为 `D:\Portable\Strata\control`，Seppia 专属调优参数会被忽略。

**关停说明**：`stop` 同时识别两种引擎——匹配本服务端口（`--port 7831`）或模型路径的 `seppia.exe`，匹配 `--config <strata 配置>` / `--port` 的 Strata `serve/server.py` 及其子进程 `strata.exe` / `strata-vision.exe`，以及本目录的 `model_service.py` 启动器进程；先尝试温和终止，6 秒内端口未释放再强制结束（Strata 用 `taskkill /T` 结束整棵进程树），并清理锁文件。它不会误杀其他实例。若要阻止下次登录自动拉起，另需在管理员终端执行 `Disable-ScheduledTask -TaskName "Seppia Model Server"`（或 `schtasks /Change /TN "Seppia Model Server" /DISABLE`）。

> **⚠️ 计划任务待改指（2026-12-30）**：`seppia_service.py` 兼容 shim 已删除，但既有任务 `\Seppia Model Server` 的 Action 因 UAC 限制（`Set-ScheduledTask`、`schtasks /Change` 均返回 `Access is denied`）仍指向该已删除文件，**下次登录将无法自动启动**。请在**管理员终端**执行下面一行改指后再验证：
>
> ```powershell
> Set-ScheduledTask -TaskName "Seppia Model Server" -Action (New-ScheduledTaskAction -Execute 'D:\Portable\Python\Python310\pythonw.exe' -Argument '"D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\model_service.py"')
> (Get-ScheduledTask -TaskName 'Seppia Model Server').Actions | Select-Object Execute,Arguments
> ```

**吞吐/显存关键 args**（均由 18 轮实测收敛得出）：

| 参数                                                     | 作用与推荐值                                                                                                                                                                                                                                                           |
| -------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--draft-tokens 3`                                       | MTP-3 投机解码，相对默认 MTP-2 **+9.8%**                                                                                                                                                                                                                               |
| `--vram-reserve off`                                     | 去掉显存安全余量，常驻 MoE 层 10 → 13/40，累计约 **+16%**                                                                                                                                                                                                              |
| `--lm-head-q6` / `--no-lm-head-q6`                       | Q6 量化 lm_head 回收显存到 14/40 层，长输出再提升；默认 on                                                                                                                                                                                                             |
| `--prefill-chunk 512`                                    | 缩减 prefill scratch 约 360 MiB → 15/40 层；默认 512                                                                                                                                                                                                                   |
| `--quant kv=int8`                                        | 1M 上下文档（与 Strata `--kv int8` 一致）；只有非 sealed KV 支持 `--kv-resident`。32K 上下文下 `kv=seal2` 更快                                                                                                                                                         |
| `--kv-resident 65536` / `--kv-host-budget auto`          | 主机内存流式稀疏 KV：1M 下实际 VRAM 窗口 `W=4096`，其余 KV 放 pinned host RAM，`kv_res=ON` 命中率约 98%，保留 MTP-3 与 12/40 常驻 MoE；1M 上下文保速的最优档                                                                                                           |
| `--ple-io {ram,mmap,direct}`                             | `mmap` 加载快 40%（123.6 → 73.0 s），推理仅 -1.9%；`ram` 推理最快但加载多 ~50 s                                                                                                                                                                                        |
| `--vision dynamic`                                       | **保留 vision**（API `input_modalities=["text", "image"]`），视觉塔按需加载而非常驻；省 ~0.44 GiB 显存，MoE 专家槽 3009 → 3280，加载 24–28 s，相对 vision resident 稳定 **+1.4%**，识图请求实测 HTTP 200 返回正确颜色                                                  |
| `--moe-host-budget 16gb`                                 | 限制 pinned host MoE 预算略低于 auto 的 16.70 GiB：前 4 层获得 **256/256 全量 GPU 专家槽**，其余 36 层 65–66 槽，总常驻容量约 3418 vs auto 3100（+10%）；`moe_mma` 快路径与 `spill_mode=gpu` 均保留，与 `--vision dynamic` 组合稳定 **再 +3.2%**，加载时间不变（24 s） |
| `--vram-budget 12gb` / `--ctx 1048576` / `--kv-disk off` | 12 GB 显存、**1M 上下文**（API `max_model_len=1048576`）、禁用 NVMe KV 落盘                                                                                                                                                                                            |
| `--embed-host` / `--no-embed-host`                       | BF16 embedding 放 pinned host RAM；默认 on                                                                                                                                                                                                                             |

其他：`--host`、`--port`、`--api-key`、`--model-id`、`--model`、`--seppia-exe`、`--startup-delay`、`--log-level`、`--lang`、`--config PATH`、`--extra-arg FLAG`（可重复透传原始 flag）。日志会记录本次生效的 CLI 覆盖。

**已排除的负优化**（勿再尝试）：`--spill-mode hybrid`（关闭 `moe_mma` 快路径）、`--min-confidence 0 / 0.5`、`--quant dense=int8`、`--profile 3090`、`--max-batch 1 / 3`、`--draft-experts 8`、`--drafter=int8`、`--checkpoint-slots 0 / 2`、`--kv-resident off`（32K + seal2 下）、`--cuda-graphs off`、`--draft-tokens 4 / 5`、`--itl-target-ms 0`、`--moe-host-budget 14gb / 17gb`、`--vision dynamic + --quant vision=nvfp4/int8`。

**1M 上下文实测与 22 轮迭代（2026-12-30，`--ctx 1048576`，评分 = (256 tok 稳态 + 1024 tok 均值)/2）**：

先把原 `kv=seal2` 的 `--ctx` 直接改成 1048576：可启动（`max_model_len=1048336`），但 KV 预留把常驻 MoE 压到 **5/40**，256 tok 仅 **25.1 tok/s**；且 `--kv-resident` 与 sealed KV 互斥。改 `--quant kv=int8 --kv-resident 32768 --kv-host-budget auto`（`kv_res=ON(W=2048,hit=97.8%)`，12/40 常驻层，加载 22–24 s，`max_model_len=1048576`）作为 1M 基线后逐轮迭代：

| 轮次/变体                                      | 相对基线的改动                            | 256 tok   | 1024 tok  | score         | 相对当前最优 |
| ---------------------------------------------- | ----------------------------------------- | --------- | --------- | ------------- | ------------ |
| 基线（2 次均值）                               | `kv=int8, kv-resident 32768, prefill 512` | 51.82     | 54.79     | 53.31         | —            |
| **`kv-resident 65536`（2 次均值，最终）**      | VRAM 窗口 W=2048 → **4096**，恢复 MTP-3   | **56.80** | **54.37** | **55.08**     | **+3.3%**    |
| `kv-resident 65536 + prefill 1024`             | 更大 prefill chunk（两次 55.03 / 51.50）  | —         | —         | 53.27         | -3.3%        |
| `prefill 256`                                  | 更小 prefill chunk                        | 53.14     | 54.46     | 53.80         | +0.9%        |
| `kv-resident 49152`                            | 中间窗口                                  | 52.19     | 54.57     | 53.38         | +0.1%        |
| `kv-resident 81920`                            | 更大窗口                                  | 50.84     | 55.19     | 53.02         | -3.7%        |
| `kv-resident 98304`                            | 过大窗口（加载 56 s）                     | 50.59     | 50.10     | 50.34         | -8.6%        |
| `draft-tokens 4`                               | 增加投机草稿                              | 51.87     | 53.84     | 52.86         | -4.0%        |
| `kv-disk auto`                                 | NVMe KV 落盘                              | 48.83     | 56.01     | 52.42         | -4.8%        |
| `prefill 2048`                                 | 大 prefill                                | 50.91     | 52.65     | 51.78         | -6.0%        |
| `kv=seal4, kv-resident off`                    | 4-bit sealed KV（草稿接受率 56.6%）       | 49.93     | 52.93     | 51.43         | -6.6%        |
| `kv=fp8`                                       | FP8 KV                                    | 49.71     | 52.92     | 51.31         | -6.8%        |
| `draft-tokens 2`                               | MTP-2                                     | 49.90     | 52.49     | 51.20         | -7.0%        |
| `kv-resident 16384` / `auto`                   | 窗口 W=1024，关闭投机、退回 hybrid spill  | 42.16     | 44.61     | 43.39         | -21%         |
| `kv-host-budget 16gb`                          | 固定主机 KV 预算                          | 34.88     | 38.33     | 36.61         | -34%         |
| `--moe-host-budget 14gb`                       | 压缩 MoE pinned host                      | 35.51     | 35.69     | 35.60         | -35%         |
| `--min-confidence 0.5` / `--vram-reserve 128m` | 阈值/显存余量                             | —         | —         | 47.57 / 49.58 | -14% / -10%  |
| `--ple-io ram` / `kv=k8v4`                     | 不可行（VRAM/host 不足、格式不支持）      | —         | —         | fail          | —            |

**收敛判定**：相对基线最高稳定收益为 `+3.3%`（`--kv-resident 65536`），所有其他变体 ≤ +1%，迭代增益已不足 5%；重复采样显示本机单轮波动约 ±3–5 tok/s。最终 1M 配置：`--quant kv=int8 --ctx 1048576 --kv-resident 65536 --kv-host-budget auto --kv-disk off --draft-tokens 3 --vram-reserve off --lm-head-q6 on --prefill-chunk 512 --ple-io mmap --embed-host`。逐轮原始结果留存于 `D:\tmp\seppia_1m_iter.log`，驱动脚本 `D:\tmp\seppia_sweep_1m.py`。

**二轮收敛（2026-12-30 晚，阈值收紧到 <1%）**：先用随机采样（`temperature=0.7`）跑了 17 个新参数变体，发现评分波动主要由 MTP 草稿接受率（40.8%–47.9%）驱动，单轮噪声达 ±3–5%，无法分辨 <1% 的收益。于是改用 **确定性 greedy（`temperature=0`）+ 从 `[seppia:perf]` 提取纯 decode 吞吐（`generated / decode_s`）**，并按 ABBA 顺序做 2 个交叉配对周期，抵消时间漂移。

| 变体（相对 `kv-resident 65536` 基线）                                                                     | 确定性 decode tok/s                                                    | 判定                                |
| --------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------- | ----------------------------------- |
| 基线（vision resident）                                                                                   | 66.57 / 66.61                                                          | —                                   |
| **`--vision off`**                                                                                        | **66.55 / 68.71**（同接受率对照 +3.15%；按接受率归一化 +2.0% / +3.1%） | **唯一稳定 ≥1% 的真实提升，已采纳** |
| `--vision off --kv-idle-reclaim-ms 0` / `--spill-mode auto` / `--prefill-chunk 256`                       | 规范化步速 27.8–28.2 vs `vision off` 27.9–28.0                         | 均 <1%，属噪声                      |
| `--vision dynamic`                                                                                        | 57.41 vs 57.37（0.7 采样）                                             | 无收益                              |
| `--kv-resident 57344` / `69632`                                                                           | 58.23 / 57.66（0.7 采样）                                              | -3% / -4%                           |
| `--checkpoint-slots 2` / `--qcache off` / `--no-prompt-skip` / `--min-park-tokens 1024`                   | 56.81 / 57.09 / 58.75 / 57.66                                          | 均负收益                            |
| `--ple-io direct --ple-cache 1gb` / `--draft-tokens 5` / `--no-multi-slot-spec` / `--cache-isolation off` | 50.79 / 54.95 / 50.19 / 启动失败                                       | 负收益/不可用                       |

**三轮收敛（2026-12-30 深夜，必须保留 vision 的约束下重新寻优）**：`--vision off` 虽能 +2–3%，但会失去识图能力，故撤销并改回 `"vision": "dynamic"`（视觉塔按需加载，不常驻显存）。以同一套确定性 greedy + ABBA 配对法重跑 4 轮：

| 变体（相对 vision resident 基线 63.05 tok/s）                                                                                                         | 确定性 decode tok/s                                   | 判定                                         |
| ----------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------- | -------------------------------------------- |
| `--vision dynamic`                                                                                                                                    | 63.95 / 63.89 / 65.25（三轮均值 64.36）               | **+1.4%~+3%，保留完整视觉质量，已采纳**      |
| `--quant vision=nvfp4`（resident）                                                                                                                    | 64.04（接受率更低，步速 +3.4%）                       | 略快但降视觉精度，未采纳                     |
| `--vision dynamic --quant vision=int8` / `nvfp4`                                                                                                      | 63.11 / 62.44                                         | 组合无收益                                   |
| `--vision dynamic --moe-host-budget 16gb`                                                                                                             | **67.34**（3 周期，vs 同基线 65.25）                  | **再 +3.2%，稳定领先，已采纳（累计 +6.8%）** |
| `--vision dynamic --moe-host-budget 15gb`                                                                                                             | 65.21（vs 16gb 65.10）                                | 差 0.17% <1%，收敛                           |
| `--vision dynamic --moe-host-budget 17gb` / `kv-resident 49152` / `32768` / `itl-target-ms 0` / `min-confidence 0` / `draft-tokens 4` / `max-batch 1` | 61.47 / 65.41 / 64.12 / 62.97 / 62.94 / 60.14 / 56.82 | 均无稳定收益                                 |
| `--vision dynamic --kv-resident 49152 --moe-host-budget 16gb`                                                                                         | 66.48（load 51 s）                                    | 组合不如单用 16gb                            |

**最终 1M 配置（保留 vision，已写入 `config.json`）**：`--vram-budget 12gb --quant kv=int8 --ctx 1048576 --kv-resident 65536 --kv-host-budget auto --moe-host-budget 16gb --kv-disk off --draft-tokens 3 --vram-reserve off --lm-head-q6 on --prefill-chunk 512 --ple-io mmap --embed-host --vision dynamic`。`model_service.py` 新增 `--vision`、`--moe-host-budget` 参数与对应 config.json 字段（含 `old-models/` 配置归档回退）。8003 端口端到端实测：`/v1/models` 为 `max_model_len=1048576`、`input_modalities=["text", "image"]`，VSCode 原模型名 `qwen4-35b-a3b-compact` 文本请求与 1×1 红色 PNG 识图请求均 HTTP 200（回答「红色」），加载 22.5 s，测试服务已关闭。逐轮数据：`D:\tmp\seppia_1m_iter_v2.log`、`D:\tmp\seppia_ab_1m.log`；脚本：`D:\tmp\seppia_sweep_1m_v2.py`、`D:\tmp\seppia_ab_1m.py`。

此前 32K 档最终实测（RTX 3060 Laptop 12 GB，`D:\Jackie\Models\...`，同题配对）：

- 256 tok 稳态约 **63–70 tok/s**，1024 tok 约 **67–76 tok/s**；对比 Strata Compact（256 稳态 55.2 / 1024 51.4 wall）快约 17–38%
- `--ple-io mmap` 下加载 `ready_s` 31.6–73 s（系统缓存冷热有别），`--ple-io ram` 下 123.6 s

---

### 4. 开机自启：任务计划程序（推荐）

用 **At log on / ONLOGON**，而不是 At startup / ONSTART：ONSTART 在系统启动阶段、用户登录前以 SYSTEM 运行，拿不到当前用户的桌面/GPU 会话；ONLOGON 在登录后以当前用户启动，CUDA 上下文正常。脚本本身带 `--startup-delay 5`（可在 `config.json` 调整）等待桌面与 GPU 就绪。

**方案 A — CMD 一行创建（推荐）**

```cmd
schtasks /Create /TN "Seppia Model Server" /TR "\"D:\Portable\Python\Python310\pythonw.exe\" \"D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\model_service.py\"" /SC ONLOGON /RL LIMITED /F
```

`pythonw.exe` 无控制台窗口；`/F` 表示同名任务已存在则覆盖。

**方案 B — PowerShell（参数更清晰，可设无限运行时长）**

```powershell
$action = New-ScheduledTaskAction -Execute 'D:\Portable\Python\Python310\pythonw.exe' -Argument '"D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\model_service.py"'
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
- 操作 → 新建 → 程序：`D:\Portable\Python\Python310\pythonw.exe`；参数：`"D:\Jackie\Art\Art-of-Algorithm\60_ai\ai_test\Model_Server\model_service.py"`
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

- 所有启动器消息与引擎输出都**追加**到 `logs/model_server.log`，每次启动有 `[launcher] Session started (PID ..., engine ...)` 分隔，API Key 在命令行日志中显示为 `<redacted>`。
- 不带 API Key 请求 `/v1/models` 返回 `401`，带 Strata Key 返回 `200` 且 `id=qwen4-35b-a3b-compact`，属预期。
- 端口被 Strata 或其他服务占用时脚本直接跳过并写日志（不会抢端口）；需要共存时给其中一个传 `--port 8003`。
- 停止服务：`taskkill /F /IM seppia.exe`，启动器检测到子进程退出后自动清理锁文件并结束；或用 `schtasks /End /TN "Seppia Model Server"`。
- 若日志出现 `Seppia exited with code 3221225786`（`0xC000013A`，STATUS_CONTROL_C_EXIT）或启动器所在后台任务报 `exit code 127`，说明启动它的临时控制台/终端会话被关闭并向进程组发了 Ctrl+C，不是模型或配置故障；任务计划程序以无控制台的 `pythonw.exe` 启动可避免这种情况（此时锁文件会自动清理，`schtasks /Run` 或下次登录可重新拉起）。
- 冷启动（重启电脑后首次）若用 `--ple-io mmap`，11.5 GB PLE 表会通过 page fault 推迟到首次推理，首请求 TTFT 可能变长；追求首请求稳定可改用 `--ple-io ram`（加载多约 50 s）。
- 加载慢的历史原因：模型此前放在 E 盘 USB 外置 SSD，但链路实际只跑 ~37–42 MB/s（USB 2.0 速率），32 GB 读取耗时 1047 s；移至内置 SSD `D:\Jackie\Models\...` 后降到 31–140 s。--ple-io mmap 再省约 50 s。
- **`context_length_exceeded` / 客户端 502 报错**：`/v1/models` 的 `max_model_len = ctx - 240`。旧默认 `--ctx 8192` 只给 7952 token，客户端一次发送 18943 token 时返回 `400 prompt has 18943 tokens, which exceeds the model's maximum context length of 7952 tokens`，客户端重试 5 次后包装成 502。当时已把默认上下文提到 `--ctx 32768`（`max_model_len=32528`）；实测 `--ctx 16384 / 24576 / 32768` 均能在 12 GB 卡上启动，常驻层 13–14/40（8192 时为 14/40，32768 下启动器实测 13/40；KV 通过 CUDA VMM 按需增长，初始 512/2048 pages），18,333 prompt token 的请求在 32768 下返回 HTTP 200、无 OOM（但长 prompt 预填充会明显变慢，且 `--kv-resident` 不能与 `seal2` 组合）。若客户端仍报超限，检查是否连着旧的 8192 实例，或调小客户端上下文/开启新会话。

---

### 7. Strata 引擎 1M + vision 优化与双引擎对比（2026-12-30/31）

**统一测速口径**：8003 端口、同一组 6 条中英混合长文本提示 × 2 轮 = 12 个样本、`temperature=0`、`enable_thinking=false`、`max_tokens=256`，取引擎日志里的纯 decode 吞吐（`strata serve: ... generated in ... ms (... tok/s)` 与 `[seppia:perf] generated/decode_s`）。全程 `--max-context 1048576`（两引擎 `/v1/models` 均 `max_model_len=1048576`）、保留 vision（Strata `input_modalities=["text","image"]`，Seppia `--vision dynamic`）。脚本：`D:\tmp\engine_bench.py`、`D:\tmp\run_batch.py`、`D:\tmp\make_strata_variants.py`，逐轮结果 `D:\tmp\strata_bench\results.json`。

**Strata 迭代（30+ 候选，最后以 ABBA 配对确认）**：

| 配置（相对 UI 基线） | 吞吐 tok/s | 判定 |
| --- | --- | --- |
| UI 基线（`--vram-reserve-mib 512`、无 adapt env） | 55.32（早期）/ 64.05–65.04（ABBA 同期） | 基线 |
| **`--vram-reserve-mib 128` + `env.STRATA_ADAPT_LAG=0` + `STRATA_ADAPT_FETCH=0`（最终采纳）** | **65.94 / 66.79 / 67.14**（ABBA 均值 66.62，同期基线均值 64.55） | **+3.2%，稳定 >1%，已写入 UI JSON** |
| 同上但 `--vram-reserve-mib 0 / 256` | 66.61 / 67.56 | 与 128 差 <1.5%，收敛 |
| 仅 `STRATA_ADAPT_LAG=0` + `STRATA_ADAPT_FETCH=0` | 66.85（快档）/ 55.39（慢档） | 主要提速项，但 512 reserve 易受 WDDM 分页影响 |
| 仅 `--vram-reserve-mib 128` / `--expert-cache off` / `STRATA_KVA=1` | 60.50 / 58.05 / 56.52 | +1%~+9% 但未配对，弱于组合 |
| `--spec 3` / `--spec 4` / `--lookup-max-t 0` / `--prefill 2048` / `STRATA_KQP_PARALLEL=0` | 52.06 / — / 53.51 / 53.26 / 52.11 | 负收益 |
| `STRATA_ROUTE_PRIOR=1.5` / `STRATA_ROUTE_TAIL_SKIP=7` / 两者 | 52.47 / 53.82 / 53.81 | 旧 Compact 的提速开关在 0.1.97 GGUF 引擎上负收益 |
| `STRATA_RAM_KEEP_GIB=0` / `--kv-resident 32768/8192/4096` / `--expert-cache off + 128` | 55.13 / 54.41 / 55.89 / 55.31 / 62.54 | 无稳定增益或弱于最终组合 |

提速机制：`--vram-reserve-mib 128` 让引擎运行时保有 ~876–933 MiB 空闲显存（512 档仅 ~636–663 MiB，低于 WDDM 960 MiB 安全线会触发分页，`link_gbps` 从 12.2 掉到 11.6、PCIe 专家读取比例 0.5%→1.8%）；关闭 `ADAPT_LAG/ADAPT_FETCH` 减少自适应专家预取开销（注意 `STRATA_ADAPT_FETCH=0` 与逐 bit 一致的文本略有差异，与 Compact 上的路由提速开关性质类似）。最终 UI 配置已备份为 `strata-qwen4-35b-a3b-ud-iq4_xs.json.opt-backup-20261230-ud`。

**同数据双引擎对比（同一系统状态下交替运行、各 3 次 × 12 样本）**：

| 引擎 | tok/s（3 次） | 均值 | 加载时间 | 结论 |
| --- | --- | --- | --- | --- |
| **Seppia**（`config.json` 1M + vision dynamic + moe-host 16gb） | 63.80 / 65.20 / 63.92 | **64.31** | 28–101 s | **更快 +16.5%，启动快 3–6×，登录自启选它** |
| Strata（优化后 UI JSON） | 54.66 / 56.27 / 54.74 | 55.22 | 142–174 s | 相同数据下较慢且对 PCIe/WDDM 状态更敏感 |

在 Strata 的“快档”（PCIe 12.2 GB/s、空闲显存 ≥876 MiB）里它可到 66–67 tok/s，与 Seppia 接近，但本机状态会偶发切换到“慢档”（54–56 tok/s），而 Seppia 三次均在 63.8–65.2，稳定性也更好。故 `config.json` 保持 `"engine": "seppia"`，登录任务应使用 `model_service.py`（默认 Seppia）。

---

### 8. 关联文档

- Seppia 安装、SHA-256、18 轮调优逐轮数据与加载优化实测：`..\..\Seppia.md`
- Strata 端口与 API Key 机制、Compact 提速经验：`..\..\Strala.md`
