#!/bin/sh
cd "$(dirname "$0")" || exit 1
PYTHON=""
for cand in \
  /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \
  /opt/homebrew/bin/python3 \
  /usr/local/bin/python3 \
  /Library/Developer/CommandLineTools/usr/bin/python3 \
  "$(command -v python3 2>/dev/null || true)"; do
  if [ -n "$cand" ] && [ -x "$cand" ] && "$cand" -I -B -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
    PYTHON="$cand"
    break
  fi
done
if [ -z "$PYTHON" ]; then
  echo '需要 Python 3.9 或更新版本，请先安装后重试。按回车键退出。'
  read -r answer
  exit 1
fi
exec "$PYTHON" -B server.py
