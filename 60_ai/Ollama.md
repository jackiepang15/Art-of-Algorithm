# Ollama

## modelscope

```bash
pip install modelscope
modelscope download --model Qwen/Qwen3.6-35B-A3B --local_dir ./Qwen3.6-35B-A3B
```

## ollama

### Qwen4-35B-A3B 导入

直接 `ollama pull modelscope.cn/unsloth/Qwen4-35B-A3B-GGUF` 会拉错模型、无法加载：

* ModelScope 的 `latest` / `q4_k_m` 等 tag 指向 `MTP/dflash-Qwen4-35B-A3B-Q4_K_M.gguf`（dflash 投机解码草稿，0.22GB），不能独立加载，报错 `dflash requires ctx_other to be set`。
* 该仓库的主模型是分片 GGUF（`UD-Q*` 目录下 2 个分片，第二个分片是 11.5GB 的 engram 表），ModelScope registry 没有主模型可用的 tag。

正确做法：手动下载分片和 `mmproj`，再用 `ollama create` 导入（Ollama ≥ 0.35 支持分片 GGUF）。以 `UD-Q4_K_M`（约 35.2GB）为例：

```powershell
# D:\Jackie\Art\Models\qwen4
curl.exe -L -C - -o Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf https://modelscope.cn/models/unsloth/Qwen4-35B-A3B-GGUF/resolve/master/UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf
curl.exe -L -C - -o Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf https://modelscope.cn/models/unsloth/Qwen4-35B-A3B-GGUF/resolve/master/UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf
curl.exe -L -C - -o mmproj-F16.gguf https://modelscope.cn/models/unsloth/Qwen4-35B-A3B-GGUF/resolve/master/mmproj-F16.gguf

ollama create qwen4:35b -f Modelfile
```

`Modelfile`：

```dockerfile
FROM ./Qwen4-35B-A3B-UD-Q4_K_M-*.gguf
FROM ./mmproj-F16.gguf

SYSTEM """Use web_search or web_fetch only when the user explicitly asks you to search the web, supplies a URL to fetch, or asks about live/real-time external information you cannot know (news, weather, prices, recent events). For greetings, self-introductions, general knowledge, explanations, math, coding, writing, and conversation about yourself, answer directly without calling any tool. Never call web_search or web_fetch just to look up facts about yourself, Qwen, Alibaba, or definitions you already know."""

PARAMETER num_ctx 32768
PARAMETER temperature 1.0
PARAMETER top_p 0.95
PARAMETER top_k 20
PARAMETER min_p 0.0
PARAMETER draft_num_predict 2
```

`draft_num_predict 2` 配合内置 MTP 头可启用两步 speculative decoding。Engram 的 lazy read 由本机 Ollama llama-server 自动识别；若需手动控制张量放置或 lazy 参数，可改用 Unsloth 自带的 llama-server：

```powershell
& "D:\Jackie\Art\Models\qwen4\run-qwen4.ps1"
```

该脚本从 Ollama blob 建立的硬链接读取两个 GGUF 分片和 `mmproj-F16.gguf`，不额外复制模型文件。`--load-mode mmap --lazy-mode on --override-tensor "per_layer_token_embd=CPU"` 让 Engram 从 D 盘 SSD 按需读取；`--spec-type draft-mtp --spec-draft-n-max 2` 显式启用内置 MTP。由于显式张量覆盖会让自动 `--fit` 退出，脚本关闭自动 fit，并将 GPU 层数限制为 18、上下文限制为 32768、KV cache 设为 Q8，以适配本机 32 GB RAM / RTX 3060 12 GB。服务只绑定本机 `127.0.0.1:9931`，使用 OpenAI-compatible API：`http://127.0.0.1:9931/v1`。停止终端中的 llama-server 即停止服务。

### Ollama 配置

用 [Modelfile.ollama](../../Models/qwen4/Modelfile.ollama) 重建同名模型，可在 Ollama 中保留 MTP 两步草稿、将上下文限制为 32K，并约束联网工具只在必要时调用：

```powershell
ollama create qwen4:35b -f D:\Jackie\Art\Models\qwen4\Modelfile.ollama
```

Ollama 用户环境已设 `OLLAMA_MODELS=D:\Jackie\Art\Models`，Engram 分片因此保存在 D 盘 SSD；`OLLAMA_FLASH_ATTENTION=1`、`OLLAMA_KV_CACHE_TYPE=q4_0`、`OLLAMA_NUM_PARALLEL=1` 也已启用。Ollama 的 Modelfile 不需要传入 llama.cpp lazy 参数：本机 0.40.22 的 llama-server 日志确认 `per_layer_token_embd.weight` 已启用 lazy read，Engram 以约 10.7 GiB 的 `CPU_Mapped` buffer 映射。运行验证也确认 MTP 正常工作（46 个草稿 token 中接受 30 个）。Ollama 当前以 32K context、约 74% CPU / 26% GPU 运行；若要调整 Engram 的张量放置或 lazy 行为，Ollama Modelfile 没有对应开关，需使用上面的 Unsloth llama-server 参数。

### 联网搜索返回 402

Ollama 桌面应用开启“联网搜索”后，会向支持工具的模型注入 `web_search` 和 `web_fetch`；实际请求仍由应用调用 Ollama 的远程 Web Search API。`search API error (status 402)` 来自远程搜索服务，常见原因是未配置有效的 Ollama 账号/API key 或搜索额度不足。官方 [Web Search API](https://docs.ollama.com/capabilities/web-search) 使用 `OLLAMA_API_KEY`；若要让搜索真正可用，请在 Ollama 账号创建 key 并提供给**实际运行搜索工具的应用或 MCP 进程**，然后重启该进程。不要把 key 写入 Modelfile、仓库或聊天内容。

本机实测中，关闭桌面应用的“思考”按钮（`think=false`）时，Qwen4 会对“介绍一下自己”主动调用 `web_search`，因而暴露 402；Qwen3.5 不会调用，所以同一条消息不报错。`qwen4:35b` 的 Modelfile 已加入 `SYSTEM` 约束：仅当用户明确要求联网、提供 URL，或问题依赖实时外部信息时才使用 `web_search`/`web_fetch`；自我介绍、问候、常识、解释、数学、编程、写作等直接回答。重建后已用 `think=false` 验证：自我介绍不再触发工具调用，明确要求搜索新闻时仍会调用 `web_search`。

* qwen4:35b
  * contextWindow: 32768（本机配置）
  * 其他可选量化：`UD-Q2_K_XL`（25.8GB）、`UD-Q3_K_XL`（28.8GB）、`UD-Q4_K_S`（31.8GB）
* gemma4:26b
* gemma4:12b
* qwen3.5:9b

```bash
NAME                                                    ID              SIZE     PROCESSOR          CONTEXT    RUNNER      UNTIL
qwen4:35b                                               d9737f0f885f    35 GB    74%/26% CPU/GPU    32768      llamacpp    Forever
NAME                                                    ID              SIZE     PROCESSOR          CONTEXT    RUNNER      UNTIL
gemma4:12b                                              6114515d63c1    8.0 GB   100% GPU           131072     llamacpp    Forever
NAME                                                    ID              SIZE     PROCESSOR          CONTEXT    RUNNER      UNTIL
modelscope.cn/unsloth/gemma-4-26B-A4B-it-GGUF:latest    5970ee2fff85    18 GB    47%/53% CPU/GPU    131072     llamacpp    Forever
NAME                                                    ID              SIZE     PROCESSOR          CONTEXT    RUNNER      UNTIL
qwen3.5:9b                                              6488c96fa5fa    9.1 GB   100% GPU           262144     llamacpp    Forever
```

## References

* [Local LLM Guide](https://localllmguide.com/leaderboard?utm_source=chatgpt.com)
  * 公开成绩汇总
  * GPQA、HLE、LiveBench 等专项成绩，附模型卡来源。
* [LLM Benchmarks](https://llmbenchmarks.io/en/?access=open&utm_source=chatgpt.com#vergleich)
  * Coding / Agent
  * 18 个 Benchmark，包含 Coding Index、Agent Index、SWE-Pro 等，并标注协议可比性。
