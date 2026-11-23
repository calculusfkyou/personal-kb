#!/bin/bash
# 以 alias 模式打包成 ~/Applications/kb.app（連到原始碼，改程式不必重打包）
set -euo pipefail
cd "$(dirname "$0")"

uv run --extra app python setup.py py2app -A

DEST="$HOME/Applications/kb.app"
if [ -e "$DEST" ]; then
  id=$(/usr/libexec/PlistBuddy -c "Print :CFBundleIdentifier" "$DEST/Contents/Info.plist" 2>/dev/null || true)
  if [ "$id" != "local.personal-kb.app" ]; then
    echo "停止：$DEST 已存在，但不是 kb 的 app（CFBundleIdentifier=$id），不會覆蓋" >&2
    exit 1
  fi
  rm -rf "$DEST"
fi
mkdir -p "$HOME/Applications"
mv dist/kb.app "$DEST"
rm -rf build dist
echo "已建立 ~/Applications/kb.app，可以拖到 Dock"
