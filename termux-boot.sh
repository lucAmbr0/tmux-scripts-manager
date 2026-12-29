#!/data/data/com.termux/files/usr/bin/sh

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
PATH="$PREFIX/bin:$PATH"
MANAGER_DIR="${MANAGER_DIR:-$HOME/tmux-scripts-manager}"
export PREFIX PATH MANAGER_DIR

exec "$PREFIX/bin/sh" "$MANAGER_DIR/manager-start"
