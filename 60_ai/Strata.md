# Strata

Strata 本地跑 Qwen4-35B-A3B 的推理提速经验。核心结论：**先查引擎日志找真实瓶颈，别急着调显存和投机解码参数**；本机瓶颈是外接机械硬盘上的 PLE n-gram 表随机读取，把 `--ple-io` 从 `direct` 改成 `ram` 后 decode 从 **7.7 tok/s 提到 62–63 tok/s（约 8×）**，长提示 prefill 从 36 tok/s 提到 **1001 tok/s（约 28×）**。

## 1. 环境与基线

| 项目         | 配置                                                                                                 |
| ------------ | ---------------------------------------------------------------------------------------------------- |
| 系统         | Windows，64 GB RAM                                                                                   |
| GPU          | RTX 3060 Laptop 12 GB（CUDA 13 引擎）                                                                |
| CPU          | Xeon E5-2686 v4                                                                                      |
| 模型盘       | `E:\Models\...`，**USB 外接机械硬盘**；内置 SSD 为 `D:`                                              |
| 应用         | Strata v0.2.44，引擎 `0.1.94-windows-x86_64-cuda-cuda13/strata.exe`                                  |
| 模型         | `Qwen4-35B-A3B` Compact（`arch: qwen4exp_q4_lite`，主路由 `MAIN_RUN_ARGS` 基线含 `--ple-io direct`） |
| 配置文件     | `C:\Users\Jackie-Desktop\AppData\Local\Strata\install\strata-qwen4-35b-a3b-compact.json`             |
| 默认 UI 设置 | Compact / 8K / Full performance / MTP / Loop Off / int8 KV / Read pictures On                        |

原始性能：400 tokens 生成约 **7.0–7.7 tok/s**，prefill 约 **33–36 tok/s**。UI 里那 6 项设置其实已经基本最优，调它们收益极小。

## 2. 找根因：日志里的 I/O 警告

引擎日志 `C:\Users\Jackie-Desktop\AppData\Local\Strata\install\strata-qwen4-35b-a3b-compact.log` 中有明确告警：

> `--ple-io direct measures slow here (90 rows/s, about 0 MB/s of random 4 KiB reads)`

Qwen4-35B-A3B 有一个约 **11 GB 的 PLE n-gram 表**（`Qwen4-35B-A3B-PLE-Q4.gguf`），`direct` 模式下每生成一个 token 都要随机读约 16 行；在 USB 机械盘上 90 行/秒 ≈ **130 ms/token**，正好对上 7.7 tok/s。也就是说，GPU 和 CPU 都不是瓶颈，token 关键路径被机械盘随机 I/O 堵死了。

磁盘与显存排查要点：

- `Get-Partition` / `Get-Disk` 查盘符对应的物理盘，确认 `E:` 是外接机械盘。
- `nvidia-smi --query-gpu=...` 看显存占用、PCIe 链路、功耗墙；`tasklist` / `Get-Process` 排除其他占显存进程。
- 稳态时右侧显示 `0.8 GB free of 12 GB / 28.9 GB free of 63.9 GB` 属健康：专家缓存填满显存、模型常驻内存，没有掉到 SSD 读权重。

## 3. 最终优化配置

备份：`strata-qwen4-35b-a3b-compact.json.opt-backup-20261228`（同目录）。

| 项目                                                       | 原值     | 改为                                        | 作用                                                                 |
| ---------------------------------------------------------- | -------- | ------------------------------------------- | -------------------------------------------------------------------- |
| `--ple-io`                                                 | `direct` | **`ram`**（同时写进 `args` 和 `user_args`） | 11 GB PLE 表一次载入并锁进内存，消除每 token 随机读盘；主要提速来源  |
| `--vision` + `vision` 段                                   | 开启     | **移除**                                    | 省约 192 MiB 显存 ≈ 170 个专家槽，不再启动视觉编码器；纯文本场景适用 |
| `env.STRATA_ROUTE_PRIOR`                                   | 未设     | **`1.5`**                                   | 路由偏向已驻留显存的专家，提高命中率（12 GB 卡专用提速开关）         |
| `env.STRATA_ROUTE_TAIL_SKIP`                               | `0`      | **`7`**                                     | 跳过权重最低的部分专家，减少 PCIe/CPU 读取                           |
| `env.STRATA_PREFILL_CPU_SHARE`                             | `auto`   | 保持 `auto`                                 | —                                                                    |
| Compact / 8K / Full performance / MTP / int8 KV / Loop Off | —        | **保持不变**                                | 已是该硬件最优档位                                                   |

关键 JSON 片段：

```json
{
  "args": ["...", "--ple-io", "ram"],
  "user_args": ["--ple-io", "ram"],
  "env": {
    "STRATA_PREFILL_CPU_SHARE": "auto",
    "STRATA_ROUTE_PRIOR": "1.5",
    "STRATA_ROUTE_TAIL_SKIP": "7"
  }
}
```

`--ple-io` 可选值：`direct`（默认，慢盘灾难）、`ram`（整表锁内存，本机最优）、`mmap`、`anon`。也可以写环境变量 `STRATA_Q4_PLE_IO=ram`，但那是研究性质的 CLI 钩子，建议用官方 `--ple-io ram`。

## 4. 实测 A/B（400 tokens，temperature 0.7，同一提示词）

| 配置                                 | Decode                       | Prefill                                        |
| ------------------------------------ | ---------------------------- | ---------------------------------------------- |
| 原配置（`--ple-io direct`）          | **7.7 tok/s**                | 36 tok/s                                       |
| 仅 `--ple-io ram`                    | 52.7 tok/s                   | 60 tok/s                                       |
| **+ 路由提速 env（最终）**           | **62–63.4 tok/s（约 8.2×）** | 长提示 3544 tokens 达 **1001 tok/s（约 28×）** |
| 手动 pin `--spec 2 --spec-min-p 0.5` | 46.2 tok/s                   | —                                              |
| 手动 pin `--spec 4`                  | 60.4 tok/s                   | —                                              |

结论：默认 MTP `--spec 3 --spec-long-ctx 3072` 最快，不要手 pin spec 2 或 4。

## 5. 配置优先级：UI 专家设置 vs 手写 JSON

**UI「专家设置」和我改的 JSON 是同一份文件的两个编辑入口，不打架。** 启动时优先级从高到低：

1. `user_args`（手改参数覆盖 `args` 中同名 flag）——**最高**
2. `env` 中的 `STRATA_` 变量——高于引擎默认
3. UI 生成的 `args` / UI 字段（上下文、显存档位、Drafting、思考强度等）

三字段分工（`strata_control/user_args.py`）：

- `args`：真正传给引擎的完整参数列表，UI 改设置会重写它。
- `args_written`：上次由程序/安装器写出的 `args` 快照，纯比对基准线，不决定引擎行为。
- `user_args`：手改参数；每次写配置先 `capture()` 从当前文件捞出手改项，再合并写回，不会被清空；`stamp()` 把 `args_written` 前移。

`args` 与 `args_written` 做 diff 的意义：分得清「你手改的」和「程序自己生成的」。所以 UI 改上下文/显存/草稿不会抹掉 `--ple-io ram`；反过来，在 `args` 里手动删掉某参数也不会「复活」。另外 `state_epoch.untouched()` 用 `args == args_written` 判断升级时能否安全刷新默认参数。

**副作用**：`STRATA_ROUTE_PRIOR` / `STRATA_ROUTE_TAIL_SKIP` 属于官方「略改输出」的提速开关，长 Agent 会话可能轻微重复。若只要原样质量，删掉这两个 env 即可，仍有 ~53 tok/s 的主要提速。

## 6. UI 里怎么设 `--ple-io`

没有独立下拉框，走「专家设置」的 JSON 入口：

1. 「模型」页面选中 `Qwen4-35B-A3B` Compact → 右上角「专家模式 / Expert mode」→「专家设置 / Expert settings」
2. 「原生引擎设置」切到 **JSON** 标签，在 `args` 数组里加两项（或同页「设置文件 → 打开设置文件」直接编辑 `strata-qwen4-35b-a3b-compact.json`）
3. 保存后**卸载并重新加载模型**才生效

格式必须拆成两个独立字符串：

```json
"--ple-io", "ram"
```

写成 `"--ple-io ram"` 或 `"--ple-io=ram"` 会被 UI 校验拒绝。UI 的校验报错里恰好拿 `["--ple-io", "mmap"]` 当正确范例。

## 7. 为什么 `--spec 3` 不在 JSON 里

JSON 的 `args` 里看到的 `"--spec", "2"` 和 `"qwen4_mtp_spec": 2` **都不是最终生效值**。启动链：

1. `serve/qwen4_kind.py:430` 先用 `_without(args, ("--spec", "--spec-long-ctx", "--spec-min-p"))` 剥掉旧的 spec。
2. `qwen4_kind.py:435-438`：`qwen4_mtp_spec == 2` 且是主路由时置空，注释明确说这是 setup 给所有主路由配置写的旧默认值，交给主路由自己的深度规则决定。
3. `strata_control/qwen4_family.py:2320`：`MAIN_SPEC_DEEP = {"cuda": ("3", "3072"), "hip": ("3", None), "hip-wmma": ("4", None)}`；引擎清单 `engine-component.json` 的 `"features"` 声明 `strata_spec_long_ctx`，于是 `main_spec_deep_backend("cuda")` 返回 `"cuda"`。
4. `qwen4_family.py:3570-3574` 的 `mtp_engine_args()` 拼出 `--mtp <rt> --spec 3 --spec-long-ctx 3072`（短提示 3 个草稿位，超过 3072 token 降为 1 个）。同批 `--lookup-max-t 12` 来自 `serve/kqp_default.py`。

**唯一能 pin 住 spec 的地方是 `user_args`**（`qwen4_kind.py:440-443` 只从 `user_args.capture(cfg)` 读 `--spec K`）。改 `args` 或 `qwen4_mtp_spec` 都无效。

## 8. 代价、取舍与后续

- **启动变慢**：`--ple-io ram` 首次加载要从 E 盘把 11 GB 表读进内存并锁定，约 **3–5 分钟**；常驻约 11 GB 表 + ~7 GB 专家页锁池，64 GB 内存足够。
- **进一步缩短启动**：把 `E:\Models\models\qwen4-35b-a3b` 整体复制到内置 SSD（约 28 GB），启动可降到约 30 秒；稳态速度影响不大（表已在 RAM）。
- **日常提速习惯**：模型运行时关掉其他占显存的程序；NVIDIA 控制面板把引擎的 `CUDA - Sysmem Fallback Policy` 设为 `Prefer No Sysmem Fallback`；并发保持 1；纯文字时关掉 Read pictures；少用 `presence_penalty` / `frequency_penalty` / `repetition_penalty`（会让 MTP 草稿更容易被拒，慢 1–11%）；中文别开 `--draft-vocab en`。
- **关闭手动启动的服务**：停掉 `serve/server.py` 与 `strata.exe` 后端口 8080 不再监听，显存从 11,272 MiB 回落到 1,097 MiB；配置文件不动，之后直接用 UI 加载即可。
- **可复用的排查顺序**：① 看引擎日志里的 `ple-io` / `slow` / `rows/s` 警告 → ② 确认模型文件所在物理盘类型 → ③ 先解 I/O 瓶颈再调路由/投机解码 → ④ 每次只改一个变量并做同提示词 A/B 测速 → ⑤ 手改项放 `user_args` 防 UI 覆盖。

## 9. 在 VS Code 里当可用模型（Custom Endpoint）

桌面版加载模型后，本机有两个 OpenAI 兼容端点都提供 `/v1`（不是 `strata.exe` 的端口，那是引擎私有端口，直接访问返回 `{"error":"not allowed"}`）：

| 端点                        | 进程 / 来源                                                                                                                                                                                                                           | 鉴权用哪个 key                                                             |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| `http://127.0.0.1:7831/v1`  | 桌面应用宿主 `host/server/index.mjs`（Node，Electron 后端）；端口在 Settings → General → **App port** 固定，存于 `%LOCALAPPDATA%\Strata\shell-prefs.json` 的 `port`（当前 `7831`；未固定时默认 `47831`，被占回落，改后需重启 Strata） | `~\.strata\data\state.json` 的 `serving.apiKey`，改 key 立即生效           |
| `http://127.0.0.1:18500/v1` | 实例的模型服务 `serve.server`（Python），端口见实例文件 `port`                                                                                                                                                                        | `native-instances/<uuid>.json` 的 `api_key`，加载时写入，改 key 需重载模型 |

7831 的宿主收到 `/v1/*` 后经 `nativeGateway` 转发到已加载实例（按 `api_model`/alias 解析，单模型时任意 model 名也接受），所以两者都能给 VS Code 用、用同一个 key。**推荐用 7831**：端口已固定，改 key 不用重载模型。

| 项       | 值 / 来源                                                                      |
| -------- | ------------------------------------------------------------------------------ |
| Base URL | `http://127.0.0.1:7831/v1`（或实例端口的 `http://127.0.0.1:18500/v1`）         |
| Model ID | `qwen4-35b-a3b-compact`（同一实例的 `apiModelId`，可用 `GET /v1/models` 确认） |
| API Key  | `state.json` 的 `serving.apiKey`（已 Set key 时），否则看实例文件的 `api_key`  |

实例文件：`C:\Users\Jackie-Desktop\.strata\data\native-instances\<实例 id>.json`（按 `LastWriteTime` 取最新的那个）。

- 桌面 UI 的 Serving 页面只认 `~\.strata\data\state.json` 里的 `serving.apiKey`；该值为 `null` 时页面显示「没有设置 key」，7831 网关也就不验 key，而 `serve.server` 实际校验实例文件里的 `api_key`，不带它请求 `/v1/models` 会 401。
- `api_key` 首次加载随机生成并写回实例文件，重启沿用；若在 Serving 页面「Set key」生成 `sk-strata-...`，下次加载模型会以它为准，且 7831 立即接受新 key。
- 实例端口默认 `18500`（`freePort` 从此起找空闲，被占会顺延 +1…+20），可在 Settings → General → **Model server port** 固定；固定后也要重读实例文件确认实际端口。

VS Code（1.151 / copilot-chat 0.79）添加步骤，走 BYOK 的 **Custom Endpoint** 提供方：

1. Chat 视图模型选择器 → **Manage Models...**（或命令面板 `Chat: Manage Language Models`，命令 id `workbench.action.chat.manage`）。
2. 标题栏的 **Add Models** 下拉 → **Custom Endpoint**。
3. 依次填写：**Group Name**（如 `Strata`）→ **apiKey**（粘贴实例文件里的 `api_key`）→ **apiType** 选 **Chat Completions**。
4. VS Code 随即打开 `%APPDATA%\Code\User\chatLanguageModels.json` 并插入 `models` 片段，把它补成下面这样（或之后在分组行的 `…` 菜单里用 **Add Model** 再开一次片段）：

```json
"models": [
  {
    "id": "qwen4-35b-a3b-compact",
    "name": "Qwen4-35B-A3B (Strata)",
    "url": "http://127.0.0.1:7831/v1",
    "toolCalling": true,
    "vision": true,
    "contextWindow": 1048576,
    "maxOutputTokens": 65536,
    "thinking": true
  }
]
```

5. 保存该文件（VS Code 监听文件并重载模型列表），模型即出现在模型选择器的 **Custom Endpoint → Strata** 分组下。

要点：

- `chatLanguageModels.json` 里的 `apiKey` 只是 `${input:chat.lm.secret.<id>}` 引用，真值在 VS Code Secret Storage，不能手写到 JSON；所以第 3 步必须走 UI。
- `url` 写到 `/v1` 即可，Copilot 会自动补成 `/v1/chat/completions`；带 `/responses` 或 `/messages` 则走对应 API。
- 本机实测该端点：`/v1/chat/completions` 支持 `stream`、`reasoning_content` 和 OpenAI 格式的 `tools` / `tool_calls`（`toolCalling: true` 有效）；`/v1/models` 报告 `context_length: 1048576`、`images: true`，与引擎的 `--max-context` 和 `--vision` 一致。日志里 Qwen4 的 thinking 预算是 49152、上限 65536，所以 `maxOutputTokens` 取 65536。

### key 是否持久、开机自动加载

**不设 key 时不持久；Set key 之后就持久。** 每次加载模型时 key 按 `native-control.mjs` 的顺序取：`state.json` 的 `serving.apiKey` → 模型记录文件（`strata-qwen4-35b-a3b-compact.json`，里面没有 `api_key`）→ 都没有就 `randomBytes(32)` 现生成一个，写进新的 `native-instances/<uuid>.json`。`native-host.json` 里 `autoLoadLastModel: true` 已开启自动加载，但 `--ple-io ram` 加载需约 3–5 分钟，ready 之后 VS Code 才能连上。

现在已在 Strata 桌面 → Serving → API key 点了 **Set key**（`state.json` 里 `serving.apiKey` 为 `sk-strata-...`，加载后实例文件的 `api_key` 也同步一致），这个 key 重启后继续有效。配 VS Code 时用 7831 网关：它只认 `state.json` 的 key，以后在 Serving 页改 key 立即生效、不用重载模型；若用 18500 实例端口，改 key 后要**重载模型一次**（运行中的 `serve.server` 用的还是加载时写进实例文件的旧 key）。

端口固定：**App port**（`shell-prefs.json` `port: 7831`，改后需重启 Strata）；模型服务端口 **Model server port**（`native-host.json` `modelPort: 18500`，被占会顺延 +1…+20）。两处都固定后，开机自动加载完 `http://127.0.0.1:7831/v1` + key 即可长期直接使用。

若以后没设 key，开机后从最新实例文件读 `port` 和 `api_key`，在 VS Code Manage Models 的分组菜单里 **Update API Key**（端口变了才需改 URL）：

```powershell
$i = Get-ChildItem "$env:USERPROFILE\.strata\data\native-instances\*.json" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
$j = Get-Content $i.FullName -Raw | ConvertFrom-Json
"http://127.0.0.1:$($j.port)/v1   $($j.api_key)"
```

## 10. UD-IQ4_XS / 1M 上下文 / 保留 vision 下的 Strata 再优化与引擎对比（2026-12-30/31）

对象变为 `%LOCALAPPDATA%\Strata\install\strata-qwen4-35b-a3b-ud-iq4_xs.json`（引擎 `0.1.97-windows-x86_64-cuda-cuda13/strata.exe`，`--max-context 1048576 --kv int8 --vision --spec 2 --kv-resident 16384`；无 MTP 权重文件，`drafter=lookup`）。用 6 条固定中英提示 ×2 轮、`temperature=0`、`enable_thinking=false`、`max_tokens=256`，取引擎日志纯 decode tok/s，ABBA 配对收敛：

- **最终采纳**：`user_args`/`args` 的 `--vram-reserve-mib` 由 `512` 改为 **`128`**，并在 `env` 增加 **`STRATA_ADAPT_LAG=0`、`STRATA_ADAPT_FETCH=0`**；ABBA 均值 **66.62 vs 同期基线 64.55 tok/s（+3.2%）**。周边 `vram 0/256` 与其差 <1.5%，判定收敛。
- 机制：`512` 档运行时仅剩 ~636–663 MiB 空闲显存，低于 WDDM 960 MiB 安全线触发分页（PCIe 12.2→11.6 GB/s、过 PCIe 专家读取 0.5%→1.8%）；`128` 档反而保有 ~876–933 MiB 空闲显存，关闭 ADAPT 预取再省开销。代价：`STRATA_ADAPT_FETCH=0` 不再逐 bit 一致（与本文 §3 的 `STRATA_ROUTE_PRIOR/TAIL_SKIP` 同属轻微改变输出的提速开关）。备份：`strata-qwen4-35b-a3b-ud-iq4_xs.json.opt-backup-20261230-ud`。
- **旧 Compact 的提速开关在新引擎上无效**：`STRATA_ROUTE_PRIOR=1.5` 52.47、`STRATA_ROUTE_TAIL_SKIP=7` 53.82、两者 53.81，均低于基线；`--spec 3` 52.06、`--lookup-max-t 0` 53.51、`STRATA_KQP_PARALLEL=0` 52.11、`--prefill 2048` 53.26 也均为负收益。
- **同数据双引擎对比**：Seppia（`--vision dynamic --moe-host-budget 16gb` 等 1M 最优档）3 次均值 **64.31 tok/s**（63.80 / 65.20 / 63.92，加载 28–101 s），优化后 Strata 3 次均值 **55.22 tok/s**（54.66 / 56.27 / 54.74，加载 142–174 s），**Seppia 快约 16.5% 且稳定、启动快 3–6×**。Strata 仅在 PCIe 快档能达 66–67 tok/s，与 Seppia 接近但会掉到慢档。因此登录自启选择 **Seppia 引擎**（`model_service.py` 默认 `engine=seppia`）。逐轮数据：`60_ai/ai_test/Model_Server/README.md` §7 与 `D:\tmp\strata_bench\results.json`。
