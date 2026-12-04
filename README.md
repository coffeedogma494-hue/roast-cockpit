# ROAST COCKPIT v2 — 오즈터크 5kg (Artisan-Grade PWA)

오즈터크 5kg 로스터기를 위한 **단일 웹앱(PWA) 기반 로스팅 콕핏**입니다.
macOS 보안/Rosetta 충돌 문제를 없애기 위해 UI·시뮬레이터·예측·분석·재고·리포트를 모두 경량 웹앱(`index.html`)으로 통합하고, 실장비(M1 맥 + Phidget 1048 USB) 온도 연동만 별도의 초경량 로컬 WebSocket 센서 브릿지로 분리하는 아키텍처를 지향합니다.

---

## 주요 기능 (v2)

1. **Artisan 3-상태 즉시 반응 모드**
   - `데이터 수집 (ON)` ↔ `기록 시작 (REC)` ↔ `중지 (OFF)`
   - 자동 이벤트 감지 (투입 Charge / 터닝포인트 TP / 드라이엔드 DE / 배출 Drop)
   - 실시간 BT / ET / ΔBT(RoR) 차트, AUC, 크로스헤어
2. **경로적분(+120s) 열량 예측 코파일럿 & 스마트 알람**
   - 화력 변화 시나리오 기반 향후 120초 온도·RoR 궤적 예측 및 Crash/Flick 감지
   - Web Audio API 기반 스마트 알람 규칙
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
├── index.html              # ROAST COCKPIT v2 단일 웹앱 (GitHub Pages / PWA 엔트리)
├── manifest.webmanifest    # PWA 매니페스트 (Dock 독립 앱 / 아이콘 / standalone 모드)
├── sw.js                   # 오프라인 캐시용 Service Worker
├── icons/                  # PWA & macOS Dock 앱 아이콘 (SVG / PNG)
└── README.md
```

---

## GitHub Pages 활성화 (HTTPS PWA 배포)

1. GitHub 리포지토리 → **Settings** → **Pages**
2. **Build and deployment** → Source: **Deploy from a branch**
3. Branch: `main` / `/ (root)` 선택 후 **Save**
4. 잠시 후 `https://coffeedogma494-hue.github.io/roast-cockpit/` 에서 바로 접속 가능합니다.

---

## M1 맥 세팅 & Dock 독립 앱 등록

### 1) 로컬 동기화 (`git clone` / `git pull`)

```bash
mkdir -p ~/Projects && cd ~/Projects
git clone https://github.com/coffeedogma494-hue/roast-cockpit.git
cd roast-cockpit
```

이후 최신 버전을 받을 때:

```bash
git pull
```

### 2) Dock 독립 앱(PWA)으로 설치하기 (권장)

> **Tip:** Chrome의 **iCloud 폴더 자동 동기화(`showDirectoryPicker`)** 기능과 **오프라인 PWA**를 함께 쓰시려면 **Chrome + HTTPS(GitHub Pages) 또는 `http://localhost`** 조합을 권장합니다.

- **Chrome에서 Dock 독립 앱 설치 (iCloud 폴더 동기화 완전 지원)**
  1. Chrome에서 `https://coffeedogma494-hue.github.io/roast-cockpit/` 열기
  2. 주소창 오른쪽의 **앱 설치(컴퓨터+화살표 아이콘)** 클릭 → **설치**
     (또는 메뉴 `⋮` → **전송, 저장 및 공유** → **페이지 앱으로 설치...**)
  3. 생성된 `Roast Cockpit` 앱을 Dock에서 우클릭 → **옵션 → Dock에 유지**
- **Safari에서 Dock에 추가 (macOS Sonoma 이상)**
  1. Safari에서 `https://coffeedogma494-hue.github.io/roast-cockpit/` 열기
  2. 상단 메뉴 **파일 → Dock에 추가...** 클릭

### 3) M1 로컬 서버로 바로 띄우기 (오프라인 테스트 / 추후 로컬 브릿지 연동용)

```bash
cd ~/Projects/roast-cockpit
python3 -m http.server 4173 --bind 127.0.0.1
```

브라우저에서 `http://127.0.0.1:4173` 접속 (localhost 역시 Secure Context로 인식되어 PWA·iCloud 폴더 연결이 정상 동작합니다).

---

## 향후 고도화 로드맵

- [ ] M1 실장비 연동: 초경량 Phidget 1048 USB → `ws://127.0.0.1:8765` WebSocket 센서 브릿지 (`bridge/`)
- [ ] 웹앱 실시간 콕핏에 WebSocket 센서 소스 연결 / 재연결 / 필터링 UI 추가
- [ ] 오즈터크 5kg 실측 데이터 기반 열역학 시뮬레이터 & 경로적분 파라미터 보정
