# ROAST COCKPIT v2 — 오즈터크 5kg (Artisan-Grade PWA)

오즈터크 5kg 로스터기를 위한 **단일 웹앱(PWA) 기반 로스팅 콕핏**입니다.
macOS 보안/Rosetta 충돌 문제를 없애기 위해 UI·시뮬레이터·예측·분석·재고·리포트를 모두 경량 웹앱(`index.html`)으로 통합하고, 실장비(M1 맥 + Phidget 1048 USB) 온도 연동만 별도의 초경량 로컬 WebSocket 센서 브릿지로 분리하는 아키텍처를 지향합니다.

---

## 주요 기능 (v2)

1. **Artisan 3-상태 즉시 반응 모드**
   - `데이터 수집 (ON)` ↔ `기록 시작 (REC)` ↔ `중지 (OFF)`
   - 자동 이벤트 감지 (투입 Charge / 터닝포인트 TP / 드라이엔드 DE / 배출 Drop)
   - 실시간 BT / ET / ΔBT(RoR) 차트, AUC, 크로스헤어
2. **경로적분(+120s) 열량 예측 코파일럿 & 시스템 연동 선행 알람 (`v2.2`)**
   - 화력 변화 시나리오 기반 향후 120초 온도·RoR 궤적 예측 및 Crash/Flick 감지
   - **특정 시점 N초 전 선행 예고 알람 (15/30/45/60초 전)**: 경로적분(+120s) 예측 곡선·고스트 커브·DTR 역산으로 DE 옐로우(자동 기준 연동), BT 온도, 로스팅 시간, 1C 후 경과, 목표 DTR, 고스트 1C/배출 시점의 실시간 카운트다운(`⏳`) 및 30초 전 선행 예고 발동
   - **4중 컴퓨터 시스템 알람 연동**: Web Audio 차임 + 한국어 음성 안내(TTS) + OS 시스템 알림 배너(`Notification API`) + M1 로컬 브릿지 연결 시 macOS 네이티브 알림센터·시스템 사운드(`osascript`/`afplay`/`say`)
   - **자동 마킹 시점 연동**: 자동 투입 / TP / DE(옐로우) / 배출 감지 시점에 즉시 시스템 알람 발송
3. **다중 배치 오버레이 비교 & Artisan `.alog` 임포트**
   - 2~3개 배치 동시 오버레이 (투입 / 1C 기준 정렬)
   - 기존 Artisan `.alog` 프로파일 불러오기
4. **SCA 5축 커핑/QC · 원가/생산 리포트 · iCloud 자동 동기화**
   - 배치별 SCA 커핑/QC 점수 기록
   - 감량률·원두 원가/kg·마진율 자동 계산 및 CSV/마크다운 리포트
   - Chrome File System Access API를 통한 iCloud Drive 폴더 자동 동기화
   - 라이트/다크 테마 전환 & PWA 오프라인 캐시 지원

---

## 파일 구조

```text
roast-cockpit/
├── index.html                    # ROAST COCKPIT v2.1 단일 웹앱 (PWA + Phidget WS 클라이언트)
├── manifest.webmanifest          # PWA 매니페스트 (Dock 독립 앱 / 아이콘 / standalone 모드)
├── sw.js                         # 오프라인 캐시 & 업데이트 감지 Service Worker
├── icons/                        # PWA & macOS Dock 앱 아이콘 (SVG / PNG)
├── bridge/
│   ├── phidget_bridge.py         # 초경량 무의존성 RFC 6455 WebSocket 센서 브릿지 (Phidget 1048 / --mock)
│   ├── setup_m1.sh               # M1 arm64 네이티브 1회 초기 세팅 (Phidget22 pure-Python만 설치)
│   ├── start_bridge.sh           # M1 arm64 네이티브 브릿지 실행 스크립트
│   └── install_launchagent.sh    # (선택) macOS 로그인 시 백그라운드 자동 실행 등록/해제
└── README.md
```

---

## M1 실장비 연동: Phidget 1048 초경량 WebSocket 브릿지

Artisan 설정(`Device.id = 34`, `USB 1048 Databridge 2xTC`, `32ms`)을 그대로 호환하며,
**`pydantic`/`uvicorn`/`numpy` 등 컴파일 패키지를 일절 쓰지 않아 macOS arm64 ↔ Rosetta(x86_64) 충돌이 구조적으로 발생하지 않습니다.**

### 1) 장비 없이 먼저 연동 테스트 (`--mock` 모드 — 패키지 설치 0개)

```bash
cd ~/Projects/roast-cockpit
./bridge/start_bridge.sh --mock
```

그다음 Dock의 `Roast Cockpit` 앱(또는 Chrome)에서 상단 **센서 소스 → `🔌 Phidget 1048 (WS)`**를 누르면 바로 `ws://127.0.0.1:8765`에 연결됩니다!

### 2) 실장비 Phidget 1048 USB 세팅 (최초 1회)

1. Phidgets 공식 macOS 드라이버(`.pkg`, Apple Silicon Universal) 1회 설치:
   https://www.phidgets.com/docs/OS_-_macOS
2. 브릿지 가상환경 세팅 (순수 Python `Phidget22` 1개만 설치):
   ```bash
   cd ~/Projects/roast-cockpit
   ./bridge/setup_m1.sh
   ```
3. 실행:
   ```bash
   ./bridge/start_bridge.sh
   ```
   - 기본 설정: `ws://127.0.0.1:8765` / `CH0=ET`, `CH1=BT` / `K-Type` / `32ms`
   - 웹앱 상단 `⚙️ 채널/보정`에서 **`⇄ BT↔ET 스왑`**, 열전대 타입(`K/J/E/T`), `BT/ET ±°C` 보정을 클릭 한 번으로 바꿀 수 있습니다.
4. (선택) M1 로그인 시 백그라운드 자동 실행 등록:
   ```bash
   ./bridge/install_launchagent.sh
   # 해제할 때: ./bridge/install_launchagent.sh --uninstall
   ```

---

## 업데이트 방법

- **Dock 독립 앱(PWA) 화면**: `main` 푸시 1분 후 앱을 다시 열거나 앱 안에서 **`Cmd + R`** (`Cmd + Shift + R`)
- **M1 로컬 브릿지 코드**: M1 터미널에서 `cd ~/Projects/roast-cockpit && git pull`

---

## GitHub Pages 주소

- 라이브 PWA: https://coffeedogma494-hue.github.io/roast-cockpit/

---

## M1 맥 로컬 클론 & Dock 독립 앱 등록

### 1) 로컬 동기화 (`git clone` / `git pull`)

```bash
mkdir -p ~/Projects && cd ~/Projects
git clone https://github.com/coffeedogma494-hue/roast-cockpit.git
cd roast-cockpit
```

### 2) Dock 독립 앱(PWA)으로 설치하기 (Chrome 권장)

> Chrome의 **iCloud 폴더 자동 동기화(`showDirectoryPicker`)**, **오프라인 PWA**, 그리고 HTTPS 페이지에서 로컬 브릿지(`ws://127.0.0.1:8765`) 연결을 모두 기본 지원합니다.

- **Chrome**: `https://coffeedogma494-hue.github.io/roast-cockpit/` 접속 → 주소창 우측 **앱 설치 아이콘** (또는 `⋮ → 전송, 저장 및 공유 → 페이지 앱으로 설치...`) → Dock 우클릭 **옵션 → Dock에 유지**
- **Safari (macOS Sonoma 이상)**: `파일 → Dock에 추가...`

---

## 향후 고도화 로드맵

- [x] GitHub Pages HTTPS 배포 & PWA (오프라인 캐시 / 테마 전환 / 업데이트 알림)
- [x] M1 실장비 연동: 초경량 무의존성 Phidget 1048 USB → `ws://127.0.0.1:8765` WebSocket 센서 브릿지 (`bridge/`) + 웹앱 실시간 WS 연동 UI
- [ ] 오즈터크 5kg 실측 데이터 기반 열역학 시뮬레이터 & 경로적분 파라미터 보정
- [ ] Artisan `.alog` 내보내기(Export) 및 멀티 프로파일 배치 관리 고도화
