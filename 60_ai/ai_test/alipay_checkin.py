#!/usr/bin/env python3
"""Daily Alipay points check-in via phonedriver on an iPhone.

Path: 支付宝 → 我的 → 支付宝会员 → 签到领积分, whose on-screen labels are
"Me" and "Membership" while the membership pages inside the webviews stay
Chinese. Tapping the tile is the check-in: Alipay credits the points when the
page opens, so that page is never read, waited on, or scrolled — it is an
endless content feed, and phonedriver scrolls to search for missing text.

Prerequisites:
1. phonedriver is installed and configured, and ``phonedriver doctor`` passes.
2. The iPhone is unlocked, connected to the computer, and Alipay is signed in.
3. The app UI language matches the entry labels used in this script.

Examples:
    python alipay_checkin.py --dry-run
    python alipay_checkin.py
    python alipay_checkin.py --no-fast
    python alipay_checkin.py --device 00008140-001405293A02801C

The script only taps check-in controls. Lottery, redemption, top-up, and
payment buttons are never touched, and ``--autonomous`` is never passed.
"""

from __future__ import annotations

import argparse
import json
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
# The Alipay shell follows the app language (English here) while the
# membership pages inside its webviews stay Chinese, so every entry lists both.
CHECKIN_LABELS = ("签到领积分",)
# Tapping the tile is the check-in: Alipay credits the points when the page
# opens. Nothing below that page is read or tapped, because it is an endless
# content feed and phonedriver scrolls to search for text it cannot see.

LEASE_RETRIES = 6
LEASE_RETRY_DELAY = 3

# Splash ads expose a skip control; the label often carries a countdown ("跳过 3").
SPLASH_LABELS = ("跳过", "跳过广告", "Skip", "skip")
# Ordinary dialogs are dismissed by one of these labels, never by their CTA.
POPUP_DISMISS_LABELS = (
    "关闭",
    "我知道了",
    "下次再说",
    "暂不",
    "以后再说",
    "不再提示",
    "不允许",
    "拒绝",
    "Reject",
)
# "device ios:... is leased by session alipay-checkin-1234"
_LEASE_HOLDER_RE = re.compile(r"leased by session (\S+)")


@dataclass(frozen=True)
class Flow:
    key: str
    title: str
    app_id: str
    steps: tuple[tuple[str, ...], ...]


# The first label of each step is the one the batch taps; the rest are
# fallbacks for the one-by-one flow, used when the batch cannot finish.
FLOW = Flow(
    key="alipay-member",
    title="支付宝 → 我的(Me) → 支付宝会员(Membership) → 签到领积分",
    app_id=APP_ID,
    steps=(
        ("Me", "我的"),
        ("Membership", "支付宝会员", "会员中心"),
        CHECKIN_LABELS,
    ),
)

_REF_RE = re.compile(r"(@e\d+)\b")
_QUOTED_RE = re.compile(r'"(?:\\.|[^"\\])*"')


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


def _decode_quoted(token: str) -> str:
    try:
        return json.loads(token)
    except json.JSONDecodeError:
        return token[1:-1]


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


def _screen_elements(screen: str) -> list[tuple[str, tuple[str, ...]]]:
    elements = []
    for line in screen.splitlines():
        ref_match = _REF_RE.search(line)
        if not ref_match:
            continue
        texts = tuple(_decode_quoted(item).strip() for item in _QUOTED_RE.findall(line))
        if texts:
            elements.append((ref_match.group(1), texts))
    return elements


def _find_ref_containing(screen: str, needle: str) -> str | None:
    """Return the ref of the first element whose text contains needle."""
    folded = needle.casefold()
    for ref, texts in _screen_elements(screen):
        if any(folded in text.casefold() for text in texts):
            return ref
    return None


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
        self.last_tap_output = ""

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
        self, args: Sequence[str], *, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        command = [self.executable]
        if self.device:
            command.extend(("--device", self.device))
        command.extend(("--session", self.session))
        if args[0] not in ("screenshot", "release"):
            command.extend(("--timeout", str(round(self.timeout * 1000))))
        command.extend(args)

        if self.verbose:
            print("    命令:", subprocess.list2cmdline(command))
        started = time.monotonic()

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

        if self.verbose:
            print(f"    用时：{time.monotonic() - started:.1f}s")
            if output:
                print("    输出:", output[:2000])
        if check and result.returncode != 0:
            raise CheckinError(
                f"phonedriver {args[0]} 失败（退出码 {result.returncode}）：\n{output}"
            )
        return result

    def launch(self, app_id: str) -> None:
        self._run(("launch", app_id, "--restart"))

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

    def snapshot(self) -> str:
        result = self._run(("snapshot", "--pixels"))
        return _result_output(result)

    def batch_navigate(self, flow: Flow) -> bool:
        """Run the whole navigation as one phonedriver process.

        ``batch`` skips the per-step settle wait that separate commands pay, so
        the launch and the three taps cost one process instead of four. It
        stops at the first step that fails, which falls back to ``click_any``.
        """
        args = ["batch", f"launch {flow.app_id} --restart"]
        args.extend(f"tap {labels[0]}" for labels in flow.steps)
        result = self._run(args, check=False)
        if result.returncode != 0:
            print(f"    batch 中断：{_result_output(result).splitlines()[:1]}")
            return False
        return True

    def click_any(self, labels: Sequence[str]) -> str:
        deadline = time.monotonic() + self.timeout
        tap_errors: list[str] = []

        while True:
            for label in labels:
                # Let phonedriver locate the text directly; a WebView full-text
                # node ref may cover only a single icon, so tapping by ref is unsafe.
                result = self._run(("tap", label), check=False)
                output = _result_output(result)
                if result.returncode != 0 and "elements match" in output:
                    # Several entries can share the same text; only disambiguate
                    # exact text duplicates.
                    for ref, texts in _screen_elements(self.snapshot()):
                        if label in texts:
                            result = self._run(("tap", ref), check=False)
                            output = _result_output(result)
                            break
                if result.returncode == 0:
                    print(f"    点击：{label}")
                    self.last_tap_output = output
                    return label
                tap_errors.append(f"{label}: {output[:500]}")

            if time.monotonic() >= deadline:
                break
            time.sleep(0.35)

        message = f"未找到可点击入口：{' / '.join(labels)}"
        if tap_errors:
            message += "\n最近一次点击错误：" + tap_errors[-1]
        raise CheckinError(message)

    def settle_entry(self, screen: str) -> str:
        """Clear whatever covers the just-opened page, reusing one tree read.

        Handles a splash ad or a system/promo dialog by label; a page without
        one is left untouched.
        """
        for label in (*SPLASH_LABELS, *POPUP_DISMISS_LABELS):
            ref = _find_ref_containing(screen, label)
            if ref:
                self._run(("tap", ref), check=False)
                print(f"    关闭遮挡层：{label}")
                return self.snapshot()
        return screen

    def launch_and_settle(self, app_id: str) -> str:
        """Launch and return the first screen with any splash ad already skipped."""
        self.launch(app_id)
        return self.settle_entry(self.snapshot())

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

    def close(self) -> None:
        try:
            self._run(("release",), check=False)
        except CheckinError:
            pass


def run_flow(driver: PhoneDriver, flow: Flow, *, fast: bool = True) -> str:
    print(f"\n[{flow.key}] {flow.title}")
    if fast and driver.batch_navigate(flow):
        # The batch ends on the check-in page, which is the check-in itself.
        print("    快速路径：batch 一次完成导航")
        return "签到成功（已进入签到页）"

    if fast:
        print("    batch 未走完，回退逐条点击")
    driver.launch_and_settle(flow.app_id)
    for labels in flow.steps[:-1]:
        driver.click_any(labels)
        # Each destination can greet us with a promo or permission dialog; the
        # tap command already returned that destination's screen.
        driver.settle_entry(driver.last_tap_output)
    # The last step is the check-in itself. Its page is never read, waited on
    # or scrolled: it is an endless feed, and the points are credited on entry.
    driver.click_any(flow.steps[-1])
    return "签到成功（已点击签到领积分）"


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
    parser.add_argument("--verbose", action="store_true", help="打印 phonedriver 命令及输出")
    parser.add_argument("--log-dir", type=Path, help="日志目录，默认脚本目录下的 logs")
    parser.add_argument("--no-log", action="store_true", help="不写日志文件")
    parser.add_argument(
        "--no-fast",
        action="store_true",
        help="不走 batch，直接逐条点击（每次点击都等页面停下）",
    )
    return parser


def print_dry_run(flow: Flow) -> None:
    print(f"1. {flow.title}")
    print(f"   启动：{flow.app_id} --restart")
    for labels in flow.steps:
        print(f"   点击：{' / '.join(labels)}")


def _execute(args: argparse.Namespace, flow: Flow) -> int:
    try:
        driver = PhoneDriver(args.device, args.timeout, args.verbose)
    except CheckinError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    started = time.monotonic()
    try:
        result = run_flow(driver, flow, fast=not args.no_fast)
    except CheckinError as exc:
        print(f"    失败：{exc}", file=sys.stderr)
        try:
            print("    " + driver.failure_diagnostics(flow.key), file=sys.stderr)
        except (CheckinError, OSError) as diagnostic_error:
            print(f"    无法保存失败现场：{diagnostic_error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n用户中断。", file=sys.stderr)
        return 130
    finally:
        print(f"    耗时：{time.monotonic() - started:.1f}s")
        driver.close()

    print(f"    结果：{result}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout 必须大于 0")

    if args.dry_run:
        print_dry_run(FLOW)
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
        code = _execute(args, FLOW)
        print(f"===== {datetime.now():%Y-%m-%d %H:%M:%S} 结束，退出码 {code} =====")
        return code
    finally:
        sys.stdout, sys.stderr = original_stdout, original_stderr
        if log_handle is not None:
            log_handle.close()


if __name__ == "__main__":
    sys.exit(main())
