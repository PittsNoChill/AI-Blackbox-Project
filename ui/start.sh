#!/bin/sh
# Starts the page's program. "sh start.sh" leaves it running in the background; "sh start.sh window" ties it to the window it was started from.
# If it runs already, nothing is started twice. PAGE and APPS are the two ports.
cd "$(dirname "$0")" || exit 1
PAGE=${PAGE:-8765}; APPS=${APPS:-8766}
if ss -ltn | grep -q "127.0.0.1:$PAGE "; then
  echo "The Context Gate runs already."
  [ "$1" = window ] && exec cat          # keeps the window's connection open
  exit 0
fi
[ "$1" = window ] && exec python3 server.py --port "$PAGE" --app-port "$APPS"
mkdir -p data
setsid nohup python3 server.py --port "$PAGE" --app-port "$APPS" > data/program.log 2>&1 < /dev/null &
echo $! > data/program.pid
for _ in 1 2 3 4 5 6 7 8 9 10; do ss -ltn | grep -q "127.0.0.1:$PAGE " && exit 0; sleep 1; done
echo "The Context Gate did not start. See data/program.log"; exit 1
