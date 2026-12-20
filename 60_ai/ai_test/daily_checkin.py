#!/usr/bin/env python3
"""Run the five daily check-ins in order and log them to one file.

The tasks, in order:
1. Alipay membership check-in (``alipay_checkin.py``).
2. Fliggy app: 我的 -> 我的里程.
3. Fliggy through Alipay (Fliggy Hotel).
4. Fliggy through Taobao (里程签到).
5. Fliggy through WeChat (mini program).

Everything these scripts print goes to ``logs/daily_checkin.log``, which is
appended to on every run: one banner, one block per task with its own duration,
and a summary with the total duration. Each task runs in its own process, so a
failing task is reported and the remaining ones still run.

Examples:
    python daily_checkin.py
    python daily_checkin.py --dry-run
    python daily_checkin.py --device 00008140-001405293A02801C
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Sequence


HERE = Path(__file__).resolve().parent
LOG_PATH = HERE / "logs" / "daily_checkin.log"
RULE = "  " + "-" * 64
BANNER = "=" * 68

# Order matters: the Alipay membership check-in first, then the four Fliggy
# endpoints. Each line runs one script with the endpoint it should check.
TASKS = (
    ("支付宝会员签到", ["alipay_checkin.py"]),
    ("飞猪旅行 App", ["fliggy_checkin.py", "--only", "fliggy"]),
    ("支付宝 · 飞猪酒店", ["fliggy_checkin.py", "--only", "alipay"]),
    ("淘宝 · 飞猪", ["fliggy_checkin.py", "--only", "taobao"]),
    ("微信 · 飞猪小程序", ["fliggy_checkin.py", "--only", "wechat"]),
)


class _Log:
    """Append every line to one file, and echo it when a console exists.

    A Scheduled Task starts this script without a console, where sys.stdout is
    None; the file must still receive every line.
    """

    def __init__(self, path: Path, console) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("a", encoding="utf-8", buffering=1)
        self._console = console

    def write(self, line: str = "") -> None:
        for stream in (self._file, self._console):
            if stream is None:
                continue
            stream.write(line + "\n")
            stream.flush()

    def close(self) -> None:
        self._file.close()


def _run_task(command: Sequence[str], extra: Sequence[str]) -> tuple[int, float, str]:
    """Run one check-in script and return its exit code, duration and output."""
    started = time.monotonic()
    completed = subprocess.run(
        [sys.executable, *command, *extra, "--no-log"],
        cwd=str(HERE),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    elapsed = time.monotonic() - started
    output = "\n".join(
        part.strip("\n")
        for part in (completed.stdout, completed.stderr)
        if part and part.strip()
    )
    return completed.returncode, elapsed, output


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="按顺序运行每天的五项签到，并统一写入 logs/daily_checkin.log。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python daily_checkin.py --dry-run\n"
            "  python daily_checkin.py\n"
            "  python daily_checkin.py --device 00008140-001405293A02801C"
        ),
    )
    parser.add_argument("--device", help="phonedriver 设备 id；只有一台设备时可省略")
    parser.add_argument("--verbose", action="store_true", help="打印 phonedriver 命令及输出")
    parser.add_argument("--dry-run", action="store_true", help="只打印任务顺序，不操作手机")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    for _title, command in TASKS:
        script = HERE / command[0]
        if not script.is_file():
            print(f"错误：找不到 {script}", file=sys.stderr)
            return 2

    if args.dry_run:
        for index, (title, command) in enumerate(TASKS, 1):
            print(f"{index}. {title}：python {' '.join(command)}")
        return 0

    extra: list[str] = []
    if args.device:
        extra.extend(("--device", args.device))
    if args.verbose:
        extra.append("--verbose")

    log = _Log(LOG_PATH, sys.stdout)
    run_started = time.monotonic()
    # One entry per task, holding every attempt; the last one is the outcome.
    results: dict[int, list[tuple[int, float]]] = {}
    try:
        log.write(BANNER)
        log.write(f"每日签到  {datetime.now():%Y-%m-%d %H:%M:%S}  共 {len(TASKS)} 个任务")
        log.write(BANNER)

        for index, (title, command) in enumerate(TASKS, 1):
            code, elapsed = _run_and_log(log, f"[{index}/{len(TASKS)}]", title, command, extra)
            results.setdefault(index, []).append((code, elapsed))

        failed = [index for index, tries in results.items() if tries[-1][0] != 0]
        if failed:
            # A failed task can be a timing hiccup (a slow page, a popup), so it
            # is run once more and its second attempt becomes the outcome.
            log.write()
            log.write(BANNER)
            log.write(f"补救重试  {len(failed)} 个任务失败，各重新执行一次")
            log.write(BANNER)
            for number, index in enumerate(failed, 1):
                title, command = TASKS[index - 1]
                code, elapsed = _run_and_log(
                    log, f"[补救 {number}/{len(failed)}]", title, command, extra
                )
                results[index].append((code, elapsed))
    except KeyboardInterrupt:
        log.write()
        log.write("已中断，不再执行剩余任务")
    finally:
        total = time.monotonic() - run_started
        failed = sum(1 for tries in results.values() if tries[-1][0] != 0)
        log.write()
        log.write(BANNER)
        log.write(f"汇总  {datetime.now():%Y-%m-%d %H:%M:%S}")
        for index in sorted(results):
            title = TASKS[index - 1][0]
            tries = results[index]
            code, _elapsed = tries[-1]
            state = "完成" if code == 0 else "失败"
            note = ""
            if len(tries) > 1:
                note = "，补救后成功" if code == 0 else "，补救仍失败"
            log.write(f"  {title}：{state}（{sum(t for _c, t in tries):.1f}s{note}）")
        skipped = len(TASKS) - len(results)
        if skipped:
            log.write(f"  未执行 {skipped} 个任务")
        log.write(
            f"  合计 {len(results)} 个任务，完成 {len(results) - failed} 个，{failed} 个失败"
        )
        log.write(f"  总用时 {total:.1f}s")
        log.write(BANNER)
        log.close()

    return 1 if failed else 0


def _run_and_log(
    log: _Log,
    label: str,
    title: str,
    command: Sequence[str],
    extra: Sequence[str],
) -> tuple[int, float]:
    """Run one task and write its block; returns its exit code and duration."""
    log.write()
    log.write(f"{label} {title}")
    log.write(f"  开始  {datetime.now():%H:%M:%S}")
    try:
        code, elapsed, output = _run_task(command, extra)
    except KeyboardInterrupt:
        log.write("  结果  用户中断")
        raise
    status = "完成" if code == 0 else f"失败（退出码 {code}）"
    log.write(f"  结束  {datetime.now():%H:%M:%S}")
    log.write(f"  用时  {elapsed:.1f}s")
    log.write(f"  结果  {status}")
    if output:
        log.write(RULE)
        for line in output.splitlines():
            log.write(f"      {line}" if line.strip() else "")
        log.write(RULE)
    return code, elapsed


if __name__ == "__main__":
    sys.exit(main())
