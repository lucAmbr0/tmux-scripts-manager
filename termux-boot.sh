#!/data/data/com.termux/files/usr/bin/sh

MANAGER_DIR="${MANAGER_DIR:-$HOME/tmux-scripts-manager}"
export MANAGER_DIR
exec "$MANAGER_DIR/manager-start"
