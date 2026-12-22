#!/data/data/com.termux/files/usr/bin/sh

MANAGER_DIR="${MANAGER_DIR:-$HOME/tmux-scripts-manager}"
export MANAGER_DIR
mkdir -p "$MANAGER_DIR/logs" || exit 1

nohup "$PREFIX/bin/sh" -c '
while :; do
    "$PREFIX/bin/python" "$MANAGER_DIR/manager.py"
    sleep 10
done
' >/dev/null 2>&1 </dev/null &
