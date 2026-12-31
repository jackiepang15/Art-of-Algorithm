# Seppia

[sfumato-ai/seppia](https://github.com/sfumato-ai/seppia) — 单文件 C++20/CUDA LLM 推理引擎，零 Python / 零 PyTorch / 零外部运行时依赖，自带 OpenAI / Anthropic 兼容 API 与离线 Chat UI。支持 Qwen4-35B-A3B、Qwen3.6-35B-A3B、NemoChonk-Nano-95B-A7B、Muse-Glimmer-1.5-30B、Inkling-2-Mini。

## 1. 安装环境

| 项目     | 本机实测                                                                                                    |
| -------- | ----------------------------------------------------------------------------------------------------------- |
| 系统     | Windows x86_64，PowerShell 5.1                                                                              |
| GPU      | NVIDIA GeForce RTX 3060 Laptop 12 GB（`sm_86` / compute cap 8.6）                                           |
| 驱动     | 591.86，CUDA Version 13.1                                                                                   |
| 安装目录 | `D:\Portable\seppia`（`bin\seppia.exe`，与 `D:\Portable\Strata` 等便携工具同目录；避免占用 C 盘）           |
| 发行版本 | `v0.8.6`（2026-12-27）                                                                                      |
| 安装包   | `seppia-windows-x86_64-cu134.zip`，848,696,483 B（809.3 MiB）                                               |
| SHA-256  | `0aa1d69bdcf95e09bbbc60f36c2adfeb710492768d08ec887733700fda54801b`（来自 release `SHA256SUMS.txt`）         |
| 许可证   | BUSL-1.1：个人/学术/评估及年收入或融资 < $1M 免费商用；≥ $1M 或提供托管 API 需商业授权；4 年后转 Apache-2.0 |

### CUDA 变体选择

官方 `install.ps1` 按驱动自动选择：驱动 CUDA ≥ 13.4，或驱动 ≥ 13.0 且 GPU 全是原生 cubin 架构（`sm_86` / `sm_89` / `sm_120`）时选 `cu134`（开启 L2 hints），否则回退 `cu128`（PTX-safe）。本机 CUDA 13.1 + `sm_86` 命中原生 cubin 条件，因此选 **cu134**；`sm_75`（RTX 20 / T4）不支持。

## 2. 安装步骤

官方一键脚本已保存在 `D:\Portable\seppia-install.ps1`（与 GitHub `main/install.ps1` 一致）：

```powershell
# 本机执行策略禁止未签名脚本，用进程级 Bypass，不改系统策略
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
$env:SEPPIA_INSTALL_DIR = 'D:\Portable\seppia'
& 'D:\Portable\seppia-install.ps1'
```

脚本会下载 `seppia-windows-x86_64-<cu128|cu134>.zip`、解压到 `$SEPPIA_INSTALL_DIR`（默认 `%LOCALAPPDATA%\seppia`）、把 `bin` 加入用户 PATH，并运行 `seppia doctor` 自检。环境变量 `SEPPIA_VERSION` 可锁定版本，`SEPPIA_CUDA` / `-Cuda` 可强制 `cu128` 或 `cu134`。

**本机下载踩坑**：脚本用 `Invoke-WebRequest` 下载 809 MiB 时极慢（本地代理约 80 KB/s，绕开代理也仅约 100 KB/s，curl 直连 sustained 约 180–190 KB/s）；最后由浏览器手动下载完成。无论何种方式，都应核对 SHA-256：

```bash
certutil -hashfile "D:\tmp\seppia-windows-x86_64-cu134.zip" SHA256
# 期望：0aa1d69bdcf95e09bbbc60f36c2adfeb710492768d08ec887733700fda54801b
```

```powershell
Expand-Archive -Path 'D:\tmp\seppia-windows-x86_64-cu134.zip' -DestinationPath 'D:\Portable\seppia' -Force
# 若走官方脚本则自动追加用户 PATH；手动解压需要自行把 D:\Portable\seppia\bin 加入用户 PATH
$BinDir = 'D:\Portable\seppia\bin'
$UserEntries = @([Environment]::GetEnvironmentVariable('Path','User') -split ';' | Where-Object { $_ })
if (-not ($UserEntries | Where-Object { $_.TrimEnd([char[]]'\/') -ieq $BinDir })) {
  [Environment]::SetEnvironmentVariable('Path', (($UserEntries + $BinDir) -join ';'), 'User')
}
& "$BinDir\seppia.exe" --version
& "$BinDir\seppia.exe" doctor
```

解压结果：`bin\seppia.exe`（836,136,448 B）、`bin\cublasLt64_13.dll`（493,474,416 B）、`bin\cudart64_13.dll`、`msvcp140.dll`、`vcruntime140.dll`、`vcruntime140_1.dll`、`LICENSE`、`THIRD_PARTY_NOTICES.txt`。已将 `D:\Portable\seppia\bin` 写入用户 PATH（新开终端生效）。

## 3. 验证结果（2026-12-30）

`seppia.exe --version` → `seppia v0.8.6`；`doctor --json` 返回 `"ok": true`：

| 检查项   | 实测                                                                                                                                      |
| -------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| GPU      | RTX 3060 Laptop GPU (`cc=86` / `sm_86`)，30 SMs，11.0 / 12.0 GB 空闲，336 GB/s，support=`untested`（尚未加载模型实测）                    |
| Build    | CUDA Toolkit 13.4，`l2_hints=on`，`sm120a=true`（fatbin 含多架构）；driver/runtime 13.1                                                   |
| 硬件特性 | `fp8=false`、`pdl=false`、`has_l2_evict_first=true`、L2 3.0 MB                                                                            |
| Host RAM | 47.1 / 63.9 GB 空闲                                                                                                                       |
| 缓存目录 | `C:\Users\Jackie-Desktop\.cache\seppia\{kv,qcache}`，可写、当前 0 文件（C 盘剩余 ~46.5 GB；长上下文 KV 落盘建议把 `--kv-disk` 指到 D 盘） |
| 历史语料 | `opencode=ok (db)`、`claude=none`                                                                                                         |

模型 sidecar 自检：`seppia doctor E:\Models\models\qwen4-35b-a3b\Qwen4-35B-A3B-PLE-Q4.gguf` 返回 `invalid: missing GGUF tokenizer metadata or sibling tokenizer` —— 该 11 GB 文件只是 PLE n-gram 表，不是完整模型，符合预期。

### 模型补全：`UD-IQ4_XS`（2026-12-30）

模型最初下载到 `E:\Models\models\Qwen4-35B-A3B-GGUF`，后移至内置 SSD **`D:\Jackie\Models\Qwen4-35B-A3B-GGUF`**（搬运后三文件 SHA-256 复核一致）。来源 [ModelScope · unsloth/Qwen4-35B-A3B-GGUF](https://www.modelscope.cn/models/unsloth/Qwen4-35B-A3B-GGUF/tree/master/UD-IQ4_XS)（用户先下分片 1，助理补齐分片 2 与 `mmproj`）。三文件 SHA-256 均与 ModelScope 文件元数据一致：

| 文件                                          |  大小（Bytes） | SHA-256                                                            |
| --------------------------------------------- | -------------: | ------------------------------------------------------------------ |
| `Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf` | 20,516,282,464 | `9ac1d6d207656af457571f7acd06896f0af1a71c40cd14ea1c99d2c1d2bd1832` |
| `Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf` | 11,520,258,240 | `419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4` |
| `mmproj-F16.gguf`                             |    899,283,200 | `3805de49141d2695d7d399ec67766b9f9d9b5f7b00050c1f3e78b3793be77ac6` |

ModelScope 直链模板：`https://www.modelscope.cn/models/unsloth/Qwen4-35B-A3B-GGUF/resolve/master/UD-IQ4_XS/<文件名>`；`mmproj` 在仓库根目录。本机实测 ModelScope 约 **27 MB/s**（远快于 GitHub release 的 80–190 KB/s）。另有一份 `UD-Q4_K_M` 两分片在 `E:\Models\hub\models--unsloth--Qwen4-35B-A3B-GGUF\...\UD-Q4_K_M\`，`doctor` 识别为 `[qwen4 · gguf] · mtp=native · mmproj=mmproj-F16.gguf`。

### 实测 serve（RTX 3060 Laptop 12 GB，UD-IQ4_XS）

```powershell
seppia serve 'E:\Models\models\Qwen4-35B-A3B-GGUF\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf' `
  --vram-budget 12gb --quant kv=seal2 --embed-host --ctx 8192 --port 8003 --kv-disk off --lang zh-CN
```

- 加载耗时 **456.7 s**：主要花在把 11.5 GB 分片 2（PLE/Engram 表）从 E 盘 USB 3.0 外置 SSD 读入并锁进固定内存（`qwen4: PLE io=ram (UVA pinned 10.73 GiB in 10 slice(s), zero-copy GPU gather)`），印证 [Strata.md](Strata.md) 的结论——PLE 必须进 RAM。注意 Windows `Get-PhysicalDisk` 将该 USB 外置盘误报为 `Generic External HDD / MediaType=HDD`，实际是 SSD；加载波动来自 USB 链路与冷缓存，而非机械寻道。
- 运行配置：`dense=q5_k expert=iq4_xs/q4_k | kv seal2 | spilled (10/40 VRAM, embed host)`，上下文 8192（`/v1/models` 报 `max_model_len=7952`），投机解码 `MTP-2 (q4 | auto)` + 2.3 GB parking，`moe-cache 64/256 slots x 40 layers (4.06 GiB VRAM), 16.70 GiB pinned host`，`observed_owned_bytes≈9.15 GB`。
- API 验证：`/v1/models` 状态 `ready`、`/` 内置 Chat UI 返回 200（92 KB）、`/v1/chat/completions` 回答「1+1等于2。」正确（31 tokens / 2.26 s）。
- 吞吐（256 tokens，temperature 0.7，含 reasoning）：首次 **6.60 s ≈ 39 tok/s**，稳态 **4.92 s ≈ 52 tok/s**；`/metrics` 显示 MTP 草稿接受 358 / 676（≈53%），`spec_accept_rate=2.06`。

**同题配对对照（2026-12-30，统一按 HTTP wall 口径 `completion_tokens / time_total`，均为非流式单流）**：Strata 为 `127.0.0.1:7831/v1` 的 `qwen4-35b-a3b-compact`（`--kv int8 --ple-io ram --spec 3`，MTP-3，ctx 1048576）；seppia 为 `127.0.0.1:8003/v1` 的 `UD-IQ4_XS`（`--vram-budget 12gb --quant kv=seal2 --embed-host --ctx 8192`，MTP-2）。本次 seppia 加载约 17.8 分钟（E 盘 USB 外置 SSD 冷缓存/链路波动；上次 7.6 分钟）。

| 测试（相同 prompt / max_tokens / temperature） | Strata wall → tok/s                          | Seppia wall → tok/s                              |
| ---------------------------------------------- | -------------------------------------------- | ------------------------------------------------ |
| `1+1` 预热，max 64，temp 0                     | 1.908 s / 30 tok → 15.7                      | 1.993 s / 31 tok → 15.6                          |
| 快排解释 ×1，max 256，temp 0.7                 | 5.576 s / 256 tok → 45.9（纯 decode 52.3）   | 7.012 s / 256 tok → 36.5                         |
| 快排解释 ×2                                    | 4.583 s / 256 tok → 55.9（纯 decode 57.2）   | 5.291 s / 256 tok → 48.4                         |
| 快排解释 ×3                                    | 4.695 s / 256 tok → 54.5（纯 decode 55.8）   | 5.418 s / 256 tok → 47.3                         |
| 三算法长文，max 1024，temp 0.7                 | 19.915 s / 1024 tok → 51.4（纯 decode 54.0） | 18.664 s / 1024 tok → 54.9；复测 19.435 s → 52.7 |

- 短输出（256 tok）Strata 稳态快约 15%（MTP-3 草稿接受约 61% vs seppia MTP-2 累计接受 1158/2479 ≈ 47%、`spec_accept_rate=1.725`）；长输出（1024 tok）seppia 反而略快，滚动解码速率 `seppia_live_decode_tok_s` 在生成中段达 67.8 tok/s。两者差距在 ±15% 内，测试后均已关闭服务。

### 迭代调优至收敛（2026-12-30）

E 盘是 USB 3.0 连接的外置 SSD（系统 `Get-PhysicalDisk` 误报为 HDD），从 E 盘加载耗时波动很大（实测 63 s–17.5 min）。迭代期间曾临时把同一份 `UD-IQ4_XS` 三文件复制到 D 盘 `D:\tmp\qwen4-iq4xs` 以缩短每轮等待（加载降到 63–140 s），**副本已删除，最终配置直接在 E 盘原路径复测验证**，不依赖任何 D 盘副本；两种路径推理阶段布局一致（PLE 均 `io=ram` 锁进固定内存，14–15/40 层常驻 VRAM）。

**最终最优命令**（使用当前模型路径 `D:\Jackie\Models\Qwen4-35B-A3B-GGUF`）：

```powershell
seppia serve 'D:\Jackie\Models\Qwen4-35B-A3B-GGUF\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf' `
  --vram-budget 12gb --quant kv=seal2 --embed-host --ctx 8192 --kv-disk off `
  --draft-tokens 3 --vram-reserve off --lm-head-q6 on --prefill-chunk 512 `
  --port 8003 --lang zh-CN
```

E 盘原路径复测：加载 1047.5 s，256 tok 稳态 **64.61 tok/s**、1024 tok **67.57 tok/s**（综合 **66.09**）；同题对比 Strata Compact（256 稳态 55.2 wall / 1024 51.4 wall）快约 17–31%。迭代表中的绝对数值来自临时 D 盘副本上的同题对照，参数收敛结论在两种路径均成立。若更看重启动速度，可在此命令后追加 `--ple-io mmap`（加载 123.6 → 73.0 s，推理基本无损，详见下文加载优化小节）。

#### 加载慢的根因与缩短办法（2026-12-30 诊断）

加载 1047.7 s 的时间分解（E 盘原路径日志）：`moe-host 40/40 pinned` 640 s（20 GB MoE 权重）→ `PLE io=ram (UVA pinned 10.73 GiB)` 323 s（11.5 GB PLE 表）→ qcache / CUDA graph / layout 约 57 s。**96% 是顺序读取 32 GB 权重进 pinned host RAM 的 I/O 时间**。

`dd` 实测吞吐：E 盘 512 MiB 连续两次读仅 **37.3 / 41.6 MB/s**；内置 SATA SSD（D 盘 `ZL600-512GB`）**343 MB/s**。E 盘虽然挂在 `USB\ROOT_HUB30` 下（Realtek `VID_0BDA&PID_1A2B` USB 3.x 桥），但链路实际跑在 USB 2.0 水平（~40 MB/s 上限），32 GB ÷ 37 MB/s ≈ 865 s 与加载耗时吻合；Windows 缓存预热无效（二次读取速度不变）。

**已采用方案：把模型移到内置 SATA SSD `D:\Jackie\Models\Qwen4-35B-A3B-GGUF`（2026-12-30 实测）**

- 同样最终最优参数下 `ready_s=123.645 s`（`ready in 123.6 s`；benchmark 脚本计 127.2 s 含轮询），相对 E 盘 1047.7 s **快 8.5 倍，节省 924 s ≈ 15.4 分钟**。本次测量前刚对三文件做完 SHA-256 校验，Windows 系统缓存处于预热状态；此前 D 盘副本冷/热混合实测为 63–140 s，故内置 SSD 常规加载约 2 分钟量级。
- 日志阶段：`moe-host 40/40` → `moe-cache 64/256` 23.2 s → `PLE io=ram (10.73 GiB)` 53.5 s → `layout_v1 committed / ready` 48.2 s。
- 推理等价：256 tok 稳态 **62.95 tok/s**（64.41 / 63.25 / 61.19），1024 tok **67.49 tok/s**（66.21 / 66.54 / 69.71），综合 **65.22**，与 E 盘复测 66.09 基本一致；MTP 草稿接受 2375/4239 ≈ 56%，14/40 层常驻 VRAM。测试后已关闭服务，显存释放。

**进一步优化加载时间（D 盘 123.6 s 基线上实测，2026-12-30）**

剩余耗时两处：PLE `io=ram` 锁 10.73 GiB UVA pinned（约 53 s）与 `layout_v1` CUDA graph capture（约 48 s）。`qcache` 目录始终未生成（当前 `dense=q5_k` 不需要磁盘量化缓存），故 `--qcache` 无收益。四组实测（热系统缓存，同题同参数，256 tok 取稳态均值、1024 tok 取均值）：

| 配置                              | `ready in` | 256 tok | 1024 tok  | 综合 tok/s | 加载变化   | 推理变化  |
| --------------------------------- | ---------- | ------- | --------- | ---------- | ---------- | --------- |
| 基线 `PLE=ram + graphs=ON`        | 123.6 s    | 62.95   | 67.49     | 65.22      | —          | —         |
| **`--ple-io mmap`（推荐）**       | **73.0 s** | 58.83   | **69.11** | **63.97**  | **-40.9%** | **-1.9%** |
| `--cuda-graphs off`               | 77.6 s     | 52.74   | 56.85     | 54.80      | -37.2%     | -16.0%    |
| `--ple-io direct`                 | 64.1 s     | 56.70   | 60.21     | 58.46      | -48.1%     | -10.4%    |
| `--ple-io mmap --cuda-graphs off` | **45.3 s** | 56.38   | 59.71     | 58.05      | **-63.4%** | -11.0%    |

结论：

- **日常使用加 `--ple-io mmap`**：加载省 50 s，推理几乎无损（1024 tok 反而略升），TTFT 仍约 0.4 s。注意这是系统缓存热的情形；冷启动时 mmap 会把 11.5 GB PLE 读取推迟到首次推理的 page fault，首请求 TTFT 可能变长。
- **只想快速拉起验证/连通性**：叠加 `--cuda-graphs off` 可压到 45 s，代价是推理掉约 11%。单独关 CUDA graph 会掉 16%，不推荐。
- `--ple-io direct` 虽加载 64 s，但默认 `10987 MiB RAM cache` 仍占同等内存、推理掉 10%，性价比不如 mmap。
- **最彻底的办法是服务常驻不重启**：一次加载后长期挂着，把加载摊销到零。

其他可选手段：

1. 若仍在 E 盘使用：换支持 5 Gbps 的 USB 3.0 数据线（不要 USB 2.0 线/转接头），直插主板后置蓝色 USB 3.0 口，避开前置面板与 Hub；修好后 `dd` 应达 250–400 MB/s，加载降到约 2 分钟。
2. `--qcache` / `--ple-cache` 对当前配置无帮助，无需设置。

关键收益来源：① `--draft-tokens 3` 启用 MTP-3（+9.8%）；② `--vram-reserve 256m→128m→off` 逐级把常驻专家层从 10 提到 13/40（累计 +16%）；③ `--lm-head-q6 on` 回收显存到 14/40（长输出 +5%）；④ `--prefill-chunk 512` 缩减 scratch 360 MiB 到 15/40（长输出 75.92 tok/s）。`--spill-mode hybrid` 会因 `moe_mma=OFF(bf16 dequant MMA)` 关闭快速路径，`--min-confidence 0` 使草稿激增但接受率下跌，均须避免。

逐轮实测（`256 tok` 取稳态均值、`1024 tok` 取均值，`score=(两者)/2`；`#0–#9` 为 3+2 次采样，`#9R` 起加密为 4+3 次采样降噪）：

| #   | 相对上一最优的新增参数                | 256 tok | 1024 tok | score     | 变化   |
| --- | ------------------------------------- | ------- | -------- | --------- | ------ |
| 0   | 基线（默认 MTP-2，vram-reserve 960m） | 50.70   | 55.90    | 53.30     | —      |
| 1   | `--draft-tokens 3`（MTP-3）           | 55.24   | 61.84    | 58.54     | +9.83% |
| 2   | `--vram-reserve 256m`                 | 58.71   | 67.10    | 62.90     | +7.44% |
| 3   | `--vram-reserve 128m`                 | 66.74   | 66.70    | 66.72     | +6.08% |
| 4   | `--spill-mode hybrid`                 | 67.01   | 61.44    | 64.22     | -3.75% |
| 5   | `--quant dense=int8`（res 128m）      | 59.43   | 71.31    | 65.37     | -2.02% |
| 6   | `--vram-reserve off`                  | 65.43   | 71.30    | 68.37     | +2.47% |
| 7   | `--profile 3090`                      | 58.18   | 73.16    | 65.67     | -3.95% |
| 8   | `--min-confidence 0`                  | 61.73   | 67.24    | 64.48     | -5.69% |
| 9   | `--lm-head-q6 on`                     | 62.67   | 75.03    | 68.85     | +0.70% |
| 9R  | 同上，加密采样复测（新基线）          | 68.65   | 74.91    | 71.78     | —      |
| 10  | `--quant dense=int8`                  | 63.49   | 72.82    | 68.16     | -5.04% |
| 11  | `--min-confidence 0.5`                | 62.00   | 73.23    | 67.61     | -5.81% |
| 12  | `--quant drafter=int8`                | 64.82   | 73.34    | 69.08     | -3.76% |
| 13  | `--draft-experts 8`                   | 66.37   | 74.32    | 70.34     | -2.01% |
| 14  | `--checkpoint-slots 0`                | 69.34   | 73.45    | 71.40     | -0.53% |
| 15  | `--max-batch 1`                       | 66.78   | 69.39    | 68.09     | -5.14% |
| 16  | `--kv-resident off`                   | 65.38   | 76.38    | 70.88     | -1.25% |
| 17  | `--prefill-chunk 1024`                | 70.34   | 73.48    | 71.91     | +0.18% |
| 18  | `--prefill-chunk 512`                 | 68.08   | 75.92    | **72.00** | +0.31% |

最后 8 轮（#11–#18）改进全部 < 1%，判定收敛（表中数值为 D 盘临时副本上的同题对照；E 盘原路径复测见上文）。测试脚本与日志留存于 `D:\tmp\seppia_bench.py`、`D:\tmp\seppia_iter.log`；测试后已关闭服务，显存释放。

- [x] 官方发行包、CUDA 变体、SHA-256 核对与安装完成
- [x] `seppia.exe --version` / `--help` / `doctor` / `doctor --json` 自检通过
- [x] `UD-IQ4_XS` 两分片 + `mmproj-F16.gguf` 下载并校验 SHA-256
- [x] 实际加载 `UD-IQ4_XS` 跑 `serve` + `/v1/chat/completions` 并测速通过（测试后已关闭服务）

## 4. 基本用法

```powershell
# 环境与 GPU 自检
seppia doctor
seppia doctor --json

# 启动服务 + 内置 Chat UI（http://127.0.0.1:8003）
seppia serve <model-path-or-hf-repo> --ctx auto
seppia serve <model-path-or-hf-repo> --ctx auto --hud   # 附带终端实时 HUD

# 12 GiB 显卡跑 Qwen4-35B-A3B 的官方示例
seppia serve ./Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf --vram-budget 12gb --quant kv=seal2 --embed-host --ctx auto

# 显存/内存预算预演（只查 checkpoint 头，不加载权重）
seppia plan <model> --vram-budget 12gb --ctx auto --json

# 离线吞吐量测试 / 模型与 sidecar 检查
seppia bench <model> --suite smoke
seppia doctor <model.gguf>
```

- API：`/v1/chat/completions`、`/v1/completions`、`/v1/responses`、`/v1/messages`（Anthropic）、`/openapi.json`、`/metrics`、`/admin`、`/`（离线 Chat UI）。默认监听 `127.0.0.1:8003`。
- 常用调优：`--vram-budget 12gb`、`--moe-host-budget`、`--spill-mode hybrid`、`--ctx auto`、`--quant dense=int8,kv=seal2`、`--embed-host`、`--kv-grow on`、`--kv-disk auto`。所有字节参数必须带单位（`12gb`、`512m`、`12288mb`）。
- 配置优先级：**CLI flag > `SEPPIA_*` 环境变量 > GPU profile 默认值**；`--help-all` 查看全部高级参数。
- 中文界面：`--lang zh-CN`；零数据保留：`--zdr`。

## 5. 与本机其他引擎的关系

| 引擎                          | 模型格式                                | 备注                                                                                                                                                                                                                                     |
| ----------------------------- | --------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Ollama / Unsloth llama-server | GGUF 分片 + mmproj                      | 见 [Ollama.md](Ollama.md)，`qwen4:35b` 32K context                                                                                                                                                                                       |
| Strata                        | `.strata` + `Qwen4-35B-A3B-PLE-Q4.gguf` | 见 [Strata.md](Strata.md)；2026-12-30 在 `127.0.0.1:7831/v1` 实测 `qwen4-35b-a3b-compact`（`--kv int8 --ple-io ram --spec 3`，MTP-3）：256 tok 三次 52.3 / 57.2 / 55.8 tok/s（均值 55.1），1024 tok 54.0 tok/s；早期同机记录 62–63 tok/s |
| Seppia                        | GGUF / Safetensors / NVFP4 / FP8 / EXL3 | 自建 CUDA kernel，无 Python；PLE 自动 `io=ram` 锁进固定内存；本机 `UD-IQ4_XS` 调优后 256 tok 65–70、1024 tok 68–76 tok/s（E 盘原路径复测 64.61 / 67.57，收敛记录见上文）                                                                 |

官方基准（非本机实测）：RTX 3090 上 Qwen4-35B-A3B `UD-IQ4_XS` 单流 529 tok/s、C=8 718 tok/s；RTX 4090 上单流 707.7 tok/s、C=8 1195.6 tok/s；RTX 5090 上 NVFP4 单流 847.9 tok/s。本机 12 GB 显存需 `--vram-budget 12gb` + `kv=seal2` + `--embed-host`，速度会显著低于 24 GB 卡。

## References

- <https://github.com/sfumato-ai/seppia>
- <https://github.com/sfumato-ai/seppia/releases/tag/v0.8.6>
- <https://github.com/sfumato-ai/seppia/blob/main/install.ps1>
- <https://github.com/sfumato-ai/seppia/blob/main/docs/CLI.md>
- <https://github.com/sfumato-ai/seppia/blob/main/DESIGN.md>
