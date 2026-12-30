#!/usr/bin/env python3
"""Control the Seppia Qwen4-35B-A3B model server (start / stop / restart / status).

FILE USAGE
----------
1. Automatic start at Windows logon via Task Scheduler (recommended):
   Task name: "Seppia Model Server", trigger: At log on (ONLOGON), action:
     "D:\\Portable\\Python\\Python310\\pythonw.exe" "<this file>"
   No console window is shown. A bare invocation defaults to "start", so this
   file can be used directly as the scheduled task action. See README.md for
   the exact schtasks / Register-ScheduledTask commands and tuning notes.

2. Manual control (console):
     python seppia_service.py                  # start (default)
     python seppia_service.py start
     python seppia_service.py stop             # stop the running service
     python seppia_service.py restart          # stop, then start
     python seppia_service.py status           # print readiness / PIDs / lock
     python seppia_service.py --stop           # flag form of "stop"
     python seppia_service.py start --draft-tokens 3 --kv-resident 65536
     python seppia_service.py start --dry-run  # print resolved command, no launch
     python seppia_service.py --help

3. Configuration precedence (highest wins):
     command-line arguments > config.json (next to this file)
                            > local Strata config files > built-in DEFAULTS
   Strata references: shell-prefs.json (port 7831), state.json (API key),
   strata-qwen4-35b-a3b-compact.json (model id qwen4-35b-a3b-compact).
   A null port / api_key / model_id in config.json means "read from Strata".

4. Logs and single-instance protection:
   Start/stop/status messages and Seppia stdout/stderr are appended to ONE file:
     logs/seppia_server.log
   Every session writes a new header and never truncates previous history.
   logs/seppia_server.lock prevents two launchers from starting Seppia
   concurrently; stop clears a stale lock. API keys are redacted in logs.

STOP BEHAVIOUR
--------------
Only seppia.exe processes whose command line matches this service's port or
model path are terminated, plus launcher processes pointing at this folder's
seppia_service.py. A graceful terminate is attempted first,
then forced termination if the port stays open. GPU memory is released on
process exit; in-flight requests are aborted (inference is stateless).

THROUGHPUT TUNING REFERENCE (RTX 3060 Laptop 12 GB, UD-IQ4_XS, measured 2026-12-30)
----------------------------------------------------------------------------------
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
--draft-tokens N / --vram-reserve / --lm-head-q6 / --prefill-chunk / --quant /
--kv-resident / --kv-host-budget / --ple-io / --ctx / --embed-host /
--vram-budget are the tok/s-critical knobs.
Avoid (measured regressions): --spill-mode hybrid, --min-confidence 0/0.5,
--quant dense=int8, --profile 3090, --kv-host-budget 16gb,
--moe-host-budget 14gb, --ple-io ram at 1M.

Only the Python standard library is required (Python 3.9+).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# Fixed locations. All paths are ASCII so they are safe in task scheduler.
# ---------------------------------------------------------------------------
HERE = Path(__file__).resolve().parent
LOG_DIR = HERE / "logs"
LOG_FILE = LOG_DIR / "seppia_server.log"
LOCK_FILE = LOG_DIR / "seppia_server.lock"
CONFIG_FILE = HERE / "config.json"

LOCALAPPDATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
USERPROFILE = Path(os.environ.get("USERPROFILE", Path.home()))

# Strata configuration files used as the reference for port / key / model ID.
STRATA_SHELL_PREFS = LOCALAPPDATA / "Strata" / "shell-prefs.json"
STRATA_STATE = USERPROFILE / ".strata" / "data" / "state.json"
STRATA_MODEL_CONFIG = LOCALAPPDATA / "Strata" / "install" / "strata-qwen4-35b-a3b-compact.json"

# ---------------------------------------------------------------------------
# Defaults. Any of these can be overridden in config.json or via CLI args.
# A null port / api_key / model_id means "resolve from Strata at launch time".
# ---------------------------------------------------------------------------
DEFAULTS = {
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
    "kv_disk": "off",
    "draft_tokens": 3,
    "vram_reserve": "off",
    "lm_head_q6": True,
    "prefill_chunk": 512,
    "ple_io": "mmap",
    "lang": "zh-CN",
    "log_level": "INFO",
    "startup_delay_sec": 5,
    "extra_args": [],
}

# Command-line argument name -> config key. None values are ignored so that
# unspecified flags keep the config.json / Strata / default value.
ARG_TO_CONFIG_KEY = {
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
    "kv_disk": "kv_disk",
    "draft_tokens": "draft_tokens",
    "vram_reserve": "vram_reserve",
    "lm_head_q6": "lm_head_q6",
    "prefill_chunk": "prefill_chunk",
    "ple_io": "ple_io",
    "embed_host": "embed_host",
    "lang": "lang",
    "log_level": "log_level",
    "startup_delay": "startup_delay_sec",
}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse action and CLI overrides; every default is None so precedence stays explicit."""
    parser = argparse.ArgumentParser(
        description="Start, stop, restart, or inspect the Strata-compatible Seppia Qwen4 model server.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Precedence: CLI args > config.json > Strata configs > built-in defaults.",
    )
    parser.add_argument(
        "action", nargs="?", choices=["start", "stop", "restart", "status"], default=None,
        help="Service action (default: start).",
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
        help="Print the resolved Seppia command (API key redacted) or stop targets, and exit.",
    )

    endpoint = parser.add_argument_group("Endpoint and model")
    endpoint.add_argument("--host", help="Bind address (default: 127.0.0.1).")
    endpoint.add_argument("--port", type=int, help="Listening port (default: Strata shell-prefs.json, 7831).")
    endpoint.add_argument("--api-key", help="API key (default: Strata state.json serving.apiKey).")
    endpoint.add_argument("--model-id", help="Model name reported by the API (default: Strata model_name).")
    endpoint.add_argument("--model", help="Path to shard 1 of the UD-IQ4_XS GGUF.")
    endpoint.add_argument("--seppia-exe", help="Path to seppia.exe.")
    endpoint.add_argument("--startup-delay", type=int, help="Seconds to wait before launch (default: 5).")

    # Throughput-critical knobs established by the 18-round + 22-round tuning sweeps.
    perf = parser.add_argument_group("Throughput / memory tuning (tok/s critical)")
    perf.add_argument("--draft-tokens", type=int, help="MTP speculative draft tokens [1..16]; 3 = MTP-3.")
    perf.add_argument("--vram-budget", help="VRAM cap, e.g. 12gb, 16gb.")
    perf.add_argument("--vram-reserve", help="VRAM reserve, e.g. 256m, 128m, off (off maximises resident layers).")
    perf.add_argument("--quant", help="Runtime quant, e.g. kv=int8 or kv=seal2.")
    perf.add_argument("--ctx", help="Maximum context tokens, e.g. 1048576 (1M) or auto.")
    perf.add_argument("--kv-resident", help="Host-streamed sparse KV VRAM window in tokens, auto, or off.")
    perf.add_argument("--kv-host-budget", help="Pinned host-RAM KV parking budget, e.g. auto, 8gb, off.")
    perf.add_argument("--kv-disk", help="NVMe KV parking: off, auto, or a directory.")
    perf.add_argument("--prefill-chunk", type=int, help="Prompt tokens per prefill chunk; lower frees scratch VRAM.")
    perf.add_argument("--ple-io", choices=["ram", "mmap", "direct"],
                      help="PLE table loading mode: ram (fastest inference), mmap (fast load), direct.")
    perf.add_argument("--embed-host", action=argparse.BooleanOptionalAction, default=None,
                      help="Keep BF16 embedding table in pinned host RAM (default: on).")
    perf.add_argument("--lm-head-q6", action=argparse.BooleanOptionalAction, default=None,
                      help="Quantize lm_head to Q6 to free VRAM (default: on).")

    misc = parser.add_argument_group("Logging and extra flags")
    misc.add_argument("--lang", help="Built-in UI locale, e.g. zh-CN or en.")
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


def read_json(path: Path) -> dict:
    """Read a JSON file, returning an empty dict when missing or malformed."""
    try:
        with path.open("r", encoding="utf-8-sig") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as exc:
        print(f"[launcher] cannot read {path}: {exc}", file=sys.stderr)
        return {}


def load_config(config_path: Path) -> dict:
    """Merge built-in defaults with optional JSON config overrides."""
    cfg = dict(DEFAULTS)
    user_cfg = read_json(config_path)
    if user_cfg:
        cfg.update(user_cfg)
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
    return overrides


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
    """Report the same model name Strata used: qwen4-35b-a3b-compact."""
    if cfg.get("model_id"):
        return str(cfg["model_id"])
    model_cfg = read_json(STRATA_MODEL_CONFIG)
    return str(model_cfg.get("model_name") or "qwen4-35b-a3b-compact")


def build_command(cfg: dict, port: int, api_key: str, model_id: str) -> list[str]:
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
    if api_key:
        cmd.extend(["--api-key", api_key])
    # Extra free-form flags from config.json / --extra-arg are appended verbatim.
    cmd.extend(str(arg) for arg in (cfg.get("extra_args") or []))
    return cmd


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


def acquire_lock(handle) -> bool:
    """Prevent two launchers from starting Seppia at the same time."""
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
    try:
        return int(LOCK_FILE.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return 0


def list_processes() -> list[dict]:
    """List seppia / launcher processes via PowerShell CIM (no third-party deps)."""
    if os.name != "nt":
        return []
    ps = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -in @('seppia.exe','python.exe','pythonw.exe') } | "
        "Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=20, check=False,
        )
        if out.returncode != 0 or not out.stdout.strip():
            return []
        data = json.loads(out.stdout)
        return data if isinstance(data, list) else [data]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []


def find_targets(cfg: dict, port: int) -> tuple[list[int], list[int]]:
    """Return (seppia_pids, launcher_pids) belonging to this configured service."""
    model = str(cfg["model"]).lower().replace("/", "\\")
    here = str(HERE).lower().replace("/", "\\")
    port_token = f"--port {port}"
    our_scripts = ("seppia_service.py",)
    control_tokens = (" status", " stop", " restart", " --status", " --stop",
                      " --restart", " --dry-run", " --help")
    seppia_pids: list[int] = []
    launcher_pids: list[int] = []
    for proc in list_processes():
        name = str(proc.get("Name") or "").lower()
        cmd = str(proc.get("CommandLine") or "").lower().replace("/", "\\")
        pid = int(proc.get("ProcessId") or 0)
        if pid <= 0 or pid == os.getpid():
            continue
        if name == "seppia.exe":
            if port_token in cmd or model in cmd:
                seppia_pids.append(pid)
        elif name in ("python.exe", "pythonw.exe"):
            is_launcher = (
                any(script in cmd for script in our_scripts)
                and here in cmd
                and not any(token in cmd for token in control_tokens)
            )
            if is_launcher:
                launcher_pids.append(pid)
    # The lock holder is the authoritative launcher (including a running
    # "restart" command that temporarily holds the lock before starting).
    lock_pid = read_lock_pid()
    if lock_pid > 0 and is_pid_alive(lock_pid) and lock_pid not in launcher_pids:
        for proc in list_processes():
            if int(proc.get("ProcessId") or 0) == lock_pid:
                cmd = str(proc.get("CommandLine") or "").lower().replace("/", "\\")
                if any(script in cmd for script in our_scripts) and here in cmd:
                    launcher_pids.append(lock_pid)
                break
    return seppia_pids, launcher_pids


def taskkill(pid: int, force: bool) -> bool:
    """Terminate one PID with taskkill; return True when the command succeeded."""
    cmd = ["taskkill", "/F", "/PID", str(pid)] if force else ["taskkill", "/PID", str(pid)]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return res.returncode == 0


def stop_service(cfg: dict, host: str, port: int, api_key: str, model_id: str,
                 log=None, dry_run: bool = False) -> int:
    """Stop only this service's seppia/launcher processes and clear the lock."""
    seppia_pids, launcher_pids = find_targets(cfg, port)
    if dry_run:
        print(f"STOP targets: seppia={seppia_pids}, launcher={launcher_pids}, "
              f"port={host}:{port}, lock_pid={read_lock_pid()}")
        return 0
    if log is not None:
        write_log(log, "=" * 78)
        write_log(log, f"Stop requested (service PID {os.getpid()}, endpoint http://{host}:{port}/v1)")
    if not seppia_pids and not launcher_pids and not port_is_open(host, port):
        if log is not None:
            write_log(log, "Service already stopped; nothing to terminate.")
        print("Service already stopped.")
        return 0

    for pid in seppia_pids:
        if log is not None:
            write_log(log, f"Terminating Seppia PID {pid} (graceful)...")
        taskkill(pid, force=False)
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline and port_is_open(host, port):
        time.sleep(0.5)
    if port_is_open(host, port):
        for pid in seppia_pids:
            if is_pid_alive(pid):
                if log is not None:
                    write_log(log, f"Forcing termination of Seppia PID {pid}...")
                taskkill(pid, force=True)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and port_is_open(host, port):
        time.sleep(0.5)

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
        try:
            LOCK_FILE.unlink()
            if log is not None:
                write_log(log, f"Removed stale lock from PID {lock_pid}.")
        except OSError:
            pass

    stopped = not port_is_open(host, port)
    if log is not None:
        write_log(log, f"Stop {'complete' if stopped else 'INCOMPLETE'}: "
                       f"port {host}:{port} {'free' if stopped else 'still open'}.")
    print(f"Service {'stopped' if stopped else 'FAILED to stop'}: http://{host}:{port}/v1")
    return 0 if stopped else 1


def status_service(cfg: dict, host: str, port: int, api_key: str, model_id: str,
                   log=None, dry_run: bool = False) -> int:
    """Report live readiness, matching PIDs, and lock owner."""
    seppia_pids, launcher_pids = find_targets(cfg, port)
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
        "endpoint": url,
        "running": bool(info) or port_is_open(host, port),
        "model": info.get("id") if info else None,
        "state": info.get("state") if info else None,
        "max_model_len": info.get("max_model_len") if info else None,
        "seppia_pids": seppia_pids,
        "launcher_pids": launcher_pids,
        "lock_pid": lock_pid or None,
        "lock_alive": is_pid_alive(lock_pid) if lock_pid else False,
    }
    text = "STATUS " + json.dumps(summary, ensure_ascii=False)
    print(text)
    if log is not None:
        write_log(log, text)
    return 0 if summary["running"] else 3


def start_service(args: argparse.Namespace, cfg: dict, overrides: dict, port: int,
                  api_key: str, model_id: str, host: str, cmd: list[str],
                  redacted_cmd: str, log) -> int:
    """Start Seppia and wait for it to exit (regular foreground launcher mode)."""
    write_log(log, "=" * 78)
    write_log(log, "Session started (launcher PID %d)" % os.getpid())
    write_log(log, f"Config file: {args.config}")
    if overrides:
        write_log(log, "CLI overrides: " + ", ".join(f"{k}={v}" for k, v in overrides.items()))
    write_log(log, f"Resolved Strata endpoint: http://{host}:{port}/v1")
    write_log(log, f"Resolved model id: {model_id}")
    write_log(log, f"API key source: {'CLI/config.json' if cfg.get('api_key') else str(STRATA_STATE)}"
                   f" ({'present' if api_key else 'none'})")

    if not acquire_lock(log):
        return 0

    exe = Path(cfg["seppia_exe"])
    model = Path(cfg["model"])
    if not exe.is_file():
        write_log(log, f"ERROR: seppia executable not found: {exe}")
        release_lock()
        return 1
    if not model.is_file():
        write_log(log, f"ERROR: model file not found: {model}")
        release_lock()
        return 1

    if port_is_open(host, port):
        write_log(log, f"Port {host}:{port} is already in use; skipping duplicate server start.")
        release_lock()
        return 0

    delay = max(0, int(cfg.get("startup_delay_sec", 0)))
    if delay:
        write_log(log, f"Waiting {delay}s for the desktop/GPU session to settle...")
        time.sleep(delay)

    # Do not print the API key into the log file.
    write_log(log, "Command: " + redacted_cmd)
    write_log(log, f"Appending Seppia stdout/stderr to {LOG_FILE}")

    child = None

    def stop_child(signum, _frame):
        write_log(log, f"Received signal {signum}; terminating Seppia (PID "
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

    # Register graceful shutdown handlers so the GPU memory is released.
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
            cwd=str(exe.parent),
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        write_log(log, f"Seppia started (PID {child.pid}); waiting for it to exit.")
        while child.poll() is None:
            time.sleep(1)
        write_log(log, f"Seppia exited with code {child.returncode}.")
        return int(child.returncode)
    except OSError as exc:
        write_log(log, f"ERROR: failed to launch Seppia: {exc}")
        return 1
    finally:
        release_lock()
        write_log(log, "Session ended.")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config_path = Path(args.config)
    cfg = load_config(config_path)
    overrides = apply_cli_args(cfg, args)
    port = resolve_port(cfg)
    api_key = resolve_api_key(cfg)
    model_id = resolve_model_id(cfg)
    host = str(cfg["host"])
    cmd = build_command(cfg, port, api_key, model_id)
    redacted_cmd = " ".join(arg if arg != api_key else "<redacted>" for arg in cmd)

    if args.dry_run and args.action == "start":
        print(redacted_cmd)
        return 0

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # Append mode is essential: every start/stop adds to the same seppia_server.log.
    with LOG_FILE.open("a", encoding="utf-8", buffering=1) as log:
        if args.action == "status":
            return status_service(cfg, host, port, api_key, model_id, log, args.dry_run)
        if args.action == "stop":
            return stop_service(cfg, host, port, api_key, model_id, log, args.dry_run)
        if args.action == "restart":
            rc = stop_service(cfg, host, port, api_key, model_id, log, args.dry_run)
            if rc != 0 or args.dry_run:
                return rc
            write_log(log, "Restart: starting Seppia after clean stop.")
            return start_service(args, cfg, overrides, port, api_key, model_id,
                                 host, cmd, redacted_cmd, log)
        return start_service(args, cfg, overrides, port, api_key, model_id,
                             host, cmd, redacted_cmd, log)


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
