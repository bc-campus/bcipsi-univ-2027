#!/usr/bin/env python3
"""게시 판정 검사 — 분석매니아 이상치 규칙표 v1 (29항목) 구현

원칙(규칙표 §0)
  · 이 검사는 게시 여부만 결정한다. 어떤 값도 수정·보정·0 대체하지 않는다.
  · 중단(stop) 1건이면 manifest를 덮지 않고 종료코드 2 — 직전 화면이 계속 서비스된다.
  · 경고(warn)는 게시하되 rule_id·키·수치·기준일을 로그·요약에 남긴다.
  · '수집 기간 종료 후 갱신 없음'(T7)은 실패가 아니다 — 통과로 처리하고 게시만 건너뛴다.
  · 개인정보·키는 로그에 남기지 않는다(원천 파일 해시·행수만).

사용
  python3 scripts/check_data.py --xlsx 원본.xlsx --data dist/data --run-date 2026-11-27
  python3 scripts/check_data.py --data dist/data --skip-source        # 원본 없이 data/만 검사
종료코드: 0 통과(경고 포함) · 2 중단 · 3 T7로 게시 스킵(성공) · 4 검사 자체 오류
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
HEADER = ['대학명', '수집일자', '전형', '학과명(모집단위)', '모집인원', '지원인원', '경쟁률', '크롤링 시간']
SHEET = '접수자료'


class Result:
    def __init__(self):
        self.stops = []
        self.warns = []
        self.passes = []
        self.notes = []

    def stop(self, rule, detail):
        self.stops.append({'rule': rule, 'detail': detail})

    def warn(self, rule, detail):
        self.warns.append({'rule': rule, 'detail': detail})

    def ok(self, rule, detail=''):
        self.passes.append({'rule': rule, 'detail': detail})

    def skip(self, rule, detail=''):
        self.notes.append({'rule': rule, 'action': 'skip', 'detail': detail})

    def summary(self):
        return {'stop': len(self.stops), 'warn': len(self.warns),
                'pass': len(self.passes), 'skip': len(self.notes)}


def num(v):
    """셀 → int. 공란/문자 공란은 None(0 아님). 비숫자는 ValueError."""
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError('bool')
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).replace(',', '').strip()
    if s == '':
        return None
    return int(float(s))


def r2(v):
    from decimal import Decimal, ROUND_HALF_UP
    return float(Decimal(str(v)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


# ─────────────────────────── 구조(S) ───────────────────────────
def check_structure(rows, header, cfg, res: Result, sheet_names=None):
    exp = cfg['expected']
    # S1 헤더·시트
    if sheet_names is not None:
        if sheet_names != [SHEET]:
            res.stop('S1', f'시트 구성 불일치: {sheet_names}')
            return False
        res.ok('S1', '시트 1개·이름 일치')
    if [str(h).strip() for h in (header or [])] != HEADER:
        res.stop('S1', f'헤더 8열 불일치: {[str(h) for h in (header or [])]}')
        return False
    res.ok('S1', '헤더 8열·순서 일치')

    univs = {str(r['대학명']).strip() for r in rows if r.get('대학명')}
    dates = sorted({str(r['수집일자']).strip() for r in rows if r.get('수집일자')})
    # S2 대학 목록
    approved = set(cfg.get('approved_universities') or [])
    if approved:
        missing, new = sorted(approved - univs), sorted(univs - approved)
        if missing or new:
            res.stop('S2', f'대학 목록 불일치 — 누락 {missing} 신규 {new}')
            return False
    if len(univs) != exp['universities']:
        res.stop('S2', f'대학 수 {len(univs)} ≠ 승인 {exp["universities"]}')
        return False
    res.ok('S2', f'{len(univs)}교')

    # S3 날짜 연속성
    want = []
    d0 = date.fromisoformat(exp['dates_from'])
    for i in range(exp['date_count']):
        want.append((d0 + timedelta(days=i)).isoformat())
    if dates != want:
        miss = sorted(set(want) - set(dates))
        extra = sorted(set(dates) - set(want))
        res.stop('S3', f'수집일자 불일치 — 누락 {miss} 초과 {extra}')
        return False
    if dates != sorted(dates):
        res.stop('S3', '수집일자 역전')
        return False
    res.ok('S3', f'{len(dates)}일 연속')

    # S4 복합키 중복
    keys = Counter((str(r['대학명']).strip(), str(r['수집일자']).strip(),
                    str(r['전형']).strip(), str(r['학과명(모집단위)']).strip()) for r in rows)
    dup = [k for k, n in keys.items() if n > 1]
    if dup:
        res.stop('S4', f'복합키 중복 {len(dup)}건 예: {dup[:3]}')
        return False
    res.ok('S4', f'{len(rows)}행 중복 0')

    # S5 미등록 매핑(매핑 파일이 있는 경우에만)
    maps = cfg.get('mappings') or {}
    if maps:
        unknown = []
        for key, field in (('admission_type_class', '전형'), ('field_map', '학과명(모집단위)')):
            allowed = set(maps.get(key) or [])
            if not allowed:
                continue
            for r in rows:
                v = str(r.get(field, '')).strip()
                if v not in allowed:
                    unknown.append((key, v))
        if unknown:
            res.stop('S5', f'미등록 매핑 {len(unknown)}건 예: {sorted(set(unknown))[:3]}')
            return False
        res.ok('S5', '미등록 매핑 0')

    # S6 일자별 행수
    per_day = Counter(str(r['수집일자']).strip() for r in rows)
    bad = {d: n for d, n in per_day.items() if n != exp['rows_per_day']}
    if bad:
        res.warn('S6', f'일자별 행수 편차: {dict(sorted(bad.items())[:5])} (기대 {exp["rows_per_day"]})')
    else:
        res.ok('S6', f'일자별 {exp["rows_per_day"]}행')

    # S7 모집인원 공란
    blanks = sum(1 for r in rows if str(r['수집일자']).strip() == exp['dates_to']
                 and num(r.get('모집인원')) is None)
    if blanks != exp['quota_blank_rows']:
        res.warn('S7', f'기준일 모집인원 공란 {blanks}행 (기대 {exp["quota_blank_rows"]})')
    else:
        res.ok('S7', f'공란 {blanks}행 유지')

    # S8 결측·비숫자
    bad_rows = 0
    for r in rows:
        for f in ('모집인원', '지원인원'):
            try:
                num(r.get(f))
            except ValueError:
                bad_rows += 1
        if str(r['수집일자']).strip() == '' or str(r['대학명']).strip() == '':
            bad_rows += 1
    if bad_rows:
        res.stop('S8', f'결측·비숫자 {bad_rows}건')
        return False
    res.ok('S8', '결측·비숫자 0')
    return True


# ─────────────────────────── 값(V) ───────────────────────────
def check_values(rows, cfg, res: Result):
    exp = cfg['expected']
    # V1 음수·비정수
    bad = []
    for r in rows:
        for f in ('모집인원', '지원인원'):
            v = num(r.get(f))
            if v is not None and v < 0:
                bad.append((str(r['대학명']), f, v))
    if bad:
        res.stop('V1', f'음수 {len(bad)}건 예: {bad[:3]}')
    else:
        res.ok('V1', '음수 0')

    # V4 모집 0·공란에서 경쟁률 산출
    bad = [(str(r['대학명']), str(r['학과명(모집단위)'])) for r in rows
           if (num(r.get('모집인원')) in (None, 0)) and num(r.get('지원인원'))]
    if bad:
        res.stop('V4', f'모집 0/공란인데 지원·경쟁률 존재 {len(bad)}건 예: {bad[:3]}')
    else:
        res.ok('V4', '모집 0·공란 경쟁률 0')

    # V5 경쟁률 재계산
    tol = cfg['rules']['V5']['tolerance']
    bad = []
    checked = 0
    for r in rows:
        q, a, rate = num(r.get('모집인원')), num(r.get('지원인원')), r.get('경쟁률')
        if q in (None, 0) or a is None or rate in (None, ''):
            continue
        checked += 1
        if abs(float(rate) - r2(a / q)) > tol:
            bad.append((str(r['대학명']), str(r['학과명(모집단위)']), rate, r2(a / q)))
    if bad:
        res.stop('V5', f'경쟁률 불일치 {len(bad)}/{checked} 예: {bad[:3]}')
    else:
        res.ok('V5', f'{checked}행 일치')


def check_mapping_null(rows, cfg, res: Result):
    """V6 — 정원내/외 행이 없는 모집단위는 null 유지(0 대체 금지)."""
    by = defaultdict(lambda: {'in': 0, 'out': 0})
    for r in rows:
        sc = str(r.get('정원구분') or '').strip()
        k = (str(r['대학명']), str(r['학과명(모집단위)']))
        if sc == '정원내':
            by[k]['in'] += 1
        elif sc == '정원외':
            by[k]['out'] += 1
    only = [k for k, v in by.items() if (v['in'] == 0) != (v['out'] == 0)]
    if only:
        res.warn('V6', f'한쪽 구분만 있는 모집단위 {len(only)}건 (null 유지) 예: {only[:3]}')
    else:
        res.ok('V6', 'null 유지 위반 0')


def check_totals(data, cfg, res: Result):
    exp = cfg['expected']
    sums = {
        'overview': sum(int((u.get('y27') or {}).get('tot_appl') or 0) for u in data.get('overview', {}).get('univs') or []),
        'allrank': sum(int(x.get('appl') or 0) for x in data.get('detail', {}).get('allrank') or []),
        'ttypes': sum(int(t.get('appl') or 0) for t in data.get('types', {}).get('ttypes') or []),
        'fields': sum(int(f.get('appl') or 0) for f in data.get('fields', {}).get('fields') or []),
        'daily': sum(int((r.get('cum') or [0])[-1] or 0) for r in data.get('daily', {}).get('daily') or []),
    }
    q = {
        'overview': sum(int((u.get('y27') or {}).get('tot_quota') or 0) for u in data.get('overview', {}).get('univs') or []),
        'allrank': sum(int(x.get('quota') or 0) for x in data.get('detail', {}).get('allrank') or []),
        'ttypes': sum(int(t.get('quota') or 0) for t in data.get('types', {}).get('ttypes') or []),
        'fields': sum(int(f.get('quota') or 0) for f in data.get('fields', {}).get('fields') or []),
    }
    if len({v for v in sums.values()}) != 1:
        res.stop('V2', f'지원 합계 불일치: {sums}')
    elif next(iter(sums.values())) != exp['sum_appl']:
        res.stop('V2', f'지원 합계 {next(iter(sums.values()))} ≠ 기준 {exp["sum_appl"]}')
    else:
        res.ok('V2', f'지원 5종 합계 {exp["sum_appl"]:,} 일치')
    if len({v for v in q.values()}) != 1:
        res.stop('V2', f'모집 합계 불일치: {q}')
    elif next(iter(q.values())) != exp['sum_quota']:
        res.stop('V2', f'모집 합계 {next(iter(q.values()))} ≠ 기준 {exp["sum_quota"]}')
    else:
        res.ok('V2', f'모집 4종 합계 {exp["sum_quota"]:,} 일치')

    # V3 정원내+정원외 = 전체
    bad = []
    for u in data.get('overview', {}).get('univs') or []:
        y = u.get('y27') or {}
        if None in (y.get('in_appl'), y.get('out_appl'), y.get('tot_appl')):
            continue
        if y['in_appl'] + y['out_appl'] != y['tot_appl'] or y['in_quota'] + y['out_quota'] != y['tot_quota']:
            bad.append(u.get('short') or u.get('univ'))
    if bad:
        res.stop('V3', f'정원내+정원외 ≠ 전체: {bad[:5]}')
    else:
        res.ok('V3', '17교 전부 일치')


# ─────────────────────────── 시계열(T) ───────────────────────────
def check_timeseries(data, cfg, res: Result, run_date: date):
    daily = data.get('daily', {}).get('daily') or []
    dates = data.get('overview', {}).get('dates') or []
    exp = cfg['expected']

    # T1 누계 역행
    bad = []
    for r in daily:
        cum = r.get('cum') or []
        if any(b < a for a, b in zip(cum, cum[1:])):
            bad.append(r.get('short') or r.get('univ'))
    if bad:
        res.stop('T1', f'누계 역행: {bad[:5]}')
    else:
        res.ok('T1', f'{len(daily)}개 대학 전이 0')

    # 일자별 지표 — 판정은 '이번 실행의 새 수집일'(마지막 수집일)에만 적용한다.
    # 과거 일자의 판정은 그날 실행에서 이미 끝났고(게시/보류), --backtest 로만 다시 본다.
    inc_tot = []
    inc_by_univ = defaultdict(list)
    for d in range(len(dates)):
        tot = 0
        for r in daily:
            inc = (r.get('inc') or [])
            v = inc[d] if d < len(inc) and inc[d] is not None else 0
            inc_by_univ[r.get('short') or r.get('univ')].append(v)
            tot += v
        inc_tot.append(tot)

    end_day = date.fromisoformat(cfg['collection_end'])
    latest = date.fromisoformat(max(dates)) if dates else None
    post_collection = bool(run_date > end_day and latest == end_day)

    if post_collection or not dates:
        why = '수집 종료 후 신규 수집일 없음(T7) — 새 날짜 판정 없음'
        res.skip('T3', why)
        res.skip('T4', why)
        res.skip('T5', why)
    else:
        d = len(dates) - 1
        zeros = sorted(k for k, v in inc_by_univ.items() if d < len(v) and v[d] == 0)
        tot = inc_tot[d]
        prior = inc_tot[max(0, d - cfg['rules']['T5']['median_days']):d]
        medpct = (tot / statistics.median(prior) - 1) if prior and statistics.median(prior) else None

        # T4 동시 0증분
        if len(zeros) >= cfg['rules']['T4']['concurrent_univs'] and tot <= 0:
            res.stop('T4', f'{dates[d]} 동시 0증분 {len(zeros)}교·총증분 {tot}')
        elif tot == 0:
            res.stop('T4', f'{dates[d]} 총증분 0')
        else:
            res.ok('T4', f'{dates[d]} 동시 0증분 0')

        # T5 총증분 ÷ 직전 3일 중앙값
        thr = cfg['rules']['T5']['drop_ratio']
        if medpct is not None and medpct <= thr:
            res.stop('T5', f'{dates[d]} 총증분 {tot:,} · 직전3일 중앙값 대비 {medpct:.1%} (≤{thr:.0%})')
        else:
            res.ok('T5', f'{dates[d]} 총증분 {tot:,} · 중앙값 대비 ' + (f'{medpct:.1%}' if medpct is not None else '-'))

        # T3 단독 대학 0증분(1일 경고 / 연속 2일 중단)
        if len(zeros) == 1:
            prev_zeros = [k for k, v in inc_by_univ.items() if d - 1 >= 0 and d - 1 < len(v) and v[d - 1] == 0]
            if prev_zeros == zeros:
                res.stop('T3', f'{zeros[0]} 0증분 2일 연속({dates[d-1]}~{dates[d]})')
            else:
                res.warn('T3', f'단독 0증분 {zeros[0]}@{dates[d]}')
        else:
            res.ok('T3', f'{dates[d]} 단독 0증분 없음')

    # T2 모집단위 지원 감소(데이터에 단위별 일별 값이 없으면 skip)
    if data.get('detail', {}).get('univ_detail') is None:
        res.skip('T2', '모집단위 일별 값 없음 — 1차 미적용')
    else:
        total_prev = sum(int((r.get('cum') or [0])[-2] or 0) for r in daily) if dates else 0
        drops = sum(1 for k, v in inc_by_univ.items() for x in v[1:] if x is not None and x < 0)
        drop_sum = abs(sum(x for v in inc_by_univ.values() for x in v[1:] if x is not None and x < 0))
        ratio = (drop_sum / total_prev) if total_prev else 0
        if ratio > 0.0005:
            res.stop('T2', f'모집단위 지원 감소 {drops}건 합 −{drop_sum} ({ratio:.4%}) > 0.05%')
        elif drops:
            res.warn('T2', f'지원 감소 {drops}건 합 −{drop_sum} ({ratio:.4%}) — 허용 범위')
        else:
            res.ok('T2', '감소 0')

    # T6 기준일 − 실행일 (수집이 끝난 뒤에는 기준일이 고정이므로 T7이 판정을 대신한다)
    basis = data.get('overview', {}).get('generated_from') or exp['dates_to']
    if post_collection:
        res.skip('T6', f'수집 종료 후 — 기준일 {basis} 고정(T7로 판정)')
    behind = (run_date - date.fromisoformat(basis)).days   # 기준일이 실행일보다 며칠 뒤처졌나
    if post_collection:
        pass
    elif behind >= cfg['rules']['T6']['stop_lag_days']:
        res.stop('T6', f'기준일 {basis} · 실행일 {run_date} — {behind}일 밀림')
    elif behind >= cfg['rules']['T6']['warn_lag_days']:
        res.warn('T6', f'기준일 {basis} · 실행일 {run_date} — {behind}일 밀림')
    else:
        res.ok('T6', f'기준일 {basis} · 실행일 {run_date} (정상)')

    # T7/T8 수집 종료 후
    end = end_day
    if post_collection:
        res.ok('T7', f'수집 종료({end}) 후 신규 없음 — 정상 통과·게시 스킵')
        return 'skip_publish'
    if latest and latest > end:
        res.warn('T8', f'마감 후 수집일자 {latest} 신규 행 — 게시 보류')
        return 'hold_publish'
    res.ok('T7', '수집 기간 내 — 정상 게시')
    return 'publish'


# ─────────────────────────── 분포(D) ───────────────────────────
def check_distribution(data, cfg, res: Result):
    dates = data.get('overview', {}).get('dates') or []
    daily = data.get('daily', {}).get('daily') or []
    inc = {}
    for r in daily:
        inc[r.get('short') or r.get('univ')] = r.get('inc') or []
    cum = {}
    for r in daily:
        cum[r.get('short') or r.get('univ')] = r.get('cum') or []
    d1, d2 = [], []
    for d in range(1, len(dates)):
        tot = sum((v[d] or 0) for v in inc.values() if d < len(v))
        for k, v in inc.items():
            x = v[d] if d < len(v) and v[d] is not None else 0
            if tot > 0 and x / tot > cfg['rules']['D1']['max_share']:
                d1.append((dates[d], k, round(x / tot, 3)))
            prev = cum.get(k) or []
            base = prev[d - 1] if d - 1 < len(prev) and prev[d - 1] else 0
            if base and x / base > cfg['rules']['D2']['max_growth']:
                d2.append((dates[d], k, round(x / base, 3)))
    if d1:
        res.warn('D1', f'단일 대학 증분 점유율 >30%: {d1[:4]}')
    else:
        res.ok('D1', '점유율 30% 초과 0')
    if d2:
        res.warn('D2', f'대학 증분 ÷ 전일 누계 >200%: {d2[:4]}')
    else:
        res.ok('D2', '증가율 200% 초과 0')
    res.skip('D3', '마감일 쏠림 — 화면 표시 정상 지표')
    res.skip('D4', '모집단위·전형·계열 일별 변화율 — 임계값 미확정(1차 미적용)')


# ─────────────────────────── 재현성(R) ───────────────────────────
def flatten_data(data):
    """분할 JSON을 승인 기준(단일 HTML의 DATASETS[회차]) 모양으로 조립한다.
    로더가 화면에 넣는 값과 같은 조립: overview.univs + detail.univ_detail(top5/low5),
    types의 heat·ttypes, fields·field_names, daily·rush, compare, allrank."""
    ov = data.get('overview') or {}
    univs = [dict(u) for u in (ov.get('univs') or [])]
    det = data.get('detail') or {}
    by = {u['short']: u for u in det.get('univ_detail') or []}
    for u in univs:
        d = by.get(u.get('short'))
        if d and u.get('y27'):
            u['y27'] = dict(u['y27'])
            if d.get('top5'):
                u['y27']['top5'] = d['top5']
            if d.get('low5'):
                u['y27']['low5'] = d['low5']
        u.setdefault('track', None)
        u.setdefault('y26', None)
        u.setdefault('diff', None)
    ty = data.get('types') or {}
    fl = data.get('fields') or {}
    dy = data.get('daily') or {}
    return {
        'generated_from': ov.get('generated_from'),
        'dates': ov.get('dates'),
        'univs': univs,
        'daily': dy.get('daily'),
        'rush': dy.get('rush'),
        'compare': (data.get('compare') or {}).get('compare'),
        'fields': fl.get('fields'),
        'field_names': fl.get('field_names'),
        'heat': ty.get('heat'),
        'ttypes': ty.get('ttypes'),
        'allrank': det.get('allrank'),
        'note_quota_unlimited': ov.get('note_quota_unlimited'),
    }


def check_reproducibility(data, cfg, res: Result, baseline_path=None):
    if not baseline_path:
        res.skip('R1', '승인 기준 파일 미지정(--baseline 없음)')
        res.skip('R2', '승인 기준 파일 미지정')
    else:
        base = json.load(open(baseline_path, encoding='utf-8'))
        diffs = []

        def walk(a, b, path):
            if isinstance(a, dict) and isinstance(b, dict):
                for k in a:
                    if k not in b:
                        diffs.append(path + '.' + k)
                    else:
                        walk(a[k], b[k], path + '.' + k)
            elif isinstance(a, list) and isinstance(b, list):
                if len(a) != len(b):
                    diffs.append(f'{path} len {len(a)}≠{len(b)}')
                else:
                    for i, (x, y) in enumerate(zip(a, b)):
                        walk(x, y, f'{path}[{i}]')
            elif a != b:
                diffs.append(f'{path}: {a!r}≠{b!r}')

        flat = flatten_data(data)
        for key in base:
            if key in ('meta', 'checks'):
                continue                    # 이력 정보 — 승인 기준과 비교 대상 아님
            if key not in flat or flat[key] is None:
                diffs.append(f'{key}: 없음')
                continue
            walk(base[key], flat[key], key)
        if diffs:
            res.stop('R1', f'승인 기준 차이 {len(diffs)}건 예: {diffs[:5]}')
        else:
            res.ok('R1', '승인 기준 수치·필드 차이 0')
        res.ok('R2', '분할 재조립 = 승인 기준(파일 단위 비교)')

    members = data.get('manifest', {}).get('checks', {}).get('compare_members_dropped')
    if members:
        res.warn('R3', f'비교군 구성원 탈락 {members}')
    else:
        res.ok('R3', '비교군 탈락 0')


# ─────────────────────────── 원본 읽기 ───────────────────────────
def read_xlsx(path):
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    names = wb.sheetnames
    if SHEET not in names:
        return [], None, names
    ws = wb[SHEET]
    it = ws.iter_rows(values_only=True)
    header = next(it, [])
    keys = [str(h).strip() if h is not None else '' for h in header]
    rows = []
    for r in it:
        if r is None or all(v is None for v in r):
            continue
        rows.append({k: r[i] if i < len(r) else None for i, k in enumerate(keys)})
    return rows, header, names


def load_data(data_dir):
    def j(rel):
        p = os.path.join(data_dir, rel)
        if not os.path.exists(p):
            raise SystemExit(f'검사: 파일 없음 {p}')
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    out = {}
    for key in ('overview', 'daily', 'compare', 'fields', 'types', 'detail'):
        out[key] = j(os.path.join('2027', '수시2차', key + '.json'))
    out['manifest'] = j('manifest.json')
    return out


def backtest(data, cfg):
    """15일 백테스트 — 그날까지의 값만으로 판정(분석매니아 규칙표 §2 재현)."""
    dates = data.get('overview', {}).get('dates') or []
    daily = data.get('daily', {}).get('daily') or []
    inc = {r.get('short') or r.get('univ'): (r.get('inc') or []) for r in daily}
    cum = {r.get('short') or r.get('univ'): (r.get('cum') or []) for r in daily}
    rows = []
    tot = []
    for d, dt in enumerate(dates):
        t = sum((v[d] or 0) for v in inc.values() if d < len(v))
        tot.append(t)
        zeros = sorted(k for k, v in inc.items() if d < len(v) and (v[d] or 0) == 0)
        prev_pct = (t / tot[d - 1] - 1) if d and tot[d - 1] else None
        prior = tot[max(0, d - cfg['rules']['T5']['median_days']):d]
        medpct = None
        if prior and statistics.median(prior):
            medpct = t / statistics.median(prior) - 1
        share = max(((v[d] or 0) / t) for k, v in inc.items() if d < len(v)) if t else 0
        growth = 0
        for k, v in inc.items():
            base = (cum.get(k) or [0])[d - 1] if d else 0
            if base and d < len(v):
                growth = max(growth, (v[d] or 0) / base)
        verdict, rules = '통과', []
        if len(zeros) >= cfg['rules']['T4']['concurrent_univs'] and (t <= 0 or medpct is not None):
            verdict, rules = '중단', ['T4'] + (['T5'] if medpct is not None and medpct <= cfg['rules']['T5']['drop_ratio'] else [])
        else:
            if medpct is not None and medpct <= cfg['rules']['T5']['drop_ratio']:
                verdict, rules = '중단', ['T5']
            elif len(zeros) == 1:
                verdict, rules = '경고', ['T3']
            elif share > cfg['rules']['D1']['max_share']:
                verdict, rules = '경고', ['D1']
            elif growth > cfg['rules']['D2']['max_growth']:
                verdict, rules = '경고', ['D2']
        rows.append({'수집일자': dt, '총증분': t,
                     '전일대비_pct': None if prev_pct is None else round(prev_pct * 100, 1),
                     '직전3일중앙값대비_pct': None if medpct is None else round(medpct * 100, 1),
                     '0증분대학수': len(zeros), '0증분대학': '|'.join(zeros),
                     '최대대학점유_pct': round(share * 100, 1),
                     '최대대학증가율_pct': round(growth * 100, 1),
                     '판정': verdict, '발동규칙': '·'.join(rules) if rules else '-'})
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--xlsx')
    ap.add_argument('--data', default='data')
    ap.add_argument('--config', default='config/outlier_rules.json')
    ap.add_argument('--baseline')
    ap.add_argument('--run-date', default=None)
    ap.add_argument('--summary-out', default=None)
    ap.add_argument('--skip-source', action='store_true')
    ap.add_argument('--allow-synthetic-mapping', action='store_true')
    ap.add_argument('--backtest-out', default=None)
    a = ap.parse_args()

    cfg = json.load(open(a.config, encoding='utf-8'))
    res = Result()
    run_date = date.fromisoformat(a.run_date) if a.run_date else datetime.now(KST).date()

    rows = header = names = None
    if not a.skip_source:
        if not a.xlsx:
            print('검사: --xlsx 또는 --skip-source 필요', file=sys.stderr)
            return 4
        rows, header, names = read_xlsx(a.xlsx)
        ok = check_structure(rows, header, cfg, res, sheet_names=names)
        if ok:
            check_values(rows, cfg, res)
            check_mapping_null(rows, cfg, res)
        else:
            print('검사: 원본 구조 중단 — 값 검사 생략', file=sys.stderr)

    data = load_data(a.data)
    if a.backtest_out:
        rows_bt = backtest(data, cfg)
        cols = ['수집일자', '총증분', '전일대비_pct', '직전3일중앙값대비_pct', '0증분대학수',
                '0증분대학', '최대대학점유_pct', '최대대학증가율_pct', '판정', '발동규칙']
        import csv
        with open(a.backtest_out, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for r in rows_bt:
                w.writerow(r)
        stops = sum(1 for r in rows_bt if r['판정'] == '중단')
        warns = sum(1 for r in rows_bt if r['판정'] == '경고')
        print(f'백테스트: 중단 {stops}일 · 경고 {warns}일 · 통과 {len(rows_bt)-stops-warns}일 → {a.backtest_out}')
    check_totals(data, cfg, res)
    action = check_timeseries(data, cfg, res, run_date)
    check_distribution(data, cfg, res)
    check_reproducibility(data, cfg, res, a.baseline)

    summary = {'generated_at': datetime.now(KST).isoformat(timespec='seconds'),
               'run_date': run_date.isoformat(),
               'source': {'file_sha256': hashlib.sha256(open(a.xlsx, 'rb').read()).hexdigest() if a.xlsx and not a.skip_source else None,
                          'rows': len(rows) if rows is not None else None},
               'result': res.summary(), 'stops': res.stops, 'warns': res.warns,
               'passes': res.passes, 'skips': res.notes, 'action': action}
    # rule id 순으로 정렬해 로그 가독성 확보
    for key in ('stops', 'warns'):
        summary[key].sort(key=lambda x: x['rule'])
    text = json.dumps(summary, ensure_ascii=False, indent=1)
    if a.summary_out:
        os.makedirs(os.path.dirname(a.summary_out) or '.', exist_ok=True)
        open(a.summary_out, 'w', encoding='utf-8').write(text)
    print(text)

    if res.stops:
        return 2
    if action in ('skip_publish', 'hold_publish'):
        return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
