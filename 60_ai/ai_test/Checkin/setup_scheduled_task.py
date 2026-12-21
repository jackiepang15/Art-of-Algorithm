#!/usr/bin/env python3
"""Register the daily check-in run as a Windows Scheduled Task.

The task starts ``daily_checkin.py``, which runs the five check-ins in order:
the Alipay membership check-in first, then the four Fliggy endpoints.

Equivalent to the former setup_scheduled_task.ps1, but implemented with the
native ``schtasks`` command so no PowerShell is required. Re-running the script
replaces any task with the same name.

Examples:
    python setup_scheduled_task.py
    python setup_scheduled_task.py --time 08:30
    python setup_scheduled_task.py --dry-run
    python setup_scheduled_task.py --uninstall

The task runs only while the user is logged on, because phonedriver needs an
unlocked iPhone connected to this computer.
"""

from __future__ import annotations

import argparse
import locale
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Sequence

TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
DEFAULT_TASK_NAME = "FliggyDailyCheckin"
SCRIPT_NAME = "daily_checkin.py"

# Common install locations probed when python is only a WindowsApps alias.
PYTHON_CANDIDATES = (
    r"D:\Portable\Python\Python310\python.exe",
    r"%LOCALAPPDATA%\Programs\Python\Python310\python.exe",
    r"%LOCALAPPDATA%\Programs\Python\Python311\python.exe",
    r"C:\Python310\python.exe",
    r"C:\Python311\python.exe",
)


class SetupError(RuntimeError):
    pass


def _decode(data: bytes) -> str:
    encoding = locale.getpreferredencoding(False) or "utf-8"
    return data.decode(encoding, errors="replace").strip()


def _run_schtasks(args: Sequence[str]) -> str:
    try:
        result = subprocess.run(
            ["schtasks", *args],
            capture_output=True,
            timeout=60,
            check=False,
        )
    except OSError as exc:
        raise SetupError(f"cannot run schtasks: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise SetupError(f"schtasks timed out: {' '.join(args)}") from exc

    output = "\n".join(
        part for part in (_decode(result.stdout), _decode(result.stderr)) if part
    )
    if result.returncode != 0:
        raise SetupError(
            f"schtasks {' '.join(args)} failed (exit {result.returncode}):\n{output}"
        )
    return output


def resolve_python(explicit: str | None) -> Path:
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise SetupError(f"python not found: {path}")
        return path

    candidate = Path(sys.executable)
    if candidate.is_file() and "WindowsApps" not in str(candidate):
        return candidate

    for raw in PYTHON_CANDIDATES:
        path = Path(os.path.expandvars(raw))
        if path.is_file():
            return path

    raise SetupError(
        "cannot locate a real python.exe; run again with --python-path <full path>"
    )


def validate_time(value: str) -> str:
    try:
        moment = datetime.strptime(value, "%H:%M")
    except ValueError as exc:
        raise SetupError(f"invalid time '{value}', expected HH:MM (24-hour)") from exc
    return moment.strftime("%H:%M")


def build_task_xml(python: Path, script: Path, workdir: Path, start_time: str) -> bytes:
    ET.register_namespace("", TASK_NS)

    def tag(name: str) -> str:
        return f"{{{TASK_NS}}}{name}"

    root = ET.Element(tag("Task"), {"version": "1.4"})

    info = ET.SubElement(root, tag("RegistrationInfo"))
    ET.SubElement(
        info, tag("Description")
    ).text = "Daily check-in run: Alipay membership, then Fliggy four endpoints."

    triggers = ET.SubElement(root, tag("Triggers"))
    calendar = ET.SubElement(triggers, tag("CalendarTrigger"))
    ET.SubElement(calendar, tag("StartBoundary")).text = (
        f"{datetime.now():%Y-%m-%d}T{start_time}:00"
    )
    ET.SubElement(calendar, tag("Enabled")).text = "true"
    schedule = ET.SubElement(calendar, tag("ScheduleByDay"))
    ET.SubElement(schedule, tag("DaysInterval")).text = "1"

    user = os.environ.get("USERNAME", "")
    domain = os.environ.get("USERDOMAIN", "")
    principals = ET.SubElement(root, tag("Principals"))
    principal = ET.SubElement(principals, tag("Principal"), {"id": "Author"})
    if user:
        ET.SubElement(principal, tag("UserId")).text = (
            f"{domain}\\{user}" if domain else user
        )
    ET.SubElement(principal, tag("LogonType")).text = "InteractiveToken"
    ET.SubElement(principal, tag("RunLevel")).text = "LeastPrivilege"

    settings = ET.SubElement(root, tag("Settings"))
    # Order follows the Task Scheduler XML schema; schtasks rejects reordered nodes.
    values = (
        ("AllowStartOnDemand", "true"),
        ("MultipleInstancesPolicy", "IgnoreNew"),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("AllowHardTerminate", "true"),
        ("StartWhenAvailable", "true"),
        ("RunOnlyIfNetworkAvailable", "false"),
        ("WakeToRun", "false"),
        ("ExecutionTimeLimit", "PT1H"),
        ("Priority", "7"),
        ("RunOnlyIfIdle", "false"),
    )
    for key, value in values:
        ET.SubElement(settings, tag(key)).text = value

    idle = ET.SubElement(settings, tag("IdleSettings"))
    ET.SubElement(idle, tag("StopOnIdleEnd")).text = "false"
    ET.SubElement(idle, tag("RestartOnIdle")).text = "false"

    for key, value in (("Hidden", "false"), ("Enabled", "true")):
        ET.SubElement(settings, tag(key)).text = value

    actions = ET.SubElement(root, tag("Actions"), {"Context": "Author"})
    execute = ET.SubElement(actions, tag("Exec"))
    ET.SubElement(execute, tag("Command")).text = str(python)
    ET.SubElement(execute, tag("Arguments")).text = f'"{script}"'
    ET.SubElement(execute, tag("WorkingDirectory")).text = str(workdir)

    body = ET.tostring(root, encoding="unicode")
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n' + body
    ).encode("utf-16")


def register_task(task_name: str, xml: bytes, dry_run: bool) -> None:
    if dry_run:
        print(xml.decode("utf-16").replace("\ufeff", ""))
        print(f"\n[dry-run] would register task: {task_name}")
        return

    with tempfile.TemporaryDirectory() as folder:
        xml_path = Path(folder) / "task.xml"
        xml_path.write_bytes(xml)
        _run_schtasks(("/Create", "/TN", task_name, "/XML", str(xml_path), "/F"))
    print(f"Registered scheduled task: {task_name}")


def unregister_task(task_name: str, dry_run: bool) -> None:
    if dry_run:
        print(f"[dry-run] would delete task: {task_name}")
        return
    try:
        _run_schtasks(("/Delete", "/TN", task_name, "/F"))
    except SetupError as exc:
        if "cannot find" in str(exc).lower() or "找不到" in str(exc):
            print(f"Scheduled task not found: {task_name}")
            return
        raise
    print(f"Removed scheduled task: {task_name}")


def print_summary(task_name: str) -> None:
    output = _run_schtasks(("/Query", "/TN", task_name, "/V", "/FO", "LIST"))
    keys = (
        "TaskName", "任务名", "Status", "状态",
        "Next Run Time", "下次运行时间",
        "Task To Run", "要运行的任务",
        "Start In", "起始于",
    )
    for line in output.splitlines():
        if any(line.strip().startswith(key) for key in keys):
            print("  " + " ".join(line.split()))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Register the daily check-in run as a Windows Scheduled Task.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python setup_scheduled_task.py\n"
            "  python setup_scheduled_task.py --time 08:30\n"
            "  python setup_scheduled_task.py --uninstall"
        ),
    )
    parser.add_argument("--task-name", default=DEFAULT_TASK_NAME)
    parser.add_argument("--time", default="00:00", help="daily trigger, HH:MM (24-hour)")
    parser.add_argument("--python-path", help="full path to python.exe")
    parser.add_argument("--uninstall", action="store_true", help="delete the task")
    parser.add_argument("--dry-run", action="store_true", help="print without changing")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if os.name != "nt":
        print("error: this script only supports Windows", file=sys.stderr)
        return 2

    try:
        start_time = validate_time(args.time)
        if args.uninstall:
            unregister_task(args.task_name, args.dry_run)
            return 0

        workdir = Path(__file__).resolve().parent
        script = workdir / SCRIPT_NAME
        if not script.is_file():
            raise SetupError(f"{SCRIPT_NAME} not found next to this script: {script}")

        python = resolve_python(args.python_path)
        xml = build_task_xml(python, script, workdir, start_time)
        register_task(args.task_name, xml, args.dry_run)

        if not args.dry_run:
            print(f"  Python:  {python}")
            print(f"  Script:  {script}")
            print(f"  WorkDir: {workdir}")
            print(f"  Trigger: daily at {start_time}")
            print_summary(args.task_name)
    except SetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
