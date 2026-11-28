# 대시보드 구조 개편 3단계 — 개발자 산출물 (2026-11-28)

데이터맨 `convert.py` 산출물로 로더를 교체하고, 탭 진입 시 지연 로딩과 일일 자동 갱신
워크플로를 붙인 결과물입니다. **화면 레이아웃·표시 숫자는 승인 기준(index.html `3965a61d`)과
동일**하며, push·Pages 게시·Actions 활성화는 하지 않았습니다(파일만 작성).

## 무엇이 바뀌었나

| 항목 | 2단계(현재) | 3단계(이번) |
|---|---|---|
| 데이터 출처 | 현재 HTML에서 임시 추출 | **데이터맨 `convert.py` 산출물 직결**(경로·키 그대로) |
| 첫 화면 로딩 | 6개 탭 파일 전부 | **manifest + overview·compare·daily + 고정 보완값**만 |
| 계열·전형·학과랭킹·대학상세 | 첫 화면에 포함 | **탭 진입 시 로드**(t2 17.9KB / t6 88.2KB) |
| 자동 갱신 | 없음 | GitHub Actions 워크플로 + 검사 엔진(규칙 29항목) |
| 탭 요청 처리 | 앞 탭 로딩 중 다음 탭 요구가 사라짐 | **큐로 이어받기**(연속 전환 9/9 통과) |

## 구성

```
index.html                  # 146,711 B · 렌더 함수·문구·CSS는 승인본 그대로, 로더만 교체
vendor/convert.py           # 데이터맨 변환기(기본 경로) + 매핑 입력 supplements/ 8종
data/                       # 데이터맨 convert.py 산출물(경로·키 동일) + ui-index.json
  manifest.json  ui-index.json  page_constants.json
  2027/{수시1차,수시2차}/{overview,daily,compare,fields,types,detail}.json
  supplements/frozen/univ_history/{회차}.json(.toplow.json)   # 2026 실적·주력전형(재생성 불가)
scripts/
  check_data.py             # 이상치 규칙 29항목(분석매니아 규칙표 v1) 구현
  build_ui_index.py         # 첫 화면 배지·정합성 합계 인덱스(게시 단계 산출)
  fetch_drive.py            # 드라이브 원본 내려받기(서비스 계정, 키 미기록)
  publish.py                # 읽기→convert→검사→통과 시에만 게시
config/outlier_rules.json   # 규칙표 기계 판독본(임계값·조치)
.github/workflows/daily-update.yml
tests/test_rules.py         # 규칙별 고장 입력 30시험
docs/                       # 검증결과·미검증·데이터계약·런북
assets/frozen/              # 배포 때 data/로 복사되는 고정 보완값 원본
```

## 로컬 실행

```bash
python3 -m http.server 8830
# http://127.0.0.1:8830/index.html          → 오늘 기준 회차(수시2차)
# http://127.0.0.1:8830/index.html?p=수시1차
# http://127.0.0.1:8830/index.html?p=정시    → 「데이터 없음」
```
`file://` 직접 열기는 JSON fetch가 막혀 HTTP로 열어야 합니다(Pages 배포에는 영향 없음).

## 검사·시험

```bash
python3 tests/test_rules.py                                     # 30/30 통과
python3 scripts/check_data.py --data data --skip-source --run-date 2026-11-28
python3 scripts/check_data.py --data data --skip-source --backtest-out backtest.csv
```

## 하지 않은 것(지시 ④)

- GitHub push·Pages 게시·Actions 활성화: 워크플로 파일만 작성. 저장소 변수
  `AUTO_PUBLISH_ENABLED`를 만들지 않으면 schedule 이벤트가 와도 잡이 돌지 않습니다.
- 서비스 계정 키: 이 산출물 어디에도 없습니다. 등록은 총괄 경유로 요청합니다(런북 §2).
