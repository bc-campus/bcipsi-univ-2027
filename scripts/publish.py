#!/usr/bin/env python3
"""일일 자동 갱신 오케스트레이터 — 원본 읽기 → convert.py → 검사 → 통과 시에만 게시

순서(설계서 3장 · 분석매니아 규칙표 §4)
  1) Drive 원본 내려받기(서비스 계정, 해시 기록)
  2) convert.py 로 dist/data 생성
  3) 고정 보완값·ui-index 생성
  4) check_data.py (S·V → R → T → D, 종료코드 2 = 중단)
  5) 통과/경고 → data/ 반영 + 커밋(또는 --no-commit 이면 파일만)
     T7(수집 종료 후 갱신 없음) → 게시 스킵, 성공 종료
  중단이면 data/를 건드리지 않는다 → Pages는 직전 정상본을 계속 서비스한다.

사용
  python3 scripts/publish.py --file-id <ID> --commit
  python3 scripts/publish.py --xlsx 로컬.xlsx --no-commit          # 로컬 시험
종료코드: 0 게시/스킵(성공) · 2 중단(검사 실패) · 3 단계 오류
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(cmd, **kw):
    print('$', ' '.join(cmd[:3] + (['…'] if len(cmd) > 3 else [])))
    p = subprocess.run(cmd, cwd=ROOT, **kw)
    return p.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--file-id', default=os.environ.get('DRIVE_FILE_ID'))
    ap.add_argument('--xlsx', help='로컬 원본(시험용). 없으면 Drive에서 받는다')
    ap.add_argument('--convert', default='vendor/convert.py', help='데이터맨 convert.py 경로')
    ap.add_argument('--data', default='data', help='게시되는 데이터 디렉터리')
    ap.add_argument('--baseline', default='tests/baseline_수시2차.json')
    ap.add_argument('--commit', action='store_true', help='통과 시 git commit/push')
    ap.add_argument('--no-commit', action='store_true')
    ap.add_argument('--run-date', default=None)
    ap.add_argument('--skip-source-check', action='store_true',
                    help='원본 행 검사(S·V) 없이 data/ 검사만 (원본 미보관 환경·시험용)')
    a = ap.parse_args()

    run_date = a.run_date or datetime.now(KST).date().isoformat()
    work = tempfile.mkdtemp(prefix='daily-')
    xlsx = a.xlsx
    src_info = {'kind': 'local', 'path': a.xlsx}
    if not xlsx:
        if not a.file_id:
            print('게시: --file-id 또는 --xlsx 필요', file=sys.stderr)
            return 3
        xlsx = os.path.join(work, 'source.xlsx')
        info_json = os.path.join(work, 'source.json')
        rc = run([sys.executable, 'scripts/fetch_drive.py', '--file-id', a.file_id,
                  '--out', xlsx, '--info-out', info_json])
        if rc != 0:
            return 3
        src_info = json.load(open(info_json, encoding='utf-8'))

    dist = os.path.join(work, 'dist')
    os.makedirs(os.path.join(dist, 'data'), exist_ok=True)

    # 2) 변환
    if not os.path.exists(os.path.join(ROOT, a.convert)):
        print(f'게시: convert.py 없음 — {a.convert} (데이터맨 산출물을 vendor/에 둔다)', file=sys.stderr)
        return 3
    rc = run([sys.executable, a.convert, '--xlsx', xlsx, '--out', os.path.join(dist, 'data')])
    if rc != 0:
        print('게시: 변환 실패 — 게시하지 않는다(직전 화면 유지)', file=sys.stderr)
        return 2

    # 3) 고정 보완값 + ui-index
    frozen_src = os.path.join(ROOT, 'assets', 'frozen')
    if os.path.isdir(frozen_src):
        shutil.copytree(frozen_src, os.path.join(dist, 'data', 'supplements', 'frozen'), dirs_exist_ok=True)
    rc = run([sys.executable, 'scripts/build_ui_index.py', '--data', os.path.join(dist, 'data')])
    if rc != 0:
        return 3

    # 4) 검사
    summary = os.path.join(dist, 'checks.json')
    args = [sys.executable, 'scripts/check_data.py', '--data', os.path.join(dist, 'data'),
            '--run-date', run_date, '--summary-out', summary]
    if a.skip_source_check:
        args += ['--skip-source']
    else:
        args += ['--xlsx', xlsx]
    if os.path.exists(os.path.join(ROOT, a.baseline)):
        args += ['--baseline', os.path.join(ROOT, a.baseline)]
    rc = run(args)
    if rc == 2:
        print('게시 중단(검사 실패) — data/ 미변경 · 직전 화면 유지', file=sys.stderr)
        return 2
    if rc == 3:
        print('게시 스킵(T7: 수집 종료 후 갱신 없음) — 성공으로 종료')
        return 0
    if rc != 0:
        return 3

    # 5) 게시
    target = os.path.join(ROOT, a.data)
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(os.path.join(dist, 'data'), target)
    meta = {'published_at': datetime.now(KST).isoformat(timespec='seconds'),
            'run_date': run_date, 'source': src_info}
    json.dump(meta, open(os.path.join(target, 'published.json'), 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
    print('게시 반영:', a.data)

    if a.commit and not a.no_commit:
        for cmd in (['git', 'add', a.data], ['git', 'commit', '-m',
                    f'data: 일일 갱신 {run_date} (generation {src_info.get("sha256", "")[:12]})']):
            if run(cmd) != 0:
                print('게시: git 단계 실패', file=sys.stderr)
                return 3
        if run(['git', 'push']) != 0:
            return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
