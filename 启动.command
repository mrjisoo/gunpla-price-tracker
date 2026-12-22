#!/bin/zsh
cd "$HOME/Library/Application Support/GunplaPriceTracker" || exit 1
if ! curl -fsS http://127.0.0.1:8787/api/overview >/dev/null 2>&1; then
  launchctl submit -l local.gunpla.price.tracker -o "$PWD/server.log" -e "$PWD/server.log" -- "$PWD/.venv/bin/python" -m uvicorn app.main:app --app-dir "$PWD" --host 127.0.0.1 --port 8787
  for i in {1..60}; do
    curl -fsS http://127.0.0.1:8787/api/overview >/dev/null 2>&1 && break
    sleep 1
  done
fi
open http://127.0.0.1:8787/
