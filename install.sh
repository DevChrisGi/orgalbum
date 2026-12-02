#!/bin/bash
# orgalbum 설치 (macOS, Apple Silicon). 사용법: ./install.sh
set -euo pipefail
cd "$(dirname "$0")"

if [ "$(uname)" != "Darwin" ]; then
  echo "참고: macOS 가 아니므로 사진 앱/AI 기능 없이 설치합니다."
fi

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
      PY="$c"; break
    fi
  done
fi
if [ -z "$PY" ]; then
  echo "Python 3.9 이상이 필요합니다."
  echo "  macOS 창이 뜨면 '설치'를 누른 뒤 다시 ./install.sh 를 실행하세요."
  echo "  (또는 https://www.python.org/downloads/ 에서 설치)"
  exit 1
fi
echo "Python: $($PY --version)"

echo "[1/3] 가상환경 만드는 중 (.venv)"
$PY -m venv .venv
.venv/bin/python -m pip install -q --upgrade pip

echo "[2/3] 필요한 패키지 설치 중 (몇 분 걸릴 수 있음)"
if [ "$(uname)" = "Darwin" ]; then
  if ! .venv/bin/python -m pip install -q ".[photos,ai]"; then
    echo "  사진 앱 연동 패키지 설치 실패 → 기본 기능만 설치합니다."
    .venv/bin/python -m pip install -q ".[ai]" || .venv/bin/python -m pip install -q .
  fi
else
  .venv/bin/python -m pip install -q .
fi

echo "[3/3] orgalbum 명령 등록"
mkdir -p "$HOME/.local/bin"
ln -sf "$(pwd)/.venv/bin/orgalbum" "$HOME/.local/bin/orgalbum"
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *)
    RC="$HOME/.zshrc"; [ "${SHELL##*/}" = "bash" ] && RC="$HOME/.bash_profile"
    if ! grep -qs 'orgalbum-path' "$RC"; then
      printf '\nexport PATH="$HOME/.local/bin:$PATH"  # orgalbum-path\n' >> "$RC"
    fi
    echo "  PATH 에 ~/.local/bin 을 추가했습니다 ($RC). 터미널을 새로 열면 적용됩니다."
    ;;
esac

echo
echo "설치 완료!  새 터미널에서:"
echo "  orgalbum photos                 # 사진 앱 정리"
echo "  orgalbum clean ~/Pictures/폴더   # 폴더 정리"
echo "  (지금 바로 쓰려면: $HOME/.local/bin/orgalbum photos)"
