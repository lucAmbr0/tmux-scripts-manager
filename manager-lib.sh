# Shared helpers for manager-start, manager-stop, manager-restart, manager-status.

MANAGER_DIR="${MANAGER_DIR:-$HOME/tmux-scripts-manager}"
LOGS_DIR="$MANAGER_DIR/logs"
SUPERVISOR_PID_FILE="$LOGS_DIR/supervisor.pid"
MANAGER_PID_FILE="$LOGS_DIR/manager.pid"

SH_BIN="${PREFIX:+$PREFIX/bin/sh}"
SH_BIN="${SH_BIN:-sh}"
PYTHON_BIN="${PREFIX:+$PREFIX/bin/python}"
if [ ! -x "$PYTHON_BIN" ]; then
    PYTHON_BIN="$(command -v python3 || command -v python)"
fi

read_live_pid() {
    pid_file="$1"
    [ -f "$pid_file" ] || return 1
    pid="$(cat "$pid_file" 2>/dev/null)"
    case "$pid" in
        ''|*[!0-9]*)
            rm -f "$pid_file"
            return 1
            ;;
    esac
    if kill -0 "$pid" 2>/dev/null; then
        printf '%s\n' "$pid"
        return 0
    fi
    rm -f "$pid_file"
    return 1
}

wait_for_exit() {
    pid="$1"
    tries=0
    while [ "$tries" -lt 10 ]; do
        if ! kill -0 "$pid" 2>/dev/null; then
            return 0
        fi
        sleep 0.5
        tries=$((tries + 1))
    done
    return 1
}

cmd_start() {
    mkdir -p "$LOGS_DIR" || return 1
    if sup_pid="$(read_live_pid "$SUPERVISOR_PID_FILE")"; then
        printf 'Manager is already running (supervisor PID %s)\n' "$sup_pid"
        return 0
    fi

    export MANAGER_DIR SUPERVISOR_PID_FILE MANAGER_PID_FILE PYTHON_BIN
    nohup "$SH_BIN" -c '
        child_pid=""
        cleanup() {
            if [ -n "$child_pid" ] && kill -0 "$child_pid" 2>/dev/null; then
                kill -TERM "$child_pid" 2>/dev/null
                wait "$child_pid" 2>/dev/null
            fi
            rm -f "$MANAGER_PID_FILE" "$SUPERVISOR_PID_FILE"
            exit 0
        }
        trap cleanup TERM INT
        while :; do
            "$PYTHON_BIN" "$MANAGER_DIR/manager.py" &
            child_pid=$!
            printf "%s\n" "$child_pid" > "$MANAGER_PID_FILE"
            wait "$child_pid"
            rm -f "$MANAGER_PID_FILE"
            child_pid=""
            sleep 10
        done
    ' >/dev/null 2>&1 </dev/null &
    sup_pid=$!
    printf '%s\n' "$sup_pid" > "$SUPERVISOR_PID_FILE"
    printf 'Manager started (supervisor PID %s)\n' "$sup_pid"
}

cmd_stop() {
    sup_pid="$(read_live_pid "$SUPERVISOR_PID_FILE" || true)"
    child_pid="$(read_live_pid "$MANAGER_PID_FILE" || true)"

    if [ -z "$sup_pid" ] && [ -z "$child_pid" ]; then
        printf 'Manager is not running\n'
        return 0
    fi

    if [ -n "$sup_pid" ]; then
        kill -TERM "$sup_pid" 2>/dev/null || true
    fi
    if [ -n "$child_pid" ]; then
        kill -TERM "$child_pid" 2>/dev/null || true
    fi

    if [ -n "$sup_pid" ] && ! wait_for_exit "$sup_pid"; then
        kill -KILL "$sup_pid" 2>/dev/null || true
    fi
    if [ -n "$child_pid" ] && ! wait_for_exit "$child_pid"; then
        kill -KILL "$child_pid" 2>/dev/null || true
    fi

    rm -f "$SUPERVISOR_PID_FILE" "$MANAGER_PID_FILE"
    printf 'Manager stopped\n'
}

cmd_status() {
    if sup_pid="$(read_live_pid "$SUPERVISOR_PID_FILE")"; then
        if child_pid="$(read_live_pid "$MANAGER_PID_FILE")"; then
            printf 'Manager is running (supervisor PID %s, manager PID %s)\n' "$sup_pid" "$child_pid"
        else
            printf 'Manager is running (supervisor PID %s)\n' "$sup_pid"
        fi
        return 0
    fi
    rm -f "$MANAGER_PID_FILE"
    printf 'Manager is not running\n'
    return 1
}
