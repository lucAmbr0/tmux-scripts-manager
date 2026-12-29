# Script authoring guidelines

This guide is for developers and coding agents creating scripts for
`tmux-scripts-manager`.

## Integration contract

A script is an independent repository or directory placed directly under the
manager's `scripts/` directory. Put a `task.json` at the script root:

```text
scripts/
└── example/
    ├── task.json
    ├── main.py
    ├── README.md
    └── .gitignore
```

The manager scans `scripts/*/task.json` every 30 seconds. New scripts and
manifest changes are discovered automatically; they do not require manager
code changes or a restart.

Use this manifest shape:

```json
{
  "name": "example",
  "command": ["python", "main.py"],
  "interval_seconds": 900,
  "schedule_offset_seconds": 0,
  "timeout_seconds": 120
}
```

- `command` is required and must be a non-empty array of strings. It is
  executed directly, not through a shell.
- `interval_seconds` is required and must be a positive number. The manager
  schedules runs on this recurring interval, aligned to local midnight. Run
  duration does not shift later scheduled times.
- `schedule_offset_seconds` is optional and defaults to `0`. It must be
  non-negative, less than both `interval_seconds` and 86400. It shifts the
  interval grid from midnight; for example, an interval of 120 seconds and an
  offset of 30 seconds schedules at 00:00:30, 00:02:30, and so on. Existing
  manifests need no changes and use offset zero.
- `timeout_seconds` is optional, positive, and defaults to the interval. Keep
  it long enough for normal operation but short enough to stop a stuck task.
- `name` is optional; when omitted, the directory name is used. Keep it
  descriptive and stable.

The manager starts no more than one script at a time. When scheduled runs
coincide or a previous run is still active, due runs wait in a FIFO queue
(earlier scheduled time first; script directory name breaks ties). Waiting
does not shift future scheduled times. Each due occurrence is queued, so
overloaded schedules can build a backlog; configure intervals and offsets so
the scripts can finish their work between scheduled starts. Dashboard-triggered
runs use the same queue and do not change the recurring schedule.

The command runs with the script directory as its working directory. Do not
rely on the manager's current directory or on files outside the script.

## Dashboard status reports

The manager dashboard is available at `http://<manager-device-ip>:8765`.
A script can update a small set of key/value status fields with a standard
library HTTP request. Configure the manager's LAN URL in the script's `.env`:

```text
MANAGER_DASHBOARD_URL=http://192.168.1.20:8765
```

Replace the example address with the manager device's address (a DHCP
reservation is recommended). Use the script directory name (not necessarily
the manifest's `name`) in the report URL. Keys and values must be strings;
keys are limited to 64 characters and values to 256. An optional `color` field
(`"muted"`, `"green"`, `"orange"`, or `"red"`, defaulting to `"muted"`) sets
the value color on the dashboard. The manager stores up to 32 distinct keys per
script:

```python
import json
import os
from urllib.request import Request, urlopen

url = os.environ["MANAGER_DASHBOARD_URL"].rstrip("/")
body = json.dumps({"key": "device-2", "value": "online", "color": "green"}).encode()
request = Request(
    f"{url}/api/report/{os.path.basename(os.getcwd())}",
    data=body,
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urlopen(request, timeout=3):
    pass
```

Reports are stored locally with last-run state. The dashboard is
unauthenticated, so only use it on a trusted local network and do not forward
its port to the internet. Configure reporting only when the data is appropriate
to share with dashboard clients on that network.

## Keep tasks small and bounded

- Prefer Python's standard library or tools already included with Termux.
  Avoid large dependencies and unnecessary runtime installations; document
  any required package and how to install it.
- Make the command a one-shot task: perform the work, report the result, and
  exit. Do not create a daemon, background subprocess, or your own scheduler.
- Set network connection/read timeouts shorter than `timeout_seconds`. Fail
  clearly on errors; the manager will try again on the next scheduled run.
- Make external actions safe to repeat. A task may be retried after failure or
  a device restart, so avoid duplicate notifications, emails, or API actions
  where possible.
- Keep output concise. The manager combines stdout and stderr into
  `logs/<script-directory-name>.log`, truncating that file at each run and
  stopping a task if it exceeds 256 KiB. Flush important output so it appears
  promptly:

  ```python
  print("Task completed", flush=True)
  ```

- Do not silently hide failures or report success after a failed operation.
  Print a useful error to stderr and exit non-zero.

## Configuration and private data

Read configuration from environment variables. The manager loads an optional
`.env` file from the script directory and passes its values to the task. Its
simple format is one `KEY=value` per line, with blank lines and lines starting
with `#` ignored. It does not support shell expansion or `export`.

```text
SERVICE_URL=https://example.invalid/api
API_TOKEN=replace-with-a-local-value
```

Never commit credentials, private endpoints, personal device names, or other
machine-specific values. Add `.env`, tokens, generated state, caches, and
runtime output to the script's `.gitignore`. Document the required variable
names and safe setup steps in the script README, but use placeholders for their
values.

Persist small state only when needed. Store it inside the script directory,
write updates atomically where practical, and handle missing or invalid state
explicitly. Do not write secrets to logs.

## Authoring and verification

1. Keep the script self-contained and give it a README with its purpose,
   configuration, permissions, and behavior on first run.
2. Verify the manifest is valid JSON and the command works from the script
   directory.
3. From the manager directory, run:

   ```sh
   python manager.py --check
   ```

   The script should appear in the list. This validates discovery and
   configuration; it does not run the task.
4. Test the task itself with harmless or mocked external calls where possible.
   Confirm it exits promptly, logs useful status/errors, and handles missing
   configuration and network failures without corrupting saved state.
5. Test through the manager to confirm the task completes within its timeout
   and writes to the expected log.

The manager does not automatically pull Git updates. Pull script changes in
that script's directory; the next task run uses the updated files. If a task
is already running, it finishes before a subsequent run uses the changes.
