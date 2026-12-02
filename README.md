# orgalbum

중복 사진과 비슷한 사진(연사, 재저장본, 메신저로 받은 저해상도 사본 등)을 찾아
**가장 좋은 한 장만 남기고 자동으로 정리**하는 macOS용 명령줄 도구입니다.
MacBook Pro (Apple Silicon)에서 모든 CPU 코어로 병렬 분석합니다.

## 설치

```bash
git clone <이 저장소> orgalbum && cd orgalbum
./install.sh          # .venv 생성, ~/.local/bin/orgalbum 링크
```

Python 3.9 이상 필요 (`brew install python` 권장). HEIC(아이폰 사진) 지원 포함.

## 사용법

### 1. 폴더 정리 (가장 기본)

```bash
orgalbum clean ~/Pictures/사진정리
```

한 번에 다음을 수행합니다:

1. 폴더 안의 사진을 모두 찾고 (JPG, HEIC, PNG, WEBP, TIFF, GIF, BMP, AVIF, RAW)
2. 병렬로 분석 (해시, 지각 해시, 색상, 선명도, 촬영 시각 — 결과는 캐시되어 두 번째부터 빠름)
3. **완전 중복**(바이트 동일)과 **유사 사진**을 그룹으로 묶고
4. 그룹마다 베스트 컷(해상도·선명도·용량·원본 이름 기준)만 남기고 나머지를
   `<폴더>/_orgalbum/<실행시각>/removed/` 로 **이동** (원래 폴더 구조 유지)

같은 이름의 `.AAE`(편집 정보), `.XMP`, 라이브 포토 `.MOV` 도 함께 옮겨집니다.
`report.html` 에서 그룹별로 무엇이 남고 정리됐는지 썸네일로 확인할 수 있습니다.

```bash
orgalbum undo ~/Pictures/사진정리/_orgalbum/20261202-101500   # 전부 원위치
rm -rf ~/Pictures/사진정리/_orgalbum/20261202-101500/removed   # 확인 후 완전 삭제
```

### 2. 미리보기 후 실행

```bash
orgalbum scan ~/Pictures/사진정리          # 파일은 건드리지 않고 plan.json + report.html 만 생성
orgalbum apply ~/Pictures/사진정리/_orgalbum/<시각>-preview/plan.json
```

`plan.json` 에서 그룹을 지우거나 수정한 뒤 `apply` 할 수도 있습니다.

### 3. macOS 사진(Photos) 앱 라이브러리 정리

```bash
orgalbum photos             # 분석 → 정리 대상 일괄 삭제
orgalbum photos --dry-run   # 리포트만 보고 나중에: orgalbum apply <plan.json>
```

라이브러리를 직접 읽어 분석한 뒤, Apple 공식 PhotoKit API로 정리 대상을 **한 번에 삭제**합니다.
macOS가 "N장의 사진을 삭제하시겠습니까?" 확인창을 **한 번** 띄우므로 `삭제`만 누르면 됩니다
(이 확인창은 Apple 정책상 어떤 앱도 생략할 수 없습니다).
삭제된 사진은 '최근 삭제된 항목'에 30일간 보관되며, iCloud 사진을 쓰면 아이폰/아이패드에도 반영됩니다.

- **즐겨찾기(♥) 사진은 절대 삭제하지 않습니다.**
- iCloud "저장 공간 최적화" 상태여도 로컬 미리보기로 분석합니다.
- `--album-only`: 삭제하지 않고 `orgalbum 정리 대상` 앨범에 모으기만 합니다.
- 처음 실행 시 필요한 권한:
  - 시스템 설정 → 개인정보 보호 및 보안 → **전체 디스크 접근 권한** → 터미널 허용 (라이브러리 읽기)
  - "터미널이 사진에 접근하려고 합니다" → **허용** (삭제)
- 리포트/계획 파일 위치: `~/Pictures/orgalbum/<시각>-photos/`

## 옵션

| 옵션 | 설명 |
|---|---|
| `--level strict\|normal\|loose` | 유사 판정 강도. 기본 `normal` |
| `--time-window 초` | 유사 사진으로 묶을 최대 촬영 간격 (기본 600초, `-1` = 제한 없음) |
| `--exact-only` | 바이트까지 동일한 완전 중복만 정리 |
| `--dry-run` | 계획/리포트만 생성 (`scan` 과 동일) |
| `--trash` | 격리 폴더 대신 macOS 휴지통으로 (Finder '되돌려 놓기' 가능) |
| `--album-only` | (photos) 삭제 대신 앨범에 모으기만 |
| `--out DIR` | 계획·리포트·격리 폴더 위치 지정 |
| `--no-report` | HTML 리포트 생략 |
| `--no-raw` | RAW 파일 제외 |
| `--no-sidecars` | .AAE/.XMP/.MOV 동반 이동 안 함 |
| `--workers N` | 병렬 프로세스 수 (기본: 코어 수) |
| `--no-cache` | 분석 캐시 미사용 (캐시: `~/Library/Caches/orgalbum/`) |

## 판정 방식

- **완전 중복**: SHA-256 이 같은 파일 (사진 앱 모드에서는 Photos 의 fingerprint). 촬영 시각과 무관하게 정리.
  남기는 쪽: 즐겨찾기 > `copy`, `(1)`, `복사본` 같은 이름이 아닌 것 > 오래된 파일 > 짧은 경로.
- **유사 사진**: pHash + dHash(64비트) 해밍 거리, 4×4 색상 차이, 가로세로비가 모두 기준 이내.
  - *거의 동일*(리사이즈·재압축·메타데이터만 다름)은 촬영 시각과 무관하게 묶음.
  - 그 외 유사 사진(연사, 살짝 다른 구도)은 **둘 다 촬영 시각이 있고 `--time-window` 안**일 때만 묶음.
    → 비슷하게 생긴 스크린샷이나 문서 사진이 잘못 묶이는 것을 방지.
  - A~B, B~C 가 비슷해도 A와 C가 다르면 같은 그룹이 되지 않도록 베스트 컷 기준으로 묶음.
  - 남기는 쪽: 해상도 45% + 선명도(라플라시안 분산) 40% + 파일 크기 15% (+ 메타데이터 유무).

| level | pHash | dHash | 색상 |
|---|---|---|---|
| strict | ≤4 | ≤6 | ≤0.05 |
| normal | ≤8 | ≤10 | ≤0.08 |
| loose | ≤12 | ≤14 | ≤0.11 |

## 안전장치

- 기본 동작은 삭제가 아니라 **이동** → `orgalbum undo` 로 완전 복원.
- 남길 사진이 실제로 존재할 때만 나머지를 옮김. 계획 이후 크기가 바뀐 파일은 건너뜀.
- 같은 계획을 두 번 실행하지 않음. `_orgalbum` 작업 폴더와 숨김 폴더는 스캔하지 않음.
- `.photoslibrary` 번들 내부를 폴더 모드로 건드리지 않음 (라이브러리 손상 방지).

## 개발

```bash
.venv/bin/pip install -e ".[dev]" && .venv/bin/pytest -q
```
