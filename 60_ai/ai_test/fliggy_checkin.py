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

A Windows Scheduled Task that runs this script daily at 00:00 can be created with
``setup_scheduled_task.py`` in the same directory.

The Alipay endpoint only performs check-in. "1里程夺宝" (1-mile lottery) may
consume miles, so this script never taps lottery, raffle, or payment buttons and
never passes --autonomous.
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


SIGNIN_LABELS = ("签到领", "签到领里程", "立即签到", "今日签到", "点击签到", "签到")
DONE_EXACT_LABELS = {"已签到", "今日已签到", "今日已领取", "已完成"}
DONE_SUBSTRINGS = ("签到成功", "今日已签到", "领取成功", "明日再来", "明日签到", "已连签")

LEASE_RETRIES = 6
LEASE_RETRY_DELAY = 3
# Recorded navigation steps, replayed as one process; kept under the ignored logs/.
STEPS_DIR = Path(__file__).resolve().parent / "logs" / "steps"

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
# Shown by Taobao when the session was logged out.
LOGIN_PAGE_MARKER = "选择账号登录"
# "device ios:... is leased by session fliggy-checkin-1234"
_LEASE_HOLDER_RE = re.compile(r"leased by session (\S+)")


@dataclass(frozen=True)
class Flow:
    key: str
    title: str
    app_id: str
    steps: tuple[tuple[str, ...], ...]
    point_steps: tuple[tuple[str, int, int], ...] = ()
    pull_down_first: bool = False
    return_to_top: bool = False
    # A full-screen promo overlay can appear after this step and swallow taps;
    # ad_close_point is where its close button sits on a 393x852pt screen.
    ad_after_label: str | None = None
    ad_before_label: str | None = None
    ad_close_point: tuple[int, int] | None = None
    # Best-effort label that returns a mini program to its home page on entry.
    home_label: str | None = None
    # Text of the launcher panel; it must disappear for the app to have opened.
    entry_absent: str | None = None


FLOWS = {
    "fliggy": Flow(
        key="fliggy",
        title="飞猪旅行 → 我的 → 我的里程 → 签到领里程",
        app_id="com.taobao.travel",
        steps=(("我的",), ("我的里程", "里程")),
        # The profile page shows a full-screen promo whose close button sits here.
        ad_after_label="我的",
        ad_close_point=(196, 652),
    ),
    "alipay": Flow(
        key="alipay",
        title="Alipay → Fliggy Hotel → 我的 → 我的里程 → 签到领里程",
        app_id="com.alipay.iphoneclient",
        steps=(
            ("Fliggy Hotel", "飞猪酒店"),
            ("我的",),
            ("我的里程", "里程"),
        ),
    ),
    "taobao": Flow(
        key="taobao",
        title="淘宝 → 飞猪 → 里程签到 → 签到领里程",
        app_id="com.taobao.taobao4iphone",
        steps=(("飞猪",), ("里程签到",)),
        # The icon group cannot be targeted individually, so 里程签到 is tapped by
        # point; the channel page must finish loading first.
        point_steps=(("里程签到", 358, 296),),
    ),
    "wechat": Flow(
        key="wechat",
        title="WeChat → 下拉 → 飞猪 → 我的 → 我的里程 → 签到领里程",
        app_id="com.tencent.xin",
        steps=(("飞猪", "飞猪,", "飞猪旅行"), ("我的",), ("我的里程", "里程")),
        pull_down_first=True,
        return_to_top=True,
        # The mini program reopens on whatever page it was left on; go home first.
        home_label="Back to Home",
        entry_absent="Search Mini Programs",
        # A "飞猪会员惊喜红包" overlay can cover the bottom bar after entry.
        ad_close_point=(196, 652),
    ),
}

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
    """Open today's log file in append mode, or return None when logging is off."""
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"checkin_{datetime.now():%Y%m%d}.log"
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


def _has_overlay(screen: str) -> bool:
    """A promo overlay shows up as an extra unlabeled webview on a native page."""
    for line in screen.splitlines():
        stripped = line.strip()
        if stripped.endswith("webview") and _REF_RE.search(stripped):
            return True
    return False


def _find_ref_containing(screen: str, needle: str) -> str | None:
    """Return the ref of the first element whose text contains needle."""
    folded = needle.casefold()
    for ref, texts in _screen_elements(screen):
        if any(folded in text.casefold() for text in texts):
            return ref
    return None


def _done_text(screen: str) -> str | None:
    for _ref, texts in _screen_elements(screen):
        for text in texts:
            if text in DONE_EXACT_LABELS:
                return text
            for marker in DONE_SUBSTRINGS:
                if marker in text:
                    return marker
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
        self.session = f"fliggy-checkin-{os.getpid()}"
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
        if args[0] != "screenshot":
            command.extend(("--timeout", str(round(self.timeout * 1000))))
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

    def swipe_down(self) -> None:
        self._run(("swipe", "down", "--distance", "0.7"))

    def replay_steps(self, flow: "Flow") -> bool:
        """Run the recorded navigation as one process; False means fall back."""
        path = STEPS_DIR / f"{flow.key}.steps"
        if not path.exists():
            return False
        result = self._run(("replay", str(path)), check=False)
        if result.returncode != 0:
            print(f"    步骤播放中断：{_result_output(result).splitlines()[:1]}")
            return False
        return True

    def save_steps(self, flow: "Flow") -> None:
        STEPS_DIR.mkdir(parents=True, exist_ok=True)
        path = STEPS_DIR / f"{flow.key}.steps"
        result = self._run(("save", str(path)), check=False)
        if result.returncode == 0:
            print(f"    已录制步骤：{path.name}")
        else:
            print(f"    录制失败：{_result_output(result)[:200]}")

    def scroll_to_top(self) -> None:
        self._run(("scroll", "up", "--max", "5"))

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
                    # "Recently used" and "Commonly used" lists may expose entries
                    # with identical text; only disambiguate exact text duplicates.
                    for ref, texts in _screen_elements(self.snapshot()):
                        if label in texts:
                            result = self._run(("tap", ref), check=False)
                            break
                if result.returncode == 0:
                    print(f"    点击：{label}")
                    self.last_tap_output = output
                    return label
                tap_errors.append(f"{label}: {_result_output(result)[:500]}")

            if time.monotonic() >= deadline:
                break
            time.sleep(0.35)

        message = f"未找到可点击入口：{' / '.join(labels)}"
        if tap_errors:
            message += "\n最近一次点击错误：" + tap_errors[-1]
        raise CheckinError(message)

    def click_point(self, label: str, x: int, y: int) -> None:
        deadline = time.monotonic() + self.timeout
        while True:
            if label in self.snapshot():
                self._run(("tap", f"{x},{y}"))
                print(f"    点击：{label} ({x},{y})")
                return
            if time.monotonic() >= deadline:
                raise CheckinError(f"未确认 {label} 所在页面，已取消坐标点击。")
            time.sleep(0.35)

    def try_click(self, label: str) -> bool:
        """Tap a label if it is on screen; used for optional navigation controls."""
        result = self._run(("tap", label), check=False)
        if result.returncode == 0:
            print(f"    点击：{label}")
            return True
        return False

    def dismiss_ad_if_overlay(self, point: tuple[int, int]) -> bool:
        if not _has_overlay(self.snapshot()):
            return False
        self._run(("tap", f"{point[0]},{point[1]}"))
        print(f"    关闭浮层广告 ({point[0]},{point[1]})")
        return True

    def settle_entry(self, screen: str, ad_point: tuple[int, int] | None = None) -> str:
        """Clear whatever covers the just-opened page, reusing one tree read.

        Handles, in order: a splash ad, a system/permission dialog, and a promo
        overlay (identified by its stray webview) when ad_point is given.
        """
        for label in (*SPLASH_LABELS, *POPUP_DISMISS_LABELS):
            ref = _find_ref_containing(screen, label)
            if ref:
                self._run(("tap", ref), check=False)
                print(f"    关闭遮挡层：{label}")
                return self.snapshot()
        if ad_point and "我的" not in screen and _has_overlay(screen):
            # The promo overlay swallows the bottom bar, so its tab is missing
            # from the tree; a normal page with that tab is left untouched.
            self._run(("tap", f"{ad_point[0]},{ad_point[1]}"))
            print(f"    关闭浮层广告 ({ad_point[0]},{ad_point[1]})")
            return self.snapshot()
        return screen

    def launch_and_settle(self, app_id: str) -> str:
        """Launch and return the first screen with any splash ad already skipped."""
        self.launch(app_id)
        return self.settle_entry(self.snapshot())

    def click_in(self, screen: str, label: str) -> bool:
        """Click label only if this already-read screen contains it."""
        ref = _find_ref_containing(screen, label)
        if not ref:
            return False
        self._run(("tap", ref), check=False)
        print(f"    点击：{label}")
        return True

    def dismiss_popup(self) -> bool:
        """Close an ordinary dialog using its dismiss label, never its CTA."""
        screen = self.snapshot()
        for label in POPUP_DISMISS_LABELS:
            ref = _find_ref_containing(screen, label)
            if ref:
                self._run(("tap", ref), check=False)
                print(f"    关闭弹窗：{label}")
                return True
        return False

    def ensure_logged_in(self, screen: str) -> None:
        """A logout screen blocks every later step; "上次登录" restores the account."""
        if LOGIN_PAGE_MARKER not in screen:
            return
        print("    检测到账号登录页，尝试“上次登录”")
        if not self.try_click("上次登录"):
            raise CheckinError("应用停在账号登录页且没有“上次登录”入口，请手动登录后重试。")
        time.sleep(1)

    def wait_for_done(self, timeout: float) -> str | None:
        deadline = time.monotonic() + timeout
        while True:
            done = _done_text(self.snapshot())
            if done:
                return done
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.35)

    def checkin(self, scroll_first: bool = False) -> str:
        screen = self.snapshot()
        done = _done_text(screen)
        if done:
            return f"今日已签到（{done}）"

        # Only pay for scrolling when the sign-in control is off-screen.
        if scroll_first and not any(label in screen for label in SIGNIN_LABELS):
            print("    返回里程页顶部")
            self.scroll_to_top()
            # The scroll output is only a diff, so re-read before deciding.
            done = _done_text(self.snapshot())
            if done:
                return f"今日已签到（{done}）"

        attempted: set[str] = set()
        for _ in range(2):
            labels = tuple(label for label in SIGNIN_LABELS if label not in attempted)
            if not labels:
                break
            clicked = self.click_any(labels)
            attempted.add(clicked)
            # The tap command already reports what changed on screen, so the
            # result is checked there instead of paying for another tree read.
            done = _done_text(self.last_tap_output)
            if done:
                return f"签到成功（{done}）"
            done = self.wait_for_done(min(self.timeout, 8))
            if done:
                return f"签到成功（{done}）"

        raise CheckinError(
            "已尝试签到，但未检测到“已签到/签到成功/领取成功”。"
            "请根据失败截图确认页面文案，必要时调整 SIGNIN_LABELS 或 DONE_SUBSTRINGS。"
        )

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


def run_flow(driver: PhoneDriver, flow: Flow, *, record: bool = False, fast: bool = True) -> str:
    print(f"\n[{flow.key}] {flow.title}")
    if fast and driver.replay_steps(flow):
        print("    快速路径：replay 已录制步骤")
        return driver.checkin(scroll_first=flow.return_to_top)
    # A stale or blocked steps file falls back to the full flow, then re-records
    # so the next run can be fast again.
    re_record = record or fast
    if fast:
        print("    无可用步骤文件或播放中断，回退完整流程")
    screen = driver.launch_and_settle(flow.app_id)
    driver.ensure_logged_in(screen)
    if "一键登录领取新人礼包" in screen or (
        "欢迎来到飞猪" in screen and "账号密码" in screen
    ):
        raise CheckinError("飞猪旅行当前需要登录，请在手机上手动登录后重试。")
    if flow.pull_down_first:
        print("    下拉打开微信小程序面板")
        driver.swipe_down()
    point_steps = {label: (x, y) for label, x, y in flow.point_steps}

    def do_click(labels: Sequence[str]) -> str:
        point = point_steps.get(labels[0])
        if not point:
            return driver.click_any(labels)
        driver.click_point(labels[0], *point)
        return labels[0]

    for index, labels in enumerate(flow.steps):
        clicked = do_click(labels)
        if index == 0 and flow.entry_absent:
            entry_screen = driver.settle_entry(driver.snapshot(), flow.ad_close_point)
            for _ in range(3):
                if flow.entry_absent not in entry_screen:
                    break
                print("    入口未打开，重试点击")
                driver.try_click(clicked)
                time.sleep(1)
                entry_screen = driver.snapshot()
            if flow.home_label:
                driver.click_in(entry_screen, flow.home_label)
        if flow.ad_close_point and flow.ad_after_label == clicked:
            # The overlay covers the next target, so it must go before the next
            # step: a blocked tap still reports success and lands on the promo.
            driver.dismiss_ad_if_overlay(flow.ad_close_point)
    if re_record:
        driver.save_steps(flow)
    return driver.checkin(scroll_first=flow.return_to_top)


def print_dry_run(flows: Sequence[Flow]) -> None:
    for index, flow in enumerate(flows, 1):
        print(f"{index}. {flow.title}")
        print(f"   启动：{flow.app_id} --restart")
        if flow.pull_down_first:
            print("   操作：swipe down --distance 0.7")
        point_steps = {label: (x, y) for label, x, y in flow.point_steps}
        for labels in flow.steps:
            point = point_steps.get(labels[0])
            suffix = f"（坐标 {point[0]},{point[1]}）" if point else ""
            print(f"   点击：{' / '.join(labels)}{suffix}")
        if flow.return_to_top:
            print("   滚动：返回里程页顶部")
        print(f"   签到：{' / '.join(SIGNIN_LABELS)}")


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
    parser.add_argument(
        "--record",
        action="store_true",
        help="走完整流程并录制步骤文件（logs/steps），供下次快速 replay",
    )
    parser.add_argument(
        "--no-fast",
        action="store_true",
        help="忽略已录制的步骤文件，始终走完整流程",
    )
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
                results[flow.key] = run_flow(
                    driver, flow, record=args.record, fast=not args.no_fast
                )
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
