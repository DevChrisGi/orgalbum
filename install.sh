#!/bin/bash
# orgalbum 설치 (macOS, Apple Silicon)
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
  done
fi
[ -z "$PY" ] && { echo "python3 가 필요합니다: brew install python"; exit 1; }
echo "Python: $($PY --version)"

$PY -m venv .venv
.venv/bin/pip install -q --upgrade pip
if [ "$(uname)" = "Darwin" ]; then
  .venv/bin/pip install -q -e ".[photos,ai]" || .venv/bin/pip install -q -e ".[ai]" || .venv/bin/pip install -q -e .
else
  .venv/bin/pip install -q -e .
fi

mkdir -p "$HOME/.local/bin"
ln -sf "$(pwd)/.venv/bin/orgalbum" "$HOME/.local/bin/orgalbum"
echo
echo "설치 완료: $HOME/.local/bin/orgalbum"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *)
  echo "PATH 에 추가하세요:  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.zshrc && source ~/.zshrc";;
esac
echo "사용법: orgalbum --help"
