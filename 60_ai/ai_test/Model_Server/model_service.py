#!/usr/bin/env python3
"""Control the Qwen4-35B-A3B model server (start / stop / restart / status).

Two inference engines are supported through the same endpoint and CLI:
  * seppia - direct GGUF serving via seppia.exe serve (fastest, tunable knobs)
  * strata - Strata's own OpenAI-compatible server (serve/server.py --engine strata)
             driven by the run config written by the Strata UI, e.g.
             %LOCALAPPDATA%\\Strata\\install\\strata-qwen4-35b-a3b-ud-iq4_xs.json

FILE USAGE
----------
1. Automatic start at Windows logon via Task Scheduler (recommended):
   Task name: "Seppia Model Server" (or "Model Server"), trigger: At log on (ONLOGON),
   action:
     "D:\\Portable\\Python\\Python310\\pythonw.exe" "<this file>"
   No console window is shown. A bare invocation defaults to "start", so this
   file can be used directly as the scheduled task action. See README.md for
   the exact schtasks / Register-ScheduledTask commands and tuning notes.

2. Manual control (console):
     python model_service.py                                 # start (default engine)
     python model_service.py start --engine strata           # start Strata UI config
     python model_service.py start --engine seppia           # start Seppia
     python model_service.py stop                            # stop either engine
     python model_service.py restart --engine strata         # stop, then start
     python model_service.py status                          # print readiness / PIDs / lock
     python model_service.py --stop                          # flag form of "stop"
     python model_service.py start --draft-tokens 3 --kv-resident 65536
     python model_service.py start --engine strata --dry-run # print resolved command, no launch
     python model_service.py --help

3. Configuration precedence (highest wins):
     command-line arguments > config.json (next to this file)
                            > local Strata config files > built-in DEFAULTS
   Strata references: shell-prefs.json (port 7831), state.json (API key),
   strata-qwen4-35b-a3b-ud-iq4_xs.json (engine args for engine=strata).
   A null port / api_key in config.json means "read from Strata"; model_id
   defaults to "qwen4-35b-a3b-ud-iq4_xs" for Seppia.

   For engine=strata the UI JSON is passed verbatim to serve/server.py --config:
   its "args" (including "user_args"), "env" and "model_name" decide
   the engine flags and served model name. This launcher only adds --host,
   --port, --api-key and optional --strata-arg / strata_extra_args.

4. Logs and single-instance protection:
   Start/stop/status messages and engine stdout/stderr are appended to ONE file:
     logs/model_server.log   (existing logs/seppia_server.log is migrated on first run)
   Every session writes a new header and never truncates previous history.
   logs/model_server.lock prevents two launchers from starting a model server
   concurrently; stop clears a stale lock. API keys are redacted in logs.

STOP BEHAVIOUR
--------------
Only engine processes belonging to this service are terminated: seppia.exe
matching this service's port or model path, or Strata's serve/server.py using
our --strata-config / port plus its descendant strata.exe / strata-vision.exe
processes; plus launcher processes pointing at this folder's model_service.py
(or the legacy seppia_service.py name). A graceful terminate is attempted first,
then forced termination (with /T for the Strata server process tree) if the
port stays open. GPU memory is released on process exit; in-flight requests are
aborted (inference is stateless).

THROUGHPUT TUNING REFERENCE (RTX 3060 Laptop 12 GB, UD-IQ4_XS, measured 2026-12-30)
----------------------------------------------------------------------------------
SEPIA:
--draft-tokens 3     MTP-3 speculation instead of MTP-2; +9.8% tok/s.
--vram-reserve off   Removes VRAM safety margin so more MoE expert layers stay
                     resident in VRAM (10 -> 13/40); ~+16% cumulative.
--lm-head-q6         Quantizes lm_head to Q6, freeing VRAM (14/40 resident);
                     long-output tok/s improves further.
--prefill-chunk 512  Cuts prefill scratch by ~360 MiB (15/40 resident layers).
--quant kv=int8      Unlike sealed KV (seal2), int8 supports --kv-resident
                     host-RAM-streamed sparse KV at 1M context.
--kv-resident 65536  Sparse KV (VRAM window W=4096 tokens at 1M), paired with
                     --kv-host-budget auto. Keeps 12-13/40 MoE layers resident,
                     enables MTP-3; +3.3% over 32768 at 1M context.
--ple-io mmap        Load time 123.6 s -> 73.0 s with ~-1.9% inference change.
--ctx 1048576        1M-token context (Strata --max-context 1048576);
                     API reports max_model_len = 1048576 with int8 sparse KV.
                     Do NOT combine --kv-resident with sealed KV (kv=seal2).
--vision dynamic     Keeps vision (API input_modalities text+image) while loading
                     the vision tower on demand; +1.4% with no quality loss.
--moe-host-budget 16gb  Pinned host MoE budget giving 256/256 GPU expert slots in
                     the first 4 layers; +3.2% on top of --vision dynamic.
--draft-tokens N / --vram-reserve / --lm-head-q6 / --prefill-chunk / --quant /
--kv-resident / --kv-host-budget / --moe-host-budget / --ple-io / --ctx /
--embed-host / --vision / --vram-budget are the tok/s-critical knobs.
Avoid (measured regressions): --spill-mode hybrid, --min-confidence 0/0.5,
--quant dense=int8, --profile 3090, --kv-host-budget 16gb, --ple-io ram at 1M.

STRATA:
Engine flags live in the UI JSON (strata-qwen4-35b-a3b-ud-iq4_xs.json): --args
carries --pack / --native / --ple-gguf / --kv int8 / --vision / --spec 2 /
--max-context 1048576 / --kv-resident 16384 / --vram-reserve-mib 512, and
--user_args (--vram-reserve-mib 512) wins over generated args at every start.
To change Strata flags, edit them in the Strata UI (or the JSON directly).

Only the Python standard library is required (Python 3.9+).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

# Windows console apps (seppia.exe / strata.exe) get a new conhost window when
# launched by a console-less parent such as pythonw.exe unless CREATE_NO_WINDOW
# is passed. All child processes inherit this flag for truly silent background runs.
NO_WINDOW_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
# Detached launch: the engine gets no console and its own process group, so it
# survives its short-lived launcher (and the CLI/background task that invoked it).
# DETACHED_PROCESS must not be combined with CREATE_NO_WINDOW on Windows.
DETACH_FLAGS = (
    getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    if os.name == "nt" else 0
)

# ---------------------------------------------------------------------------
# Fixed locations. All paths are ASCII so they are safe in task scheduler.
# ---------------------------------------------------------------------------
HERE = Path(__file__).resolve().parent
LOG_DIR = HERE / "logs"
LOG_FILE = LOG_DIR / "model_server.log"
LEGACY_LOG_FILE = LOG_DIR / "seppia_server.log"
LOCK_FILE = LOG_DIR / "model_server.lock"
LEGACY_LOCK_FILE = LOG_DIR / "seppia_server.lock"
CONFIG_FILE = HERE / "config.json"

LOCALAPPDATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
USERPROFILE = Path(os.environ.get("USERPROFILE", Path.home()))

# Strata configuration files used as the reference for port / key / model ID / engine args.
STRATA_SHELL_PREFS = LOCALAPPDATA / "Strata" / "shell-prefs.json"
STRATA_STATE = USERPROFILE / ".strata" / "data" / "state.json"
DEFAULT_MODEL_ID = "qwen4-35b-a3b-ud-iq4_xs"
STRATA_MODEL_CONFIG_UD = LOCALAPPDATA / "Strata" / "install" / "strata-qwen4-35b-a3b-ud-iq4_xs.json"
STRATA_MODEL_CONFIG_UD_ARCHIVE = (
    LOCALAPPDATA / "Strata" / "install" / "old-models" / "strata-qwen4-35b-a3b-ud-iq4_xs.json"
)

DEFAULT_STRATA_PYTHON = Path(r"D:\Portable\Strata\control\python\python.exe")
DEFAULT_STRATA_SERVER = Path(r"D:\Portable\Strata\control\serve\server.py")

# ---------------------------------------------------------------------------
# Defaults. Any of these can be overridden in config.json or via CLI args.
# A null port / api_key / model_id means "resolve from Strata at launch time".
# ---------------------------------------------------------------------------
DEFAULTS = {
    "engine": "seppia",
    "seppia_exe": r"D:\Portable\seppia\bin\seppia.exe",
    "model": r"D:\Jackie\Models\Qwen4-35B-A3B-GGUF\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
    "host": "127.0.0.1",
    "port": None,
    "api_key": None,
    "model_id": None,
    "vram_budget": "12gb",
    "quant": "kv=int8",
    "embed_host": True,
    "ctx": 1048576,
    "kv_resident": "65536",
    "kv_host_budget": "auto",
    "moe_host_budget": None,
    "kv_disk": "off",
    "draft_tokens": 3,
    "vram_reserve": "off",
    "lm_head_q6": True,
    "prefill_chunk": 512,
    "ple_io": "mmap",
    "vision": "auto",
    "lang": "zh-CN",
    "log_level": "INFO",
    "startup_delay_sec": 5,
    "extra_args": [],
    # Strata engine (UI run config is the single source of truth for engine flags).
    "strata_python": str(DEFAULT_STRATA_PYTHON),
    "strata_server": str(DEFAULT_STRATA_SERVER),
    "strata_config": str(STRATA_MODEL_CONFIG_UD),
    "strata_extra_args": [],
    "strata_env": {},
    # One physical dense copy: shard 1 is the canonical master (it is a superset of
    # trunk40 and holds blk.40 for Seppia); Strata's trunk40 view is derived on demand
    # from shard 1 and pruned when Seppia runs.  Regeneration is byte-for-byte
    # deterministic, so the ~0.8 GiB pack keeps valid expert offsets across switches.
    "single_copy": True,
    "strata_control_dir": r"D:\Portable\Strata\control",
    "strata_split_tool": r"D:\Portable\Strata\control\tools\qwen4_split_gguf.py",
    "strata_pack_tool": r"D:\Portable\Strata\control\tools\iq_pack.py",
}

# Command-line argument name -> config key. None values are ignored so that
# unspecified flags keep the config.json / Strata / default value.
ARG_TO_CONFIG_KEY = {
    "engine": "engine",
    "seppia_exe": "seppia_exe",
    "model": "model",
    "host": "host",
    "port": "port",
    "api_key": "api_key",
    "model_id": "model_id",
    "vram_budget": "vram_budget",
    "quant": "quant",
    "ctx": "ctx",
    "kv_resident": "kv_resident",
    "kv_host_budget": "kv_host_budget",
    "moe_host_budget": "moe_host_budget",
    "kv_disk": "kv_disk",
    "draft_tokens": "draft_tokens",
    "vram_reserve": "vram_reserve",
    "lm_head_q6": "lm_head_q6",
    "prefill_chunk": "prefill_chunk",
    "ple_io": "ple_io",
    "vision": "vision",
    "embed_host": "embed_host",
    "lang": "lang",
    "log_level": "log_level",
    "startup_delay": "startup_delay_sec",
    "strata_python": "strata_python",
    "strata_server": "strata_server",
    "strata_config": "strata_config",
    "single_copy": "single_copy",
}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse action and CLI overrides; every default is None so precedence stays explicit."""
    parser = argparse.ArgumentParser(
        description="Start, stop, restart, or inspect the Strata-compatible Qwen4 model server "
                    "(Seppia or Strata engine).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Precedence: CLI args > config.json > Strata configs > built-in defaults.",
    )
    parser.add_argument(
        "action", nargs="?", choices=["start", "stop", "restart", "status", "sync"], default=None,
        help="Service action: start, stop, restart, status, or sync (derive/prune the Strata trunk view).",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--start", action="store_true", help="Start the service (default).")
    mode.add_argument("--stop", action="store_true", help="Stop the running service.")
    mode.add_argument("--restart", action="store_true", help="Stop, then start the service.")
    mode.add_argument("--status", action="store_true", help="Print service status and exit (0=running, 3=stopped).")

    parser.add_argument(
        "--config", default=str(CONFIG_FILE),
        help=f"Path to the JSON config file (default: {CONFIG_FILE}).",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Print the resolved engine command (API key redacted) or stop targets, and exit.",
    )

    engine = parser.add_argument_group("Inference engine")
    engine.add_argument(
        "--engine", choices=["seppia", "strata"],
        help="Inference engine: 'seppia' (direct GGUF) or 'strata' (Strata UI run config); "
             "default: config.json 'engine' or seppia.",
    )

    endpoint = parser.add_argument_group("Endpoint and model (shared by both engines)")
    endpoint.add_argument("--host", help="Bind address (default: 127.0.0.1).")
    endpoint.add_argument("--port", type=int, help="Listening port (default: Strata shell-prefs.json, 7831).")
    endpoint.add_argument("--api-key", help="API key (default: Strata state.json serving.apiKey).")
    endpoint.add_argument("--model-id", help="Model name reported by the API (Seppia only; default: Strata model_name).")
    endpoint.add_argument("--startup-delay", type=int, help="Seconds to wait before launch (default: 5).")

    seppia = parser.add_argument_group("Seppia engine")
    seppia.add_argument("--model", help="Path to shard 1 of the UD-IQ4_XS GGUF (Seppia).")
    seppia.add_argument("--seppia-exe", help="Path to seppia.exe.")

    # Throughput-critical knobs established by the 18-round + 22-round tuning sweeps.
    perf = seppia.add_argument_group("Seppia throughput / memory tuning (tok/s critical)")
    perf.add_argument("--draft-tokens", type=int, help="MTP speculative draft tokens [1..16]; 3 = MTP-3.")
    perf.add_argument("--vram-budget", help="VRAM cap, e.g. 12gb, 16gb.")
    perf.add_argument("--vram-reserve", help="VRAM reserve, e.g. 256m, 128m, off (off maximises resident layers).")
    perf.add_argument("--quant", help="Runtime quant, e.g. kv=int8 or kv=seal2.")
    perf.add_argument("--ctx", help="Maximum context tokens, e.g. 1048576 (1M) or auto.")
    perf.add_argument("--kv-resident", help="Host-streamed sparse KV VRAM window in tokens, auto, or off.")
    perf.add_argument("--kv-host-budget", help="Pinned host-RAM KV parking budget, e.g. auto, 8gb, off.")
    perf.add_argument("--kv-disk", help="NVMe KV parking: off, auto, or a directory.")
    perf.add_argument("--prefill-chunk", type=int, help="Prompt tokens per prefill chunk; lower frees scratch VRAM.")
    perf.add_argument("--vision", choices=["auto", "on", "off", "resident", "dynamic"],
                      help="Vision tower mode (dynamic keeps vision and loads the tower on demand; auto keeps it resident).")
    perf.add_argument("--moe-host-budget", help="Pinned host-RAM MoE budget, e.g. 16gb; auto fits --vram-budget.")
    perf.add_argument("--ple-io", choices=["ram", "mmap", "direct"],
                      help="PLE table loading mode: ram (fastest inference), mmap (fast load), direct.")
    perf.add_argument("--embed-host", action=argparse.BooleanOptionalAction, default=None,
                      help="Keep BF16 embedding table in pinned host RAM (default: on).")
    perf.add_argument("--lm-head-q6", action=argparse.BooleanOptionalAction, default=None,
                      help="Quantize lm_head to Q6 to free VRAM (default: on).")

    strata = parser.add_argument_group("Strata engine (UI run config)")
    strata.add_argument(
        "--strata-config",
        help="Strata UI run config JSON (default: %%LOCALAPPDATA%%\\Strata\\install\\"
             "strata-qwen4-35b-a3b-ud-iq4_xs.json).",
    )
    strata.add_argument("--strata-python", help="Python interpreter for serve/server.py.")
    strata.add_argument("--strata-server", help="Path to Strata serve/server.py.")
    strata.add_argument("--strata-arg", action="append", default=[], metavar="FLAG",
                        help="Append one raw flag to serve/server.py; repeatable (e.g. --strata-arg --any-model).")
    strata.add_argument("--strata-env", action="append", default=[], metavar="KEY=VALUE",
                        help="Set one environment variable for the Strata server process; repeatable.")

    misc = parser.add_argument_group("Logging and extra flags")
    misc.add_argument("--single-copy", action=argparse.BooleanOptionalAction, default=None,
                      help="Keep only shard 1 on disk and derive/prune the Strata trunk40 view on engine switch (default: on).")
    misc.add_argument("--supervise", action="store_true",
                      help="Keep the launcher attached until the engine exits (legacy foreground supervisor mode). "
                           "Default: launch detached and return once the endpoint is ready.")
    misc.add_argument("--no-wait-ready", action="store_true",
                      help="Return immediately after launching the detached engine instead of waiting for readiness.")
    misc.add_argument("--wait-ready-sec", type=int, default=180,
                      help="Max seconds to wait for /v1/models readiness in detached mode (default: 180; 0 = no wait).")
    misc.add_argument("--lang", help="Built-in UI locale, e.g. zh-CN or en (Seppia).")
    misc.add_argument("--log-level", choices=["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "OFF"],
                      help="Seppia stderr log level (default: INFO).")
    misc.add_argument("--extra-arg", action="append", default=[], metavar="FLAG",
                      help="Append one raw flag to the Seppia command; repeatable.")
    args = parser.parse_args(argv)
    args.action = args.action or (
        "stop" if args.stop else "restart" if args.restart else "status" if args.status else "start"
    )
    return args


def now() -> str:
    """Return a readable local timestamp for log lines."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def write_log(handle, message: str) -> None:
    """Write one launcher line to the shared append-only log and flush it."""
    handle.write(f"[{now()}] [launcher] {message}\n")
    handle.flush()


def read_json(path: Path, quiet: bool = False) -> dict:
    """Read a JSON file, returning an empty dict when missing or malformed."""
    try:
        with path.open("r", encoding="utf-8-sig") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as exc:
        if not quiet:
            print(f"[launcher] cannot read {path}: {exc}", file=sys.stderr)
        return {}


def load_config(config_path: Path) -> dict:
    """Merge built-in defaults with optional JSON config overrides.

    A nested "strata" object in config.json is expanded to flat "strata_*" keys,
    e.g. {"strata": {"config": "...", "env": {...}}}.
    """
    cfg = dict(DEFAULTS)
    user_cfg = read_json(config_path)
    if user_cfg:
        nested = user_cfg.pop("strata", None)
        cfg.update(user_cfg)
        if isinstance(nested, dict):
            for key, value in nested.items():
                cfg[f"strata_{key}"] = value
    return cfg


def apply_cli_args(cfg: dict, args: argparse.Namespace) -> dict:
    """Apply only explicitly supplied CLI arguments on top of config.json."""
    overrides = {}
    for arg_name, cfg_key in ARG_TO_CONFIG_KEY.items():
        value = getattr(args, arg_name, None)
        if value is not None:
            cfg[cfg_key] = value
            overrides[cfg_key] = value
    if args.extra_arg:
        cfg["extra_args"] = list(cfg.get("extra_args") or []) + list(args.extra_arg)
        overrides["extra_args"] = list(args.extra_arg)
    if args.strata_arg:
        cfg["strata_extra_args"] = list(cfg.get("strata_extra_args") or []) + list(args.strata_arg)
        overrides["strata_extra_args"] = list(args.strata_arg)
    if args.strata_env:
        env = dict(cfg.get("strata_env") or {})
        for item in args.strata_env:
            if "=" not in item:
                raise ValueError(f"--strata-env expects KEY=VALUE, got {item!r}")
            key, value = item.split("=", 1)
            env[key.strip()] = value
        cfg["strata_env"] = env
        overrides["strata_env"] = dict(args.strata_env)
    cfg["engine"] = str(cfg.get("engine") or "seppia").lower()
    if cfg["engine"] not in ("seppia", "strata"):
        raise ValueError(f"unknown engine {cfg['engine']!r} (expected seppia or strata)")
    return overrides


def resolve_strata_config(cfg: dict) -> Path:
    """Locate the Strata UI run config (with old-models/ archive fallback)."""
    candidate = Path(cfg.get("strata_config") or STRATA_MODEL_CONFIG_UD)
    if candidate.is_file():
        return candidate
    archive = candidate.parent / "old-models" / candidate.name
    if archive.is_file():
        return archive
    for fallback in (STRATA_MODEL_CONFIG_UD, STRATA_MODEL_CONFIG_UD_ARCHIVE):
        if fallback.is_file():
            return fallback
    return candidate


def resolve_port(cfg: dict) -> int:
    """Use Strata's fixed App port (7831) unless overridden."""
    if cfg.get("port") is not None:
        return int(cfg["port"])
    prefs = read_json(STRATA_SHELL_PREFS)
    port = prefs.get("port")
    if port is not None:
        return int(port)
    return 7831


def resolve_api_key(cfg: dict) -> str:
    """Reuse Strata's serving API key so configured clients stay valid."""
    if cfg.get("api_key"):
        return str(cfg["api_key"])
    state = read_json(STRATA_STATE)
    key = (state.get("serving") or {}).get("apiKey")
    return str(key) if key else ""


def resolve_model_id(cfg: dict) -> str:
    """Report the model name clients expect."""
    if cfg.get("model_id"):
        return str(cfg["model_id"])
    if str(cfg.get("engine", "seppia")).lower() == "strata":
        model_cfg = read_json(resolve_strata_config(cfg), quiet=True)
        if model_cfg.get("model_name"):
            return str(model_cfg["model_name"])
    return DEFAULT_MODEL_ID


def build_seppia_command(cfg: dict, port: int, api_key: str, model_id: str) -> tuple[list[str], Path, dict | None]:
    """Build the Seppia serve command line as an argument list (no shell)."""
    cmd = [
        str(cfg["seppia_exe"]),
        "serve",
        str(cfg["model"]),
        "--host", str(cfg["host"]),
        "--port", str(port),
        "--model-id", model_id,
        "--vram-budget", str(cfg["vram_budget"]),
        "--quant", str(cfg["quant"]),
        "--ctx", str(cfg["ctx"]),
    ]
    if cfg.get("kv_resident") and str(cfg["kv_resident"]).lower() != "off":
        cmd.extend(["--kv-resident", str(cfg["kv_resident"])])
    if cfg.get("kv_host_budget") and str(cfg["kv_host_budget"]).lower() != "off":
        cmd.extend(["--kv-host-budget", str(cfg["kv_host_budget"])])
    if cfg.get("moe_host_budget") and str(cfg["moe_host_budget"]).lower() != "off":
        cmd.extend(["--moe-host-budget", str(cfg["moe_host_budget"])])
    cmd += [
        "--kv-disk", str(cfg["kv_disk"]),
        "--draft-tokens", str(cfg["draft_tokens"]),
        "--vram-reserve", str(cfg["vram_reserve"]),
        "--prefill-chunk", str(cfg["prefill_chunk"]),
        "--ple-io", str(cfg["ple_io"]),
        "--lang", str(cfg["lang"]),
        "--log-level", str(cfg["log_level"]),
    ]
    if cfg.get("embed_host"):
        cmd.append("--embed-host")
    if cfg.get("lm_head_q6"):
        cmd.extend(["--lm-head-q6", "on"])
    vision = str(cfg.get("vision", "auto")).lower()
    if vision != "auto":
        cmd.extend(["--vision", vision])
    if api_key:
        cmd.extend(["--api-key", api_key])
    # Extra free-form flags from config.json / --extra-arg are appended verbatim.
    cmd.extend(str(arg) for arg in (cfg.get("extra_args") or []))
    return cmd, Path(cfg["seppia_exe"]).parent, None


def build_strata_command(cfg: dict, port: int, api_key: str, model_id: str) -> tuple[list[str], Path, dict | None]:
    """Build Strata's server.py command using the UI run config as engine options."""
    strata_config = resolve_strata_config(cfg)
    server_py = Path(cfg["strata_server"])
    cmd = [
        str(cfg["strata_python"]),
        str(server_py),
        "--engine", "strata",
        "--config", str(strata_config),
        "--host", str(cfg["host"]),
        "--port", str(port),
    ]
    # server.py rejects an empty --api-key; only forward a non-empty key.
    if api_key:
        cmd.extend(["--api-key", api_key])
    cmd.extend(str(arg) for arg in (cfg.get("strata_extra_args") or []))
    env = None
    if cfg.get("strata_env"):
        env = dict(os.environ)
        env.update({str(k): str(v) for k, v in cfg["strata_env"].items()})
    return cmd, server_py.parent.parent, env


def build_command(cfg: dict, port: int, api_key: str, model_id: str) -> tuple[list[str], Path, dict | None]:
    """Dispatch to the selected engine's command builder."""
    if str(cfg.get("engine", "seppia")).lower() == "strata":
        return build_strata_command(cfg, port, api_key, model_id)
    return build_seppia_command(cfg, port, api_key, model_id)


def redact_command(cmd: list[str], api_key: str) -> str:
    """Render a loggable command line with the API key masked."""
    return " ".join(arg if (not api_key or arg != api_key) else "<redacted>" for arg in cmd)


def is_pid_alive(pid: int) -> bool:
    """Check whether a PID is running without sending any signal to it.

    On Windows this uses PROCESS_QUERY_LIMITED_INFORMATION + GetExitCodeProcess
    because os.kill(pid, 0) is not a safe liveness probe there.
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        still_active = 259  # STILL_ACTIVE
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == still_active
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def port_is_open(host: str, port: int) -> bool:
    """Return True when something is already listening on host:port."""
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def port_listener_info(host: str, port: int) -> str:
    """Describe the unrelated process holding host:port, for stop diagnostics."""
    if os.name != "nt":
        return ""
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"],
                             capture_output=True, text=True, timeout=10, check=False,
                             creationflags=NO_WINDOW_FLAGS)
        pids = set()
        token = f"{host}:{port}"
        for line in out.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[0] == "TCP" and parts[1] == token and parts[3] == "LISTENING":
                if parts[4].isdigit():
                    pids.add(int(parts[4]))
        if not pids:
            return ""
        pid_list = ",".join(str(p) for p in sorted(pids))
        ps = (f"Get-CimInstance Win32_Process | Where-Object {{ $_.ProcessId -in @({pid_list}) }} | "
              "Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress")
        info = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                              capture_output=True, text=True, timeout=15, check=False,
                              creationflags=NO_WINDOW_FLAGS)
        data = json.loads(info.stdout) if info.returncode == 0 and info.stdout.strip() else []
        items = data if isinstance(data, list) else [data]
        desc = []
        for item in items:
            cmd = str(item.get("CommandLine") or "").strip()
            desc.append(f"PID {item.get('ProcessId')} {item.get('Name')}"
                        + (f" ({cmd[:140]})" if cmd else ""))
        return "; ".join(desc) or f"PID {pid_list}"
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return ""


def acquire_lock(handle) -> bool:
    """Prevent two launchers from starting a model server at the same time."""
    if LOCK_FILE.exists():
        try:
            old_pid = int(LOCK_FILE.read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            old_pid = -1
        if is_pid_alive(old_pid):
            write_log(handle, f"Another launcher is already running (PID {old_pid}); exiting.")
            return False
        write_log(handle, f"Stale lock from PID {old_pid} ignored.")
    LOCK_FILE.write_text(str(os.getpid()), encoding="ascii")
    return True


def release_lock() -> None:
    """Remove the lock file only if it still belongs to this launcher."""
    try:
        if LOCK_FILE.exists() and LOCK_FILE.read_text(encoding="ascii").strip() == str(os.getpid()):
            LOCK_FILE.unlink()
    except OSError:
        pass


def read_lock_pid() -> int:
    """Return the PID recorded in the lock file, or 0 when absent/invalid."""
    for lock in (LOCK_FILE, LEGACY_LOCK_FILE):
        try:
            pid = int(lock.read_text(encoding="ascii").strip())
            if pid > 0:
                return pid
        except (OSError, ValueError):
            continue
    return 0


def list_processes() -> list[dict]:
    """List engine / launcher processes via PowerShell CIM (no third-party deps)."""
    if os.name != "nt":
        return []
    ps = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -in @('seppia.exe','strata.exe','strata-vision.exe',"
        "'strata-q4-lite.exe','python.exe','pythonw.exe') } | "
        "Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=20, check=False,
            creationflags=NO_WINDOW_FLAGS,
        )
        if out.returncode != 0 or not out.stdout.strip():
            return []
        data = json.loads(out.stdout)
        return data if isinstance(data, list) else [data]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []


def _strata_pack_token(cfg: dict) -> str:
    """Return the --pack path from the Strata UI config, for orphan-engine matching."""
    args = read_json(resolve_strata_config(cfg), quiet=True).get("args")
    if isinstance(args, list) and "--pack" in args[:-1]:
        return str(args[args.index("--pack") + 1]).lower().replace("/", "\\")
    return ""


def find_targets(cfg: dict, port: int) -> tuple[list[int], list[int]]:
    """Return (engine_pids, launcher_pids) belonging to this configured service.

    Both engine families are inspected regardless of cfg['engine'], so stop/status
    work even if the running service was started with a different --engine.
    """
    model = str(cfg["model"]).lower().replace("/", "\\")
    here = str(HERE).lower().replace("/", "\\")
    strata_cfg = str(resolve_strata_config(cfg)).lower().replace("/", "\\")
    strata_server = str(cfg["strata_server"]).lower().replace("/", "\\")
    strata_pack = _strata_pack_token(cfg)
    port_token = f"--port {port}"
    our_scripts = ("model_service.py", "seppia_service.py")
    control_tokens = (" status", " stop", " restart", " --status", " --stop",
                      " --restart", " --dry-run", " --help")
    procs = list_processes()
    engine_pids: list[int] = []
    launcher_pids: list[int] = []
    strata_server_pids: list[int] = []

    for proc in procs:
        name = str(proc.get("Name") or "").lower()
        cmd = str(proc.get("CommandLine") or "").lower().replace("/", "\\")
        pid = int(proc.get("ProcessId") or 0)
        if pid <= 0 or pid == os.getpid():
            continue
        if name == "seppia.exe":
            if port_token in cmd or model in cmd:
                engine_pids.append(pid)
        elif name in ("python.exe", "pythonw.exe"):
            is_launcher = (
                any(script in cmd for script in our_scripts)
                and here in cmd
                and not any(token in cmd for token in control_tokens)
            )
            if is_launcher:
                launcher_pids.append(pid)
                continue
            is_strata_server = (
                strata_server in cmd
                and "--engine strata" in cmd
                and (strata_cfg in cmd or port_token in cmd)
            )
            if is_strata_server:
                strata_server_pids.append(pid)
                engine_pids.append(pid)
        elif name in ("strata.exe", "strata-vision.exe", "strata-q4-lite.exe"):
            # Defensive match for an orphaned engine whose server.py already exited.
            if strata_pack and strata_pack in cmd:
                engine_pids.append(pid)

    # Descendants of our Strata server.py (strata.exe, strata-vision.exe, ...).
    if strata_server_pids:
        known = set(engine_pids)
        for _ in range(5):
            children = [
                int(p.get("ProcessId") or 0)
                for p in procs
                if int(p.get("ParentProcessId") or 0) in strata_server_pids
                and int(p.get("ProcessId") or 0) > 0
                and int(p.get("ProcessId") or 0) != os.getpid()
                and int(p.get("ProcessId") or 0) not in known
            ]
            if not children:
                break
            known.update(children)
            engine_pids.extend(children)
            strata_server_pids = children

    # The lock holder is the authoritative launcher (including a running
    # "restart" command that temporarily holds the lock before starting).
    lock_pid = read_lock_pid()
    if lock_pid > 0 and is_pid_alive(lock_pid) and lock_pid not in launcher_pids:
        for proc in procs:
            if int(proc.get("ProcessId") or 0) == lock_pid:
                cmd = str(proc.get("CommandLine") or "").lower().replace("/", "\\")
                if any(script in cmd for script in our_scripts):
                    launcher_pids.append(lock_pid)
                break
    return sorted(set(engine_pids)), sorted(set(launcher_pids))


def taskkill(pid: int, force: bool, tree: bool = False) -> bool:
    """Terminate one PID with taskkill; return True when the command succeeded."""
    cmd = ["taskkill", "/F", "/PID", str(pid)] if force else ["taskkill", "/PID", str(pid)]
    if tree and force:
        cmd.insert(2, "/T")
    res = subprocess.run(cmd, capture_output=True, text=True, check=False,
                         creationflags=NO_WINDOW_FLAGS)
    return res.returncode == 0


def stop_service(cfg: dict, host: str, port: int, api_key: str, model_id: str,
                 log=None, dry_run: bool = False) -> int:
    """Stop only this service's engine/launcher processes and clear the lock."""
    engine_pids, launcher_pids = find_targets(cfg, port)
    if dry_run:
        print(f"STOP targets: engine={engine_pids}, launcher={launcher_pids}, "
              f"port={host}:{port}, lock_pid={read_lock_pid()}")
        return 0
    if log is not None:
        write_log(log, "=" * 78)
        write_log(log, f"Stop requested (service PID {os.getpid()}, endpoint http://{host}:{port}/v1)")
    if not engine_pids and not launcher_pids and not port_is_open(host, port):
        if log is not None:
            write_log(log, "Service already stopped; nothing to terminate.")
        print("Service already stopped.")
        return 0

    for pid in engine_pids:
        if log is not None:
            write_log(log, f"Terminating engine PID {pid} (graceful)...")
        taskkill(pid, force=False)
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline and port_is_open(host, port):
        time.sleep(0.5)
    if port_is_open(host, port) or any(is_pid_alive(pid) for pid in engine_pids):
        for pid in engine_pids:
            if is_pid_alive(pid):
                if log is not None:
                    write_log(log, f"Forcing termination of engine PID {pid}...")
                taskkill(pid, force=True, tree=True)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and (
        port_is_open(host, port) or any(is_pid_alive(pid) for pid in engine_pids)
    ):
        time.sleep(0.5)
    survivors = [pid for pid in engine_pids if is_pid_alive(pid)]
    if survivors and log is not None:
        write_log(log, f"Warning: engine PIDs still alive after stop: {survivors}")

    # The launcher normally exits when its child dies and removes the lock itself;
    # wait briefly before cleaning up any straggler process or stale lock.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        lock_pid = read_lock_pid()
        if not lock_pid or not is_pid_alive(lock_pid):
            break
        time.sleep(0.5)
    for pid in launcher_pids:
        if is_pid_alive(pid) and pid != os.getpid():
            if log is not None:
                write_log(log, f"Terminating leftover launcher PID {pid}...")
            taskkill(pid, force=True)

    lock_pid = read_lock_pid()
    if lock_pid and not is_pid_alive(lock_pid):
        for lock in (LOCK_FILE, LEGACY_LOCK_FILE):
            try:
                if lock.exists() and lock.read_text(encoding="ascii").strip() == str(lock_pid):
                    lock.unlink()
                    if log is not None:
                        write_log(log, f"Removed stale lock from PID {lock_pid} ({lock.name}).")
            except OSError:
                pass

    stopped = not port_is_open(host, port)
    holder = "" if stopped else port_listener_info(host, port)
    if log is not None:
        write_log(log, f"Stop {'complete' if stopped else 'INCOMPLETE'}: "
                       f"port {host}:{port} {'free' if stopped else 'still open'}"
                       + (f" (held by {holder})" if holder else "") + ".")
    print(f"Service {'stopped' if stopped else 'FAILED to stop'}: http://{host}:{port}/v1")
    if holder:
        print(f"Port {host}:{port} is held by another process ({holder}); "
              "this launcher will not terminate processes it does not own.")
    return 0 if stopped else 1


def status_service(cfg: dict, host: str, port: int, api_key: str, model_id: str,
                   log=None, dry_run: bool = False) -> int:
    """Report live readiness, matching PIDs, and lock owner."""
    engine_pids, launcher_pids = find_targets(cfg, port)
    lock_pid = read_lock_pid()
    url = f"http://{host}:{port}/v1/models"
    info = None
    if api_key:
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + api_key})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            info = (data.get("data") or [{}])[0]
        except (urllib.error.URLError, ValueError, OSError, IndexError):
            pass
    summary = {
        "engine": str(cfg.get("engine", "seppia")).lower(),
        "endpoint": url,
        "running": bool(info) or port_is_open(host, port),
        "model": info.get("id") if info else None,
        "state": info.get("state") if info else None,
        "max_model_len": info.get("max_model_len") if info else None,
        "engine_pids": engine_pids,
        "launcher_pids": launcher_pids,
        "lock_pid": lock_pid or None,
        "lock_alive": is_pid_alive(lock_pid) if lock_pid else False,
    }
    if summary["engine"] == "strata":
        summary["strata_config"] = str(resolve_strata_config(cfg))
    text = "STATUS " + json.dumps(summary, ensure_ascii=False)
    print(text)
    if log is not None:
        write_log(log, text)
    return 0 if summary["running"] else 3


def _arg_value(args: list, flag: str) -> str | None:
    """Return the value following flag in a Strata UI config arg list."""
    if isinstance(args, list) and flag in args[:-1]:
        return str(args[args.index(flag) + 1])
    return None


def _strata_prepared(cfg: dict):
    """Import Strata's prepared_files helper so stamps match what Strata's own setup expects."""
    control_dir = str(cfg.get("strata_control_dir") or DEFAULT_STRATA_PYTHON.parents[2])
    if control_dir not in sys.path:
        sys.path.insert(0, control_dir)
    try:
        from strata_control import prepared_files  # type: ignore
        return prepared_files
    except Exception:
        return None


def sync_unified_data(cfg: dict, engine: str, log, dry_run: bool = False) -> int:
    """Keep one physical dense copy: shard 1 is canonical; trunk40 is derived/pruned on demand.

    Strata's trunk40 view is a byte-for-byte deterministic function of shard 1 (verified
    by SHA-256), and its .prepared.json stamp + the ~0.8 GiB pack remain valid across
    regeneration.  Deleting only the stamped derived trunk40 when Seppia runs reclaims
    ~18.6 GiB; starting Strata rebuilds it (~3 min) before launching the engine.
    """
    if not cfg.get("single_copy", True):
        return 0
    shard1 = Path(cfg["model"])
    strata_cfg = read_json(resolve_strata_config(cfg), quiet=True)
    sargs = strata_cfg.get("args") if isinstance(strata_cfg.get("args"), list) else []
    trunk_arg = _arg_value(sargs, "--native")
    pack_arg = _arg_value(sargs, "--pack")
    if not trunk_arg or not pack_arg:
        write_log(log, "single-copy: Strata config has no --native/--pack; skipping sync.")
        return 0
    trunk, pack = Path(trunk_arg), Path(pack_arg)
    stamp = trunk.with_name(trunk.name + ".prepared.json")

    # Never touch anything that is not provably a stamped derived trunk view beside shard 1.
    if (trunk.parent.resolve() != shard1.parent.resolve()
            or "trunk" not in trunk.name.lower()
            or not stamp.is_file()):
        write_log(log, f"single-copy: refusing to manage {trunk} (not a stamped derived trunk view beside shard 1).")
        return 1
    try:
        stamp_data = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stamp_data = {}
    if stamp_data.get("tool") != "qwen4_split_gguf":
        write_log(log, f"single-copy: refusing to manage {trunk} (stamp tool is not qwen4_split_gguf).")
        return 1
    split_args = (stamp_data.get("source") or {}).get("args") or []
    pf = _strata_prepared(cfg)
    python = str(cfg["strata_python"])

    def run_prepare(cmd: list[str]) -> bool:
        write_log(log, "single-copy: " + " ".join(cmd))
        if dry_run:
            print("[dry-run] " + " ".join(cmd))
            return True
        res = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=False,
                             creationflags=NO_WINDOW_FLAGS)
        return res.returncode == 0

    if str(engine).lower() == "strata":
        need_trunk = (not pf.current(trunk, shard1, "qwen4_split_gguf", args=split_args)
                      if pf else not trunk.is_file())
        if need_trunk:
            write_log(log, f"single-copy: deriving {trunk.name} from {shard1.name} (~3 min, one time)...")
            if dry_run:
                print(f"[dry-run] derive {trunk} from {shard1}")
            else:
                cmd = [python, str(cfg["strata_split_tool"]), "--gguf", str(shard1), "--out", str(trunk)]
                if not run_prepare(cmd):
                    write_log(log, "single-copy: FAILED to derive trunk view.")
                    return 1
                if pf:
                    pf.stamp(trunk, "qwen4_split_gguf", source=pf.source_identity(shard1, split_args))
        if not (pack / "native_experts.txt").is_file():
            write_log(log, f"single-copy: rebuilding Strata pack in {pack}...")
            if dry_run:
                print(f"[dry-run] build pack {pack} from {trunk}")
            else:
                cmd = [python, str(cfg["strata_pack_tool"]), "--gguf", str(trunk),
                       "--out", str(pack), "--compat-bf16"]
                if not run_prepare(cmd):
                    write_log(log, "single-copy: FAILED to rebuild Strata pack.")
                    return 1
                if pf:
                    pf.stamp(pack, "iq_pack", source=pf.source_identity(trunk))
        return 0

    # Seppia: prune the derived trunk view so only shard 1 (the canonical master) remains.
    if trunk.is_file():
        if any(str(p.get("Name") or "").lower() == "strata.exe" for p in list_processes()):
            write_log(log, f"single-copy: Strata is still running; keeping {trunk.name} for now.")
            return 0
        freed = trunk.stat().st_size
        if dry_run:
            print(f"[dry-run] prune derived {trunk} ({freed / 1024**3:.2f} GiB), keep {stamp.name}")
            write_log(log, f"single-copy: would prune {trunk.name} ({freed:,} bytes).")
            return 0
        trunk.unlink()  # direct OS unlink; keep the .prepared.json stamp for Strata
        write_log(log, f"single-copy: pruned derived {trunk.name} ({freed / 1024**3:.2f} GiB reclaimed); "
                       "shard 1 + pack + stamp kept.")
        print(f"single-copy: reclaimed {freed / 1024**3:.2f} GiB (derived trunk40 pruned; shard 1 kept).")
    return 0


def wait_until_ready(child: subprocess.Popen, engine_title: str, host: str, port: int,
                     api_key: str, timeout_sec: int, log) -> int:
    """Poll /v1/models until ready, early child exit, or timeout. Return 0 ready/failed-to-confirm, 1 died."""
    url = f"http://{host}:{port}/v1/models"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    started = time.monotonic()
    while time.monotonic() - started < timeout_sec:
        if child.poll() is not None:
            write_log(log, f"{engine_title} exited early with code {child.returncode} during startup.")
            return 1
        if port_is_open(host, port):
            try:
                headers = {"Authorization": "Bearer " + api_key} if api_key else {}
                with opener.open(urllib.request.Request(url, headers=headers), timeout=3) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                if data.get("data"):
                    write_log(log, f"Endpoint ready: {url} (state={data['data'][0].get('state')}).")
                    return 0
            except (urllib.error.URLError, ValueError, OSError, IndexError):
                pass
        time.sleep(1)
    write_log(log, f"WARNING: endpoint not ready within {timeout_sec}s; {engine_title} PID {child.pid} still starting.")
    return 0


def start_service(args: argparse.Namespace, cfg: dict, overrides: dict, port: int,
                  api_key: str, model_id: str, host: str, cmd: list[str],
                  cwd: Path, env: dict | None, redacted_cmd: str, log) -> int:
    """Start the selected engine detached by default (or as a foreground supervisor with --supervise)."""
    engine = str(cfg.get("engine", "seppia")).lower()
    engine_title = "Strata" if engine == "strata" else "Seppia"
    write_log(log, "=" * 78)
    write_log(log, "Session started (launcher PID %d, engine %s)" % (os.getpid(), engine))
    write_log(log, f"Config file: {args.config}")
    if overrides:
        write_log(log, "CLI overrides: " + ", ".join(f"{k}={v}" for k, v in overrides.items()))
    write_log(log, f"Resolved Strata endpoint: http://{host}:{port}/v1")
    write_log(log, f"Resolved model id: {model_id}")
    write_log(log, f"API key source: {'CLI/config.json' if cfg.get('api_key') else str(STRATA_STATE)}"
                   f" ({'present' if api_key else 'none'})")
    if engine == "strata":
        write_log(log, f"Strata UI run config: {resolve_strata_config(cfg)}")

    if not acquire_lock(log):
        return 0

    required = (
        [Path(cfg["strata_python"]), Path(cfg["strata_server"]), resolve_strata_config(cfg)]
        if engine == "strata" else [Path(cfg["seppia_exe"]), Path(cfg["model"])]
    )
    for path in required:
        if not path.is_file():
            write_log(log, f"ERROR: {engine_title} required file not found: {path}")
            release_lock()
            return 1
    if engine == "strata":
        strata_cfg = read_json(resolve_strata_config(cfg), quiet=True)
        if not isinstance(strata_cfg.get("args"), list):
            write_log(log, "WARNING: Strata UI config has no 'args' list; server.py may fail to load the model.")

    if port_is_open(host, port):
        write_log(log, f"Port {host}:{port} is already in use; skipping duplicate server start.")
        release_lock()
        return 0

    rc = sync_unified_data(cfg, engine, log)
    if rc != 0:
        release_lock()
        return rc

    delay = max(0, int(cfg.get("startup_delay_sec", 0)))
    if delay:
        write_log(log, f"Waiting {delay}s for the desktop/GPU session to settle...")
        time.sleep(delay)

    # Do not print the API key into the log file.
    write_log(log, "Command: " + redacted_cmd)
    write_log(log, f"Appending {engine_title} stdout/stderr to {LOG_FILE}")

    detached = not bool(getattr(args, "supervise", False))
    wait_ready_sec = 0 if getattr(args, "no_wait_ready", False) else max(0, int(getattr(args, "wait_ready_sec", 180)))
    child = None

    def stop_child(signum, _frame):
        write_log(log, f"Received signal {signum}; terminating {engine_title} (PID "
                       f"{child.pid if child else 'n/a'})...")
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
        release_lock()
        write_log(log, "Session stopped.")
        raise SystemExit(0)

    # Supervisor mode only: register graceful shutdown handlers so GPU memory is released.
    if not detached:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, stop_child)
            except (OSError, ValueError):
                pass
        if hasattr(signal, "SIGBREAK"):
            try:
                signal.signal(signal.SIGBREAK, stop_child)
            except (OSError, ValueError):
                pass

    try:
        # stdout and stderr share the same append-mode file handle.
        child = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=DETACH_FLAGS if detached else NO_WINDOW_FLAGS,
            start_new_session=detached if os.name != "nt" else False,
        )
        if detached:
            # The lock now tracks the detached engine PID so status/stop keep working
            # after this short-lived launcher exits. release_lock() in finally is a no-op
            # because the lock no longer belongs to os.getpid().
            try:
                LOCK_FILE.write_text(str(child.pid), encoding="ascii")
            except OSError:
                pass
            write_log(log, f"{engine_title} started detached (PID {child.pid}).")
            if wait_ready_sec:
                rc = wait_until_ready(child, engine_title, host, port, api_key, wait_ready_sec, log)
                return rc
            return 0
        write_log(log, f"{engine_title} started (PID {child.pid}); waiting for it to exit.")
        while child.poll() is None:
            time.sleep(1)
        write_log(log, f"{engine_title} exited with code {child.returncode}.")
        return int(child.returncode)
    except OSError as exc:
        write_log(log, f"ERROR: failed to launch {engine_title}: {exc}")
        return 1
    finally:
        release_lock()
        write_log(log, "Session ended.")


def migrate_legacy_log() -> None:
    """Preserve the previous seppia_server.log history in model_server.log."""
    if not LOG_FILE.exists() and LEGACY_LOG_FILE.exists():
        try:
            shutil.copyfile(LEGACY_LOG_FILE, LOG_FILE)
        except OSError:
            pass


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config_path = Path(args.config)
    cfg = load_config(config_path)
    overrides = apply_cli_args(cfg, args)
    port = resolve_port(cfg)
    api_key = resolve_api_key(cfg)
    model_id = resolve_model_id(cfg)
    host = str(cfg["host"])
    cmd, cwd, env = build_command(cfg, port, api_key, model_id)
    redacted_cmd = redact_command(cmd, api_key)

    if args.dry_run and args.action == "start":
        print(redacted_cmd)
        return 0

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    migrate_legacy_log()
    # Append mode is essential: every start/stop adds to the same model_server.log.
    with LOG_FILE.open("a", encoding="utf-8", buffering=1) as log:
        if args.action == "status":
            return status_service(cfg, host, port, api_key, model_id, log, args.dry_run)
        if args.action == "sync":
            return sync_unified_data(cfg, cfg["engine"], log, args.dry_run)
        if args.action == "stop":
            return stop_service(cfg, host, port, api_key, model_id, log, args.dry_run)
        if args.action == "restart":
            rc = stop_service(cfg, host, port, api_key, model_id, log, args.dry_run)
            if rc != 0 or args.dry_run:
                return rc
            engine_title = "Strata" if cfg["engine"] == "strata" else "Seppia"
            write_log(log, f"Restart: starting {engine_title} after clean stop.")
            return start_service(args, cfg, overrides, port, api_key, model_id,
                                 host, cmd, cwd, env, redacted_cmd, log)
        return start_service(args, cfg, overrides, port, api_key, model_id,
                             host, cmd, cwd, env, redacted_cmd, log)


if __name__ == "__main__":
    # pythonw.exe has no console, so capture any unexpected traceback in the log.
    try:
        sys.exit(main())
    except Exception:
        import traceback
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as emergency_log:
            emergency_log.write(f"[{now()}] [launcher] UNHANDLED EXCEPTION\n")
            emergency_log.write(traceback.format_exc())
        raise
