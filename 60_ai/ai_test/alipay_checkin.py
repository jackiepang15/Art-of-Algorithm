#!/usr/bin/env python3
"""Daily Alipay points check-in via phonedriver on an iPhone.

Path: 支付宝 → 我的 → 支付宝会员 → 签到领积分, whose shell labels are "Me" and
"Membership" while the membership pages inside the webviews stay Chinese.
Tapping the check-in control is the check-in: Alipay credits the points when
the page opens, so that page is never read, waited on, or scrolled — it is an
endless content feed, and phonedriver scrolls to search for missing text.

Prerequisites:
1. phonedriver is installed and configured, and ``phonedriver doctor`` passes.
2. The iPhone is unlocked, connected to the computer, and Alipay is signed in.
3. The app UI language matches the entry labels used in this script.

Examples:
    python alipay_checkin.py --dry-run
    python alipay_checkin.py
    python alipay_checkin.py --device 00008140-001405293A02801C

The script only taps check-in controls. Lottery, redemption, top-up, and
payment buttons are never touched, and ``--autonomous`` is never passed.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Sequence


APP_ID = "com.alipay.iphoneclient"
LEASE_RETRIES = 6
LEASE_RETRY_DELAY = 3

# Standing orders: phonedriver taps one of these when it interrupts an action
# (a splash ad, a first screen, a system alert), so dismissing one costs no
# snapshot and no second process.
EXPECT_ORDERS = (
    'dismiss:"跳过广告"',
    'dismiss:"跳过"',
    'dismiss:"Skip"',
    'dismiss:"关闭"',
    'dismiss:"我知道了"',
    "alerts:deny",
)
# "device ios:... is leased by session alipay-checkin-1234"
_LEASE_HOLDER_RE = re.compile(r"leased by session (\S+)")


@dataclass(frozen=True)
class Flow:
    key: str
    title: str
    app_id: str
    # Each step runs as its own phonedriver process: a "wait" only succeeds on
    # the page that really shows the text, and the next tap happens only after
    # that, so no step can report success from a page the flow never reached.
    steps: tuple[str, ...]


FLOW = Flow(
    key="alipay-member",
    title="支付宝 → 我的(Me) → 支付宝会员(Membership) → 签到领积分",
    app_id=APP_ID,
    # The shell follows the app language (English here) while the membership
    # pages inside its webviews stay Chinese, so both appear below.
    steps=(
        "wait Me",
        "tap Me",
        "wait Membership",
        "tap Membership",
        "wait 签到",
        "tap 244,284",
    ),
)


class CheckinError(RuntimeError):
    pass


class _Tee:
    """Mirror writes to several streams, skipping any that are unavailable.

    A Scheduled Task starts this script without a console, where sys.stdout can
    be None; writes must still reach the log file.
    """

    def __init__(self, *streams: object) -> None:
        self._streams = [stream for stream in streams if stream is not None]

    def write(self, data: str) -> int:
        for stream in self._streams:
            stream.write(data)  # type: ignore[attr-defined]
            stream.flush()  # type: ignore[attr-defined]
        return len(data)

    def flush(self) -> None:
        for stream in self._streams:
            stream.flush()  # type: ignore[attr-defined]


def _open_log(log_dir: Path):
    """Open the script's log in append mode; runs from different days share it."""
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "alipay_checkin.log"
    handle = path.open("a", encoding="utf-8", buffering=1)
    return path, handle


def _result_output(result: subprocess.CompletedProcess[str]) -> str:
    return "\n".join(
        part.strip() for part in (result.stdout, result.stderr) if part and part.strip()
    )


def _kill_tree(process: subprocess.Popen) -> None:
    """Kill the whole tree: the npm shim spawns node, which spawns the binary.

    Killing only the shim leaves phonedriver.exe running and holding the device
    lease, which blocks every later run until it exits.
    """
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
        )
    else:
        process.kill()


class PhoneDriver:
    def __init__(self, device: str | None, timeout: float, verbose: bool = False):
        executable = shutil.which("phonedriver")
        if not executable:
            raise CheckinError(
                "未找到 phonedriver。请先完成安装配置，并确认 phonedriver doctor 通过。"
            )
        self.executable = executable
        self.device = device
        self.timeout = timeout
        self.verbose = verbose
        self.session = f"alipay-checkin-{os.getpid()}"

    def _invoke(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        try:
            # The first launch after the runner has been idle can take over a
            # minute, so keep a generous headroom above the per-step timeout.
            stdout, stderr = process.communicate(timeout=self.timeout + 120)
        except subprocess.TimeoutExpired:
            _kill_tree(process)
            process.communicate()
            raise
        return subprocess.CompletedProcess(
            command, process.returncode, stdout, stderr
        )

    def _run(
        self, args: Sequence[str], *, check: bool = True, timeout: float | None = None
    ) -> subprocess.CompletedProcess[str]:
        command = [self.executable]
        if self.device:
            command.extend(("--device", self.device))
        command.extend(("--session", self.session))
        if args[0] not in ("screenshot", "release"):
            command.extend(
                ("--timeout", str(round((self.timeout if timeout is None else timeout) * 1000)))
            )
            for order in EXPECT_ORDERS:
                command.extend(("--expect", order))
        command.extend(args)

        if self.verbose:
            print("    命令:", subprocess.list2cmdline(command))

        for attempt in range(1, LEASE_RETRIES + 1):
            try:
                result = self._invoke(command)
            except subprocess.TimeoutExpired as exc:
                raise CheckinError(f"命令超时：phonedriver {' '.join(args)}") from exc
            except OSError as exc:
                raise CheckinError(f"无法运行 phonedriver：{exc}") from exc

            output = _result_output(result)
            retry_reason = None
            if "is leased by" in output:
                # A crashed earlier run can hold the device lease for a while.
                retry_reason = "设备租约被占用"
            elif "waiting for the runner" in output:
                # The XCUITest runner can hang after the phone has been idle; a
                # fresh command usually revives it.
                retry_reason = "runner 未响应"
            if result.returncode != 0 and retry_reason and attempt < LEASE_RETRIES:
                if retry_reason == "设备租约被占用":
                    # Our own crashed run is the only possible holder here, so
                    # drop its lease instead of waiting for the idle timeout.
                    holder = _LEASE_HOLDER_RE.search(output)
                    if holder:
                        self._release_foreign(holder.group(1))
                print(f"    {retry_reason}，{LEASE_RETRY_DELAY} 秒后重试（{attempt}/{LEASE_RETRIES}）")
                time.sleep(LEASE_RETRY_DELAY)
                continue
            break

        if self.verbose and output:
            print("    输出:", output[:2000])
        if check and result.returncode != 0:
            raise CheckinError(
                f"phonedriver {args[0]} 失败（退出码 {result.returncode}）：\n{output}"
            )
        return result

    def _release_foreign(self, session: str) -> None:
        """Drop a lease left behind by a crashed run instead of waiting it out."""
        env = dict(os.environ, PHONEDRIVER_SESSION=session)
        subprocess.run(
            [self.executable, "release"],
            capture_output=True,
            env=env,
            check=False,
        )
        print(f"    释放残留会话：{session}")

    def launch(self, app_id: str) -> None:
        """Start the app from its first screen."""
        self._run(("launch", app_id, "--restart"))

    def run_step(self, step: str) -> tuple[bool, str]:
        """Run one configured step as its own phonedriver process.

        A step is a single batch instruction such as ``wait X`` or ``tap X``;
        keeping it separate means its result is real before the next one runs.
        """
        result = self._run(("batch", step), check=False)
        return result.returncode == 0, _result_output(result)

    def failure_diagnostics(self, flow_key: str) -> str:
        directory = Path(tempfile.gettempdir()) / "alipay_checkin"
        directory.mkdir(parents=True, exist_ok=True)
        stem = f"{datetime.now():%Y%m%d_%H%M%S}_{flow_key}"

        snapshot_result = self._run(("snapshot", "--pixels"), check=False)
        snapshot_path = directory / f"{stem}.txt"
        snapshot_path.write_text(_result_output(snapshot_result), encoding="utf-8")
        messages = [f"屏幕元素：{snapshot_path}"]

        screenshot_path = directory / f"{stem}.png"
        screenshot_result = self._run(
            ("screenshot", "-o", str(screenshot_path)), check=False
        )
        if screenshot_result.returncode == 0:
            messages.append(f"屏幕截图：{screenshot_path}")
        else:
            messages.append(f"截图失败：{_result_output(screenshot_result)}")
        return "\n".join(messages)

    def run_batch(self, flow: Flow) -> tuple[bool, str]:
        """Run the flow's steps as one phonedriver process.

        The steps are the same ones the step mode runs, waits included, so a
        page that never shows still fails the batch at that wait. One process
        only saves the start-up each separate command pays.
        """
        result = self._run(("batch", *flow.steps), check=False)
        return result.returncode == 0, _result_output(result)

    def close(self) -> None:
        try:
            self._run(("release",), check=False)
        except CheckinError:
            pass


def run_flow(driver: PhoneDriver, flow: Flow, *, step_mode: bool = False) -> str:
    """Launch the app, then run the flow's steps.

    By default the steps run as one phonedriver batch, which is faster; with
    step_mode each step is its own process, which tells exactly where a flow
    stopped. Either way a failed wait fails the task, so the screen is never
    reported as checked in unless its check-in control really was reached.
    """
    print(f"\n[{flow.key}] {flow.title}")
    driver.launch(flow.app_id)
    if step_mode:
        for step in flow.steps:
            ok, output = driver.run_step(step)
            if not ok:
                first = output.splitlines()[:1]
                raise CheckinError(f"步骤失败（{step}）：{first}")
            print(f"    步骤：{step}")
    else:
        ok, output = driver.run_batch(flow)
        if not ok:
            first = output.splitlines()[:1]
            raise CheckinError(f"batch 中断：{first}")
        for step in flow.steps:
            print(f"    步骤：{step}")
    return "签到成功（已点击签到）"


def print_dry_run(flows: Sequence[Flow]) -> None:
    for index, flow in enumerate(flows, 1):
        print(f"{index}. {flow.title}")
        print(f"   启动：{flow.app_id} --restart")
        for step in flow.steps:
            print(f"   步骤：{step}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="使用 phonedriver 完成支付宝会员的每日签到。",
        epilog=(
            "示例：\n"
            "  python alipay_checkin.py --dry-run\n"
            "  python alipay_checkin.py\n"
            "  python alipay_checkin.py --device 00008140-001405293A02801C"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--device", help="phonedriver 设备 id；只有一台设备时可省略")
    parser.add_argument(
        "--timeout", type=float, default=15, help="每步查找/等待秒数，默认 15"
    )
    parser.add_argument("--dry-run", action="store_true", help="只打印流程，不操作手机")
    parser.add_argument(
        "--step",
        action="store_true",
        help="逐步执行每一步（调试用，比默认的 batch 慢）",
    )
    parser.add_argument("--verbose", action="store_true", help="打印 phonedriver 命令及输出")
    parser.add_argument("--log-dir", type=Path, help="日志目录，默认脚本目录下的 logs")
    parser.add_argument("--no-log", action="store_true", help="不写日志文件")
    return parser


def _execute(args: argparse.Namespace, flows: Sequence[Flow]) -> int:
    try:
        driver = PhoneDriver(args.device, args.timeout, args.verbose)
    except CheckinError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    results: dict[str, str] = {}
    failed = 0
    try:
        for flow in flows:
            started = time.monotonic()
            try:
                results[flow.key] = run_flow(driver, flow, step_mode=args.step)
                print(f"    结果：{results[flow.key]}")
            except CheckinError as exc:
                failed += 1
                results[flow.key] = f"失败：{exc}"
                print(f"    失败：{exc}", file=sys.stderr)
                try:
                    print("    " + driver.failure_diagnostics(flow.key), file=sys.stderr)
                except (CheckinError, OSError) as diagnostic_error:
                    print(f"    无法保存失败现场：{diagnostic_error}", file=sys.stderr)
            finally:
                print(f"    耗时：{time.monotonic() - started:.1f}s")
    except KeyboardInterrupt:
        print("\n用户中断。", file=sys.stderr)
        return 130
    finally:
        driver.close()

    print("\n====== 签到汇总 ======")
    for flow in flows:
        print(f"{flow.key:13s} {results.get(flow.key, '未运行')}")
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout 必须大于 0")

    flows = (FLOW,)
    if args.dry_run:
        print_dry_run(flows)
        return 0

    log_handle = None
    original_stdout, original_stderr = sys.stdout, sys.stderr
    if not args.no_log:
        log_dir = args.log_dir or Path(__file__).resolve().parent / "logs"
        try:
            log_path, log_handle = _open_log(log_dir)
        except OSError as exc:
            print(f"警告：无法创建日志文件（{exc}），本次不记录日志。", file=sys.stderr)
        else:
            sys.stdout = _Tee(log_handle, original_stdout)  # type: ignore[assignment]
            sys.stderr = _Tee(log_handle, original_stderr)  # type: ignore[assignment]
            print(f"日志：{log_path}")

    try:
        print(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} 开始 =====")
        code = _execute(args, flows)
        print(f"===== {datetime.now():%Y-%m-%d %H:%M:%S} 结束，退出码 {code} =====")
        return code
    finally:
        sys.stdout, sys.stderr = original_stdout, original_stderr
        if log_handle is not None:
            log_handle.close()


if __name__ == "__main__":
    sys.exit(main())
