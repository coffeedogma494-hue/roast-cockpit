#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV_DIR="$SCRIPT_DIR/.venv"

# Apple Silicon(M1/M2/M3/M4)에서 Rosetta(x86_64) 셸로 열려 있어도 네이티브 arm64로 강제 실행
if [[ "$(uname -s)" == "Darwin" ]] && [[ "$(sysctl -in hw.optional.arm64 2>/dev/null || echo 0)" == "1" ]] && [[ "$(uname -m)" != "arm64" ]]; then
  echo "[M1 Guard] Rosetta(x86_64) 감지 -> arm64 네이티브로 재실행합니다..."
  exec arch -arm64 "$0" "$@"
fi

echo "============================================================"
echo " ROAST COCKPIT — M1 Phidget 1048 브릿지 1회 초기 세팅"
echo " Arch: $(uname -m) | OS: $(uname -s)"
echo "============================================================"

# 1. Phidget22 macOS 프레임워크(드라이버) 확인
if [[ "$(uname -s)" == "Darwin" ]]; then
  if [[ -d "/Library/Frameworks/Phidget22.framework" ]]; then
    echo "✅ Phidget22.framework 감지됨 (/Library/Frameworks/Phidget22.framework)"
  else
    echo "⚠️  /Library/Frameworks/Phidget22.framework 가 아직 설치되어 있지 않습니다."
    echo "   실장비(Phidget 1048 USB) 연결 전 아래 공식 macOS 드라이버(.pkg)를 1회 설치해 주세요:"
    echo "   https://www.phidgets.com/docs/OS_-_macOS"
    echo "   (드라이버 없이도 '--mock' 모드로 웹앱 연동 테스트는 바로 가능합니다!)"
    echo ""
  fi
fi

# 2. Python 확인
PYTHON_BIN="$(command -v python3 || true)"
if [[ -z "$PYTHON_BIN" ]]; then
  echo "❌ python3를 찾을 수 없습니다. macOS에서 'xcode-select --install' 또는 Homebrew python3를 설치해 주세요."
  exit 1
fi
echo "✅ Python: $("$PYTHON_BIN" --version) ($PYTHON_BIN)"

# 3. 초경량 가상환경 생성 & 순수 Python Phidget22 패키지 1개만 설치 (컴파일 의존성 0개)
if [[ ! -d "$VENV_DIR" ]]; then
  echo "📦 가상환경 생성 중: $VENV_DIR"
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

echo "📦 Phidget22(pure-Python ctypes 래퍼) 설치/업데이트 중..."
"$VENV_DIR/bin/python3" -m pip install --upgrade pip >/dev/null
"$VENV_DIR/bin/python3" -m pip install --upgrade Phidget22

echo ""
echo "🎉 세팅 완료! 이제 아래 명령으로 브릿지를 실행할 수 있습니다:"
echo "  • 장비 없이 테스트(Mock) : ./bridge/start_bridge.sh --mock"
echo "  • 실장비 Phidget 1048    : ./bridge/start_bridge.sh"
echo "  • 로그인 시 자동 실행 등록: ./bridge/install_launchagent.sh"
