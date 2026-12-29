# tmux-scripts-manager

A tiny, dependency-free Python script manager for low-performance Android
devices. It runs independent scripts on schedules from `task.json`, prevents
overlapping runs, limits runtime and log size, and discovers scripts in
`scripts/`. Scripts can use any command available in Termux.

## Install

Install Termux and Termux:Boot from the same trusted source. In Termux, install
Python and Git, then clone this manager and the first script:

```sh
pkg install python git
git clone https://github.com/lucAmbr0/tmux-scripts-manager ~/tmux-scripts-manager
git clone <script-repository-url> ~/tmux-scripts-manager/scripts/<name>
```

Validate the discovered scripts:

```sh
cd ~/tmux-scripts-manager
python manager.py --check
```

## Start at boot

Open Termux:Boot once after installing it, then create its boot directory and
link the manager's startup script:

```sh
mkdir -p ~/.termux/boot
ln -s ~/tmux-scripts-manager/termux-boot.sh ~/.termux/boot/tmux-scripts-manager
chmod +x ~/tmux-scripts-manager/termux-boot.sh
```

Allow Termux and Termux:Boot to run in the background (disable battery
optimization for both apps in Android settings and enable any available
background/autostart permissions). The boot script keeps the manager running
and restarts it if it exits. Tasks retry after network errors on their next
scheduled run.

Manager logs are in `logs/manager.log`; each script has a log named after its
directory, such as `logs/<script-name>.log`.

## Manage the manager

Control the background supervisor and `manager.py` process from
`~/tmux-scripts-manager`:

```sh
./manager-start    # start if not already running
./manager-status   # show running state and PIDs (exits 1 if stopped)
./manager-restart  # stop and start to load updated code
./manager-stop     # gracefully stop the supervisor and manager
```

PID files are stored in `logs/supervisor.pid` and `logs/manager.pid`.

## Dashboard

The manager also serves a small dashboard on port `8765`. Open
`http://<manager-device-ip>:8765` from a device on the same network to see
running state, latest result and time, recent task output, and script-reported
values (`LABEL` / `VALUE`). Click `SCRIPT`, `STATE`, or `TIME` to sort the
table. It checks for status changes every three seconds and updates only
changed task details, without reloading the page. The header shows a live
clock, manager IP and port, and success, failure, and running counts. The play
button queues a script immediately; the hexagon button stops and disables it
until activated with the green dot. Disabled state persists across manager
restarts. Set `DASHBOARD_PORT` in the manager environment to use a different
port. Last-run information and reported values are kept in
`logs/dashboard-state.json`.

The dashboard has no login and accepts manual-run and report requests from
the local network. Use it only on a trusted network; do not expose its port to
the internet.

## Add or update scripts

Clone each script into `~/tmux-scripts-manager/scripts/<name>`. It must have a
`task.json` at its root:

```json
{
  "name": "example",
  "command": ["python", "main.py"],
  "interval_seconds": 900,
  "schedule_offset_seconds": 0,
  "timeout_seconds": 120
}
```

`command` is an argument array, not a shell command. `interval_seconds`
specifies the recurring schedule aligned to local midnight; a run's duration
does not move later starts. The optional `schedule_offset_seconds` defaults to
zero and shifts that schedule from midnight. For example, an interval of 120
seconds with offset 30 runs at 00:00:30, 00:02:30, and so on. Existing
manifests need no changes.

The manager starts one script at a time. Due runs wait in a FIFO queue when
other runs are active, without moving their future schedule. Each due
occurrence is queued, so make sure the total scheduled work can keep up and
avoid backlogs. Dashboard-triggered runs share the queue without changing the
recurring schedule. The manager scans for manifests every 30 seconds, so newly
cloned tasks are picked up automatically. Keep private environment values in
that script's ignored `.env` file as `KEY=value`.

See [SCRIPT_GUIDELINES.md](./SCRIPT_GUIDELINES.md) for the full script authoring
contract, resource limits, configuration rules, and verification steps.

Update manager code with `git -C ~/tmux-scripts-manager pull`, or update only
one script with `git -C ~/tmux-scripts-manager/scripts/<name> pull`. New
scripts do not require manager changes.
