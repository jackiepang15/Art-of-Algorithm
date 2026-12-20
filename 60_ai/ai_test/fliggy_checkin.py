#!/usr/bin/env python3
"""Daily Fliggy check-in across four endpoints via phonedriver on an iPhone.

Prerequisites:
1. phonedriver is installed and configured, and ``phonedriver doctor`` passes.
2. The iPhone is unlocked, connected to the computer, and all four apps are signed in.
3. The app UI language matches the entry labels used in this script.

Examples:
    python fliggy_checkin.py --dry-run
    python fliggy_checkin.py
    python fliggy_checkin.py --only fliggy taobao
    python fliggy_checkin.py --device 00008140-001405293A02801C

Each endpoint is an independent batch of phonedriver steps: the navigation and
the check-in tap run as one process, and the tap is the check-in, so no page is
read again to confirm it. A missing control is reported as a failure.

A Windows Scheduled Task that runs this script daily at 00:00 can be created with
``setup_scheduled_task.py`` in the same directory.

The Alipay endpoint only performs check-in. "1里程夺宝" (1-mile lottery) may
consume miles, so this script never taps lottery, raffle, or payment buttons and
never passes --autonomous.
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


LEASE_RETRIES = 6
LEASE_RETRY_DELAY = 3
# A launch without --restart answers in seconds, so the direct probe gives the
# page only this long before the full batch takes over.
DIRECT_TIMEOUT = 4

# Standing orders: phonedriver taps one of these when it interrupts an action
# (a splash ad, a first screen, a system alert, WeChat's own error page), so
# dismissing one costs no snapshot and no second process.
EXPECT_ORDERS = (
    'dismiss:"跳过广告"',
    'dismiss:"跳过"',
    'dismiss:"Skip"',
    'dismiss:"关闭"',
    'dismiss:"我知道了"',
    'dismiss:"Next"',
    'dismiss:"Cancel"',
    'dismiss:"Enter WeChat"',
    "alerts:deny",
)
# "device ios:... is leased by session fliggy-checkin-1234"
_LEASE_HOLDER_RE = re.compile(r"leased by session (\S+)")


@dataclass(frozen=True)
class Flow:
    key: str
    title: str
    app_id: str
    # Every endpoint owns its batch: the whole navigation plus the check-in tap
    # runs as one phonedriver process, without a read between the steps.
    batch: tuple[str, ...]
    # When the app is left on its check-in page, a launch without --restart
    # reopens that page, so these steps tap it without any navigation.
    direct: tuple[str, ...] = ()


FLOWS = {
    "fliggy": Flow(
        key="fliggy",
        title="飞猪旅行 → 我的 → 我的里程 → 签到领里程",
        app_id="com.taobao.travel",
        # The check-in control sits at the same point whether it reads
        # "签到领里程" or "明日签到", so it is tapped by point.
        batch=("wait 我的", "tap 我的", "tap 我的里程", "wait 签到", "tap 197,176"),
        direct=("wait 签到", "tap 197,176"),
    ),
    "alipay": Flow(
        key="alipay",
        title="Alipay → Fliggy Hotel → 我的 → 我的里程 → 签到领里程",
        app_id="com.alipay.iphoneclient",
        batch=(
            'wait "Fliggy Hotel"',
            'tap "Fliggy Hotel"',
            "tap 我的",
            "tap 我的里程",
            "wait 签到",
            "tap 298,225",
        ),
        direct=("wait 签到", "tap 298,225"),
    ),
    "taobao": Flow(
        key="taobao",
        title="淘宝 → 飞猪 → 里程签到 → 签到领里程",
        app_id="com.taobao.taobao4iphone",
        # The icon group cannot be targeted individually, so 里程签到 is tapped
        # by point. Both waits matter: the channel page must be loaded before
        # the point is tapped, and "我的里程" must be on screen before the
        # check-in point is tapped, or a blind tap lands on the channel page.
        # There is no direct path: the home page also shows "红包签到", so a
        # restored page cannot prove that the mileage page is open.
        batch=(
            "wait 飞猪",
            "tap 飞猪",
            "wait 里程",
            "tap 350,270",
            "wait 我的里程",
            "wait 签到",
            "tap 196,290",
        ),
    ),
    "wechat": Flow(
        key="wechat",
        title="WeChat → 下拉 → 飞猪 → 我的 → 我的里程 → 签到领里程",
        app_id="com.tencent.xin",
        # Only the launcher swipe and the panel tap are read: the mini program
        # tab bar, the mileage card and the check-in control sit at fixed points.
        # The mini program restores its last scroll position, which can leave
        # the check-in card above the viewport, so the page is scrolled back up
        # before the control is expected.
        batch=(
            "swipe down --distance 0.7",
            "tap 飞猪",
            "tap 354,804",
            "tap 169,305",
            "scroll up --max 3",
            "wait 签到",
            "tap 196,168",
        ),
        direct=(
            "wait 里程福利中心",
            "scroll up --max 3",
            "wait 签到",
            "tap 196,168",
        ),
    ),
}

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
    path = log_dir / "fliggy_checkin.log"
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
        self.session = f"fliggy-checkin-{os.getpid()}"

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

    def direct_checkin(self, flow: "Flow") -> tuple[bool, str]:
        """Tap the check-in control on the page the app was left on.

        A launch without --restart keeps that page, so a check-in that is
        already open costs one read and one tap instead of a navigation.
        """
        result = self._run(
            ("batch", f"launch {flow.app_id}", *flow.direct),
            check=False,
            timeout=DIRECT_TIMEOUT,
        )
        return result.returncode == 0, _result_output(result)

    def batch_navigate(self, flow: "Flow") -> tuple[bool, str]:
        """Run launch plus the endpoint's own batch as one process.

        One process skips the start-up and the settle wait that separate
        commands each pay, and phonedriver prints the screen it ended on: the
        caller reads that screen for the result instead of paying for another
        snapshot.
        """
        steps = (f"launch {flow.app_id} --restart", *flow.batch)
        result = self._run(("batch", *steps), check=False)
        return result.returncode == 0, _result_output(result)

    def failure_diagnostics(self, flow_key: str) -> str:
        directory = Path(tempfile.gettempdir()) / "fliggy_checkin"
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


def run_flow(driver: PhoneDriver, flow: Flow) -> str:
    """Tap the check-in control; a completed tap is a completed check-in.

    The page is never read again to confirm: the tap is the check-in, and a
    missing control is a failure, so nothing is retried or navigated twice.
    """
    print(f"\n[{flow.key}] {flow.title}")
    if flow.direct:
        ok, output = driver.direct_checkin(flow)
        if ok:
            print("    极速路径：直接点击签到")
            return "签到成功（已点击签到）"
    ok, output = driver.batch_navigate(flow)
    if ok:
        print("    快速路径：batch 一次完成导航与签到")
        return "签到成功（已点击签到）"
    raise CheckinError(f"未找到签到入口：{output.splitlines()[:1]}")


def print_dry_run(flows: Sequence[Flow]) -> None:
    for index, flow in enumerate(flows, 1):
        print(f"{index}. {flow.title}")
        print(f"   启动：{flow.app_id} --restart")
        for step in flow.batch:
            print(f"   步骤：{step}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="使用 phonedriver 完成飞猪四个入口的签到。",
        epilog=(
            "示例：\n"
            "  python fliggy_checkin.py --dry-run\n"
            "  python fliggy_checkin.py --only fliggy taobao\n"
            "  python fliggy_checkin.py --device 00008140-001405293A02801C"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--only",
        nargs="+",
        choices=tuple(FLOWS),
        metavar="ENDPOINT",
        help=f"只运行指定入口：{', '.join(FLOWS)}；默认全部运行",
    )
    parser.add_argument("--device", help="phonedriver 设备 id；只有一台设备时可省略")
    parser.add_argument(
        "--timeout", type=float, default=15, help="每步查找/等待秒数，默认 15"
    )
    parser.add_argument("--dry-run", action="store_true", help="只打印流程，不操作手机")
    parser.add_argument("--verbose", action="store_true", help="打印 phonedriver 命令及输出")
    parser.add_argument(
        "--log-dir",
        type=Path,
        help="日志目录，默认脚本目录下的 logs",
    )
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
                results[flow.key] = run_flow(driver, flow)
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
        print(f"{flow.key:8s} {results.get(flow.key, '未运行')}")
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout 必须大于 0")

    flows = [FLOWS[key] for key in (args.only or FLOWS)]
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
