#!/bin/sh
# Stops the program that "sh start.sh" left running in the background, and only that one.
cd "$(dirname "$0")" || exit 1
p=$(cat data/program.pid 2>/dev/null) || { echo "Nothing runs in the background."; exit 0; }
[ "$(readlink "/proc/$p/cwd")" = "$(pwd -P)" ] && grep -qa server.py "/proc/$p/cmdline" && kill "$p" && echo "Stopped."
rm -f data/program.pid
