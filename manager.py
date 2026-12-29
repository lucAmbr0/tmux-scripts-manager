#!/usr/bin/env python
import argparse
from collections import deque
from datetime import datetime, time as datetime_time, timedelta
import fcntl
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass

from dashboard import Dashboard


ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / "scripts"
LOGS = ROOT / "logs"
TASK_LOG_LIMIT = 256 * 1024
SCAN_INTERVAL = 30
CHECK_INTERVAL = 2


@dataclass(frozen=True)
class Task:
    directory: Path
    name: str
    command: tuple
    interval: float
    timeout: float
    schedule_offset: float = 0


def load_task(manifest):
    with manifest.open(encoding="utf-8") as file:
        config = json.load(file)

    command = config.get("command")
    interval = config.get("interval_seconds")
    schedule_offset = config.get("schedule_offset_seconds", 0)
    timeout = config.get("timeout_seconds", interval)
    if not isinstance(command, list) or not command or not all(
        isinstance(part, str) and part for part in command
    ):
        raise ValueError("command must be a non-empty array of strings")
    if (
        not isinstance(interval, (int, float))
        or isinstance(interval, bool)
        or not math.isfinite(interval)
        or interval <= 0
    ):
        raise ValueError("interval_seconds must be a positive number")
    if (
        not isinstance(schedule_offset, (int, float))
        or isinstance(schedule_offset, bool)
        or not math.isfinite(schedule_offset)
        or schedule_offset < 0
        or schedule_offset >= interval
        or schedule_offset >= 24 * 60 * 60
    ):
        raise ValueError(
            "schedule_offset_seconds must be at least 0, less than "
            "interval_seconds, and less than 86400"
        )
    if (
        not isinstance(timeout, (int, float))
        or isinstance(timeout, bool)
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError("timeout_seconds must be a positive number")

    return Task(
        directory=manifest.parent,
        name=str(config.get("name") or manifest.parent.name),
        command=tuple(command),
        interval=float(interval),
        schedule_offset=float(schedule_offset),
        timeout=float(timeout),
    )


def next_scheduled_time(task, reference, strictly_after=False):
    local_date = datetime.fromtimestamp(reference).date()
    midnight = datetime.combine(local_date, datetime_time.min).timestamp()
    next_midnight = datetime.combine(
        local_date + timedelta(days=1), datetime_time.min
    ).timestamp()
    first_run = midnight + task.schedule_offset

    elapsed_intervals = (reference - first_run) / task.interval
    if elapsed_intervals < 0:
        interval_index = 0
    elif strictly_after:
        interval_index = math.floor(elapsed_intervals + 1e-10) + 1
    else:
        interval_index = math.ceil(elapsed_intervals - 1e-10)
    scheduled = first_run + interval_index * task.interval

    if task.interval <= 24 * 60 * 60 and scheduled >= next_midnight:
        return next_midnight + task.schedule_offset
    return scheduled


def enqueue_due_runs(tasks, pending_runs, now):
    newly_due = []
    for directory, state in tasks.items():
        while state["next_run"] <= now:
            scheduled = state["next_run"]
            newly_due.append((scheduled, directory, state["task"], False))
            if state["task"].interval > 24 * 60 * 60:
                state["next_run"] = scheduled + state["task"].interval
            else:
                state["next_run"] = next_scheduled_time(
                    state["task"], scheduled, strictly_after=True
                )
    newly_due.sort(key=lambda run: (run[0], str(run[1])))
    pending_runs.extend(newly_due)


def discover_tasks(errors=None):
    tasks = {}
    manifests = sorted(SCRIPTS.glob("*/task.json")) if SCRIPTS.is_dir() else []
    for manifest in manifests:
        try:
            tasks[manifest.parent] = load_task(manifest)
        except (OSError, ValueError, json.JSONDecodeError) as error:
            logging.error("Invalid task manifest %s: %s", manifest, error)
            if errors is not None:
                errors.append(manifest)
    return tasks


def task_environment(directory):
    environment = os.environ.copy()
    env_file = directory / ".env"
    if not env_file.exists():
        return environment

    for number, line in enumerate(env_file.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"{env_file}:{number}: expected KEY=value")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        environment[key] = value
    return environment


def configure_logging():
    LOGS.mkdir(exist_ok=True)
    handler = RotatingFileHandler(
        LOGS / "manager.log", maxBytes=128 * 1024, backupCount=1, encoding="utf-8"
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[handler, logging.StreamHandler()],
    )


def stop_process(run):
    process = run["process"]
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
    run["log"].close()


def run_manager():
    configure_logging()
    lock = (ROOT / "manager.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        logging.info("Another manager instance is already running")
        return 0

    tasks = {}
    active = {}
    pending_runs = deque()
    dashboard = Dashboard(LOGS)
    dashboard_server = None
    try:
        dashboard_port = int(os.environ.get("DASHBOARD_PORT", "8765"))
        if not 1 <= dashboard_port <= 65535:
            raise ValueError("DASHBOARD_PORT must be between 1 and 65535")
        dashboard_server = dashboard.start_server(dashboard_port)
        logging.info("Dashboard listening on http://0.0.0.0:%d", dashboard_port)
    except (OSError, ValueError) as error:
        logging.error("Could not start dashboard: %s", error)
    stopping = False

    def request_stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    next_scan = 0

    logging.info("Task manager started")
    try:
        while not stopping:
            now = time.monotonic()
            if now >= next_scan:
                discovered = discover_tasks()
                for directory, task in discovered.items():
                    previous = tasks.get(directory)
                    if previous is None or previous["task"] != task:
                        next_run = next_scheduled_time(task, time.time())
                        tasks[directory] = {"task": task, "next_run": next_run}
                        logging.info(
                            "Loaded task %s (%s), every %gs at offset %gs",
                            task.name,
                            directory,
                            task.interval,
                            task.schedule_offset,
                        )
                dashboard.set_tasks(
                    {
                        directory.name: {
                            "name": task.name,
                            "interval": task.interval,
                        }
                        for directory, task in discovered.items()
                    }
                )
                for directory in tasks.keys() - discovered.keys():
                    if directory not in active:
                        logging.info("Removed task %s", tasks[directory]["task"].name)
                        del tasks[directory]
                next_scan = now + SCAN_INTERVAL

            wall_now = time.time()
            enabled_tasks = {}
            for directory, state in tasks.items():
                if dashboard.is_enabled(directory.name):
                    enabled_tasks[directory] = state
                elif state["next_run"] <= wall_now:
                    state["next_run"] = next_scheduled_time(
                        state["task"], wall_now, strictly_after=True
                    )
            enqueue_due_runs(enabled_tasks, pending_runs, wall_now)

            for task_id in sorted(dashboard.take_triggers()):
                for directory, state in tasks.items():
                    if directory.name == task_id and directory not in active:
                        pending_runs.append(
                            (wall_now, directory, state["task"], True)
                        )
                        break

            for directory, run in list(active.items()):
                process = run["process"]
                if not dashboard.is_enabled(directory.name):
                    if process.poll() is None:
                        stop_process(run)
                    dashboard.finish_run(
                        directory.name,
                        "STOPPED",
                        time.monotonic() - run["started"],
                    )
                    logging.info("Stopped task %s by dashboard request", run["name"])
                    del active[directory]
                elif process.poll() is not None:
                    return_code = process.returncode
                    run["log"].close()
                    dashboard.finish_run(
                        directory.name,
                        "FAILED" if return_code else "OK",
                        time.monotonic() - run["started"],
                    )
                    if return_code:
                        logging.error(
                            "Task %s exited with status %d",
                            run["name"],
                            return_code,
                        )
                    else:
                        logging.info("Task %s completed", run["name"])
                    del active[directory]
                elif time.monotonic() - run["started"] > run["timeout"]:
                    logging.error("Task %s exceeded its timeout", run["name"])
                    stop_process(run)
                    dashboard.finish_run(
                        directory.name,
                        "TIMEOUT",
                        time.monotonic() - run["started"],
                    )
                    del active[directory]
                elif run["log_path"].stat().st_size > TASK_LOG_LIMIT:
                    logging.error("Task %s exceeded its log size limit", run["name"])
                    stop_process(run)
                    dashboard.finish_run(
                        directory.name,
                        "FAILED",
                        time.monotonic() - run["started"],
                    )
                    del active[directory]

            while not active and pending_runs:
                scheduled, directory, queued_task, manual = pending_runs.popleft()
                state = tasks.get(directory)
                if (
                    state is None
                    or state["task"] != queued_task
                    or not dashboard.is_enabled(directory.name)
                ):
                    continue

                task = state["task"]
                log_path = LOGS / (directory.name + ".log")
                output = None
                try:
                    environment = task_environment(directory)
                    output = log_path.open("wb")
                    process = subprocess.Popen(
                        task.command,
                        cwd=directory,
                        env=environment,
                        stdout=output,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                    active[directory] = {
                        "process": process,
                        "log": output,
                        "log_path": log_path,
                        "name": task.name,
                        "started": time.monotonic(),
                        "timeout": task.timeout,
                    }
                    dashboard.start_run(directory.name)
                    if not manual and scheduled < time.time():
                        logging.info(
                            "Started task %s %.2fs after its scheduled time",
                            task.name,
                            time.time() - scheduled,
                        )
                    else:
                        logging.info("Started task %s", task.name)
                except (OSError, ValueError) as error:
                    if output and not output.closed:
                        output.close()
                    dashboard.fail_to_start(directory.name)
                    logging.error("Could not start task %s: %s", task.name, error)
                break

            wait = CHECK_INTERVAL
            if not active and pending_runs:
                wait = 0.01
            elif not active:
                next_run = min(
                    (
                        state["next_run"]
                        for directory, state in tasks.items()
                        if dashboard.is_enabled(directory.name)
                    ),
                    default=None,
                )
                if next_run is not None:
                    wait = min(wait, max(0, next_run - time.time()))
            time.sleep(wait)
    finally:
        for run in active.values():
            stop_process(run)
        logging.info("Task manager stopped")
        if dashboard_server:
            dashboard_server.shutdown()
            dashboard_server.server_close()
    return 0


def main():
    parser = argparse.ArgumentParser(description="Run manifested scripts on a schedule.")
    parser.add_argument(
        "--check", action="store_true", help="validate and list tasks without running them"
    )
    args = parser.parse_args()
    if args.check:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
        errors = []
        tasks = discover_tasks(errors)
        for task in tasks.values():
            print(
                f"{task.name}: every {task.interval:g}s "
                f"at offset {task.schedule_offset:g}s: {' '.join(task.command)}"
            )
        return 0 if tasks and not errors else 1
    return run_manager()


if __name__ == "__main__":
    sys.exit(main())
