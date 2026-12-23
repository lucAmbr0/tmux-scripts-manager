#!/usr/bin/env python
import argparse
import fcntl
import json
import logging
from logging.handlers import RotatingFileHandler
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


def load_task(manifest):
    with manifest.open(encoding="utf-8") as file:
        config = json.load(file)

    command = config.get("command")
    interval = config.get("interval_seconds")
    timeout = config.get("timeout_seconds", interval)
    if not isinstance(command, list) or not command or not all(
        isinstance(part, str) and part for part in command
    ):
        raise ValueError("command must be a non-empty array of strings")
    if not isinstance(interval, (int, float)) or isinstance(interval, bool) or interval <= 0:
        raise ValueError("interval_seconds must be a positive number")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise ValueError("timeout_seconds must be a positive number")

    return Task(
        directory=manifest.parent,
        name=str(config.get("name") or manifest.parent.name),
        command=tuple(command),
        interval=float(interval),
        timeout=float(timeout),
    )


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
                        tasks[directory] = {"task": task, "next_run": now}
                        logging.info("Loaded task %s (%s)", task.name, directory)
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

            for task_id in dashboard.take_triggers():
                for directory, state in tasks.items():
                    if directory.name == task_id and directory not in active:
                        state["next_run"] = now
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
                    task_state = tasks.get(directory)
                    if task_state:
                        task_state["next_run"] = max(
                            task_state["next_run"], time.monotonic() + run["interval"]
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
                    if directory in tasks:
                        tasks[directory]["next_run"] = max(
                            tasks[directory]["next_run"],
                            time.monotonic() + run["interval"],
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
                    if directory in tasks:
                        tasks[directory]["next_run"] = max(
                            tasks[directory]["next_run"],
                            time.monotonic() + run["interval"],
                        )
                    del active[directory]

            now = time.monotonic()
            for directory, state in list(tasks.items()):
                if (
                    directory in active
                    or not dashboard.is_enabled(directory.name)
                    or now < state["next_run"]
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
                        "interval": task.interval,
                    }
                    dashboard.start_run(directory.name)
                    state["next_run"] = now + task.interval
                    logging.info("Started task %s", task.name)
                except (OSError, ValueError) as error:
                    if output and not output.closed:
                        output.close()
                    state["next_run"] = now + task.interval
                    dashboard.fail_to_start(directory.name)
                    logging.error("Could not start task %s: %s", task.name, error)

            time.sleep(CHECK_INTERVAL)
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
            print(f"{task.name}: every {task.interval:g}s: {' '.join(task.command)}")
        return 0 if tasks and not errors else 1
    return run_manager()


if __name__ == "__main__":
    sys.exit(main())
