# Strala

Strata 本地跑 Qwen4-35B-A3B 的推理提速经验。核心结论：**先查引擎日志找真实瓶颈，别急着调显存和投机解码参数**；本机瓶颈是外接机械硬盘上的 PLE n-gram 表随机读取，把 `--ple-io` 从 `direct` 改成 `ram` 后 decode 从 **7.7 tok/s 提到 62–63 tok/s（约 8×）**，长提示 prefill 从 36 tok/s 提到 **1001 tok/s（约 28×）**。

## 1. 环境与基线

| 项目 | 配置 |
|---|---|
| 系统 | Windows，64 GB RAM |
| GPU | RTX 3060 Laptop 12 GB（CUDA 13 引擎） |
| CPU | Xeon E5-2686 v4 |
| 模型盘 | `E:\Models\...`，**USB 外接机械硬盘**；内置 SSD 为 `D:` |
| 应用 | Strata v0.2.44，引擎 `0.1.94-windows-x86_64-cuda-cuda13/strata.exe` |
| 模型 | `Qwen4-35B-A3B` Compact（`arch: qwen4exp_q4_lite`，主路由 `MAIN_RUN_ARGS` 基线含 `--ple-io direct`） |
| 配置文件 | `C:\Users\Jackie-Desktop\AppData\Local\Strata\install\strata-qwen4-35b-a3b-compact.json` |
| 默认 UI 设置 | Compact / 8K / Full performance / MTP / Loop Off / int8 KV / Read pictures On |

原始性能：400 tokens 生成约 **7.0–7.7 tok/s**，prefill 约 **33–36 tok/s**。UI 里那 6 项设置其实已经基本最优，调它们收益极小。

## 2. 找根因：日志里的 I/O 警告

引擎日志 `C:\Users\Jackie-Desktop\AppData\Local\Strata\install\strata-qwen4-35b-a3b-compact.log` 中有明确告警：

> `--ple-io direct measures slow here (90 rows/s, about 0 MB/s of random 4 KiB reads)`

Qwen4-35B-A3B 有一个约 **11 GB 的 PLE n-gram 表**（`Qwen4-35B-A3B-PLE-Q4.gguf`），`direct` 模式下每生成一个 token 都要随机读约 16 行；在 USB 机械盘上 90 行/秒 ≈ **130 ms/token**，正好对上 7.7 tok/s。也就是说，GPU 和 CPU 都不是瓶颈，token 关键路径被机械盘随机 I/O 堵死了。

磁盘与显存排查要点：

* `Get-Partition` / `Get-Disk` 查盘符对应的物理盘，确认 `E:` 是外接机械盘。
* `nvidia-smi --query-gpu=...` 看显存占用、PCIe 链路、功耗墙；`tasklist` / `Get-Process` 排除其他占显存进程。
* 稳态时右侧显示 `0.8 GB free of 12 GB / 28.9 GB free of 63.9 GB` 属健康：专家缓存填满显存、模型常驻内存，没有掉到 SSD 读权重。

## 3. 最终优化配置

备份：`strata-qwen4-35b-a3b-compact.json.opt-backup-20261228`（同目录）。

| 项目 | 原值 | 改为 | 作用 |
|---|---|---|---|
| `--ple-io` | `direct` | **`ram`**（同时写进 `args` 和 `user_args`） | 11 GB PLE 表一次载入并锁进内存，消除每 token 随机读盘；主要提速来源 |
| `--vision` + `vision` 段 | 开启 | **移除** | 省约 192 MiB 显存 ≈ 170 个专家槽，不再启动视觉编码器；纯文本场景适用 |
| `env.STRATA_ROUTE_PRIOR` | 未设 | **`1.5`** | 路由偏向已驻留显存的专家，提高命中率（12 GB 卡专用提速开关） |
| `env.STRATA_ROUTE_TAIL_SKIP` | `0` | **`7`** | 跳过权重最低的部分专家，减少 PCIe/CPU 读取 |
| `env.STRATA_PREFILL_CPU_SHARE` | `auto` | 保持 `auto` | — |
| Compact / 8K / Full performance / MTP / int8 KV / Loop Off | — | **保持不变** | 已是该硬件最优档位 |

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

| 配置 | Decode | Prefill |
|---|---|---|
| 原配置（`--ple-io direct`） | **7.7 tok/s** | 36 tok/s |
| 仅 `--ple-io ram` | 52.7 tok/s | 60 tok/s |
| **+ 路由提速 env（最终）** | **62–63.4 tok/s（约 8.2×）** | 长提示 3544 tokens 达 **1001 tok/s（约 28×）** |
| 手动 pin `--spec 2 --spec-min-p 0.5` | 46.2 tok/s | — |
| 手动 pin `--spec 4` | 60.4 tok/s | — |

结论：默认 MTP `--spec 3 --spec-long-ctx 3072` 最快，不要手 pin spec 2 或 4。

## 5. 配置优先级：UI 专家设置 vs 手写 JSON

**UI「专家设置」和我改的 JSON 是同一份文件的两个编辑入口，不打架。** 启动时优先级从高到低：

1. `user_args`（手改参数覆盖 `args` 中同名 flag）——**最高**
2. `env` 中的 `STRATA_` 变量——高于引擎默认
3. UI 生成的 `args` / UI 字段（上下文、显存档位、Drafting、思考强度等）

三字段分工（`strata_control/user_args.py`）：

* `args`：真正传给引擎的完整参数列表，UI 改设置会重写它。
* `args_written`：上次由程序/安装器写出的 `args` 快照，纯比对基准线，不决定引擎行为。
* `user_args`：手改参数；每次写配置先 `capture()` 从当前文件捞出手改项，再合并写回，不会被清空；`stamp()` 把 `args_written` 前移。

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

* **启动变慢**：`--ple-io ram` 首次加载要从 E 盘把 11 GB 表读进内存并锁定，约 **3–5 分钟**；常驻约 11 GB 表 + ~7 GB 专家页锁池，64 GB 内存足够。
* **进一步缩短启动**：把 `E:\Models\models\qwen4-35b-a3b` 整体复制到内置 SSD（约 28 GB），启动可降到约 30 秒；稳态速度影响不大（表已在 RAM）。
* **日常提速习惯**：模型运行时关掉其他占显存的程序；NVIDIA 控制面板把引擎的 `CUDA - Sysmem Fallback Policy` 设为 `Prefer No Sysmem Fallback`；并发保持 1；纯文字时关掉 Read pictures；少用 `presence_penalty` / `frequency_penalty` / `repetition_penalty`（会让 MTP 草稿更容易被拒，慢 1–11%）；中文别开 `--draft-vocab en`。
* **关闭手动启动的服务**：停掉 `serve/server.py` 与 `strata.exe` 后端口 8080 不再监听，显存从 11,272 MiB 回落到 1,097 MiB；配置文件不动，之后直接用 UI 加载即可。
* **可复用的排查顺序**：① 看引擎日志里的 `ple-io` / `slow` / `rows/s` 警告 → ② 确认模型文件所在物理盘类型 → ③ 先解 I/O 瓶颈再调路由/投机解码 → ④ 每次只改一个变量并做同提示词 A/B 测速 → ⑤ 手改项放 `user_args` 防 UI 覆盖。
