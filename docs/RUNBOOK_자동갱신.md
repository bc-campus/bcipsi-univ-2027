# 일일 자동 갱신 런북 — 승인 후 켜는 순서

## 1. 저장소에 넣을 것

```text
vendor/convert.py            # 데이터맨 convert.py (경로는 publish.py --convert 로 변경 가능)
vendor/supplements/          # convert.py 입력 매핑(데이터맨 산출물)
assets/frozen/               # 이 ZIP의 assets/frozen (=data/supplements/frozen 원본)
scripts/ config/ tests/ .github/workflows/ requirements.txt
```

## 2. 서비스 계정 키 등록 (총괄 경유 요청)

1. Drive 원본 파일을 서비스 계정 이메일에 **뷰어**로 공유.
2. GitHub 저장소 → Settings → Secrets and variables → Actions
   - Secret `GOOGLE_SERVICE_ACCOUNT_JSON` = 서비스 계정 키 JSON **전체 문자열**
   - Variable `DRIVE_FILE_ID` = 원본 파일 id
3. 키는 저장소·로그·산출물에 남기지 않습니다. `fetch_drive.py`는 키를 출력하지 않고,
   실행 기록에는 파일 id·이름·크기·sha256·수정시각만 남깁니다.

## 3. 켜기(매니저님 승인 후)

- Variable `AUTO_PUBLISH_ENABLED` = `true` 로 만드는 순간부터 매일 06:00 KST에 돕니다.
  값이 없으면 워크플로는 파일만 있고 **한 번도 실행되지 않습니다**.
- 첫 실행은 `workflow_dispatch` + `dry_run=true`로 검사만 해 보길 권합니다(게시 없음).

## 4. 매일 실행 흐름

1. 원본 내려받기 → sha256 기록
2. `convert.py` → `dist/data`
3. 고정 보완값·`ui-index.json` 생성
4. `check_data.py`: S·V → R → T → D
   - 중단 1건 → **종료코드 2**, `data/` 미변경, Actions 실패, 실패 메일
   - 경고 → 게시, 로그에 rule_id·키·수치·기준일
   - T7(수집 종료 후 갱신 없음) → **게시 스킵, 성공**. 실패 메일 없음
5. 통과 → `data/` 반영 + commit/push → Pages 반영(1~2분)

## 5. 실패했을 때

- 화면은 직전 정상본 그대로입니다(서비스 중단 없음).
- Actions 로그의 검사 요약에서 `rule_id`를 확인합니다.
  - `T4`/`T5` → 그날 수집이 비었거나 급감. 데이터맨에게 원본 확인 요청.
  - `S1~S5`/`V1~V5` → 원본 구조·값 변경. 데이터맨 매핑 수정 후 재실행.
  - `R1` → 승인 기준과 값이 달라짐. **승인 없이 게시 금지**, 총괄 검수.
- 값은 절대 손으로 고쳐 통과시키지 않습니다(원칙 §0). 다음 실행에서 원본에 그대로 있습니다.

## 6. 되돌리기

- 직전 성공 커밋으로 `data/`만 되돌리면 됩니다(`git revert <data 커밋>`).
- 워크플로를 멈추려면 Variable `AUTO_PUBLISH_ENABLED`를 지웁니다.
