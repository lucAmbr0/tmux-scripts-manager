import json
from collections import deque
from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from manager import Task, enqueue_due_runs, load_task, next_scheduled_time


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.midnight = datetime(2026, 1, 1).timestamp()

    def task(self, interval=120, offset=30, directory=None):
        return Task(
            directory=Path(directory or "/tmp/example"),
            name="example",
            command=("python", "main.py"),
            interval=interval,
            schedule_offset=offset,
            timeout=30,
        )

    def test_schedule_is_aligned_to_midnight_and_offset(self):
        task = self.task()
        self.assertEqual(
            next_scheduled_time(task, self.midnight + 29),
            self.midnight + 30,
        )
        self.assertEqual(
            next_scheduled_time(task, self.midnight + 30),
            self.midnight + 30,
        )
        self.assertEqual(
            next_scheduled_time(task, self.midnight + 31),
            self.midnight + 150,
        )
        self.assertEqual(
            next_scheduled_time(
                task, self.midnight + 30, strictly_after=True
            ),
            self.midnight + 150,
        )

    def test_schedule_starts_at_midnight_again_each_day(self):
        task = self.task(offset=0)
        next_day = self.midnight + 24 * 60 * 60
        self.assertEqual(
            next_scheduled_time(task, next_day - 1),
            next_day,
        )

    def test_due_runs_are_queued_fifo_and_future_grid_does_not_drift(self):
        earlier = self.task(offset=0, directory="/tmp/earlier")
        later = self.task(offset=0, directory="/tmp/later")
        tasks = {
            later.directory: {
                "task": later,
                "next_run": self.midnight,
            },
            earlier.directory: {
                "task": earlier,
                "next_run": self.midnight,
            },
        }
        queue = deque()

        enqueue_due_runs(tasks, queue, self.midnight)

        self.assertEqual(
            [run[1] for run in queue],
            [earlier.directory, later.directory],
        )
        self.assertEqual(
            tasks[earlier.directory]["next_run"],
            self.midnight + 120,
        )

    def test_old_manifest_defaults_to_zero_offset(self):
        with tempfile.TemporaryDirectory() as temporary:
            manifest = Path(temporary) / "task.json"
            manifest.write_text(
                json.dumps(
                    {
                        "command": ["python", "main.py"],
                        "interval_seconds": 120,
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(load_task(manifest).schedule_offset, 0)

    def test_offset_must_be_less_than_interval(self):
        with tempfile.TemporaryDirectory() as temporary:
            manifest = Path(temporary) / "task.json"
            manifest.write_text(
                json.dumps(
                    {
                        "command": ["python", "main.py"],
                        "interval_seconds": 120,
                        "schedule_offset_seconds": 120,
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "schedule_offset_seconds"):
                load_task(manifest)


if __name__ == "__main__":
    unittest.main()
