# tmux-scripts-manager

A tiny, dependency-free Python script manager for low-performance Android
devices. It runs independent add-ons on schedules from `task.json`, prevents
overlapping runs, limits runtime and log size, and discovers add-ons in
`scripts/`. Add-ons can use any command available in Termux.

## Install

Install Termux and Termux:Boot from the same trusted source. In Termux, install
Python and Git, then clone this manager and the first add-on:

```sh
pkg install python git
git clone https://github.com/lucAmbr0/tmux-scripts-manager ~/tmux-scripts-manager
git clone <add-on-repository-url> ~/tmux-scripts-manager/scripts/<name>
```

Validate the discovered add-ons:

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

Manager logs are in `logs/manager.log`; each add-on has a log named after its
directory, such as `logs/<script-name>.log`.

## Dashboard

The manager also serves a small dashboard on port `8765`. Open
`http://<manager-device-ip>:8765` from a device on the same network to see
running state, latest result and time, recent task output, and add-on-reported
values. It checks for status changes every three seconds and updates only
changed task details, without reloading the page. The header shows a live
clock, manager IP and port, and success, failure, and running counts. The play
button queues an add-on immediately; the hexagon button stops and disables it
until activated with the green dot. Disabled state persists across manager
restarts. Set `DASHBOARD_PORT` in the manager environment to use a different
port. Last-run information and reported values are kept in
`logs/dashboard-state.json`.

The dashboard has no login and accepts manual-run and report requests from
the local network. Use it only on a trusted network; do not expose its port to
the internet.

## Add or update scripts

Clone each add-on into `~/tmux-scripts-manager/scripts/<name>`. It must have a
`task.json` at its root:

```json
{
  "name": "example",
  "command": ["python", "main.py"],
  "interval_seconds": 900,
  "timeout_seconds": 120
}
```

`command` is an argument array, not a shell command. The manager scans for
manifests every 30 seconds, so newly cloned tasks are picked up automatically.
Keep private environment values in that add-on's ignored `.env` file as
`KEY=value`.

See [ADDON_GUIDELINES.md](./ADDON_GUIDELINES.md) for the full add-on authoring
contract, resource limits, configuration rules, and verification steps.

Update manager code with `git -C ~/tmux-scripts-manager pull`, or update only
one add-on with `git -C ~/tmux-scripts-manager/scripts/<name> pull`. New
add-ons do not require manager changes.
