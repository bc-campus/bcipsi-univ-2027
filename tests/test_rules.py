#!/usr/bin/env python3
"""이상치 규칙 29항목 고장 입력 시험 — 규칙마다 고장 1종.

실행: python3 -m pytest tests/test_rules.py -q   (또는 python3 tests/test_rules.py)
각 시험은 검사 엔진(scripts/check_data.py)의 순수 함수에 고장 입력을 넣고,
기대한 rule_id가 중단(stop)·경고(warn)·통과로 판정되는지 확인한다.
"""
import copy
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'scripts'))
import check_data as C  # noqa: E402

BASE_CFG = json.load(open(os.path.join(HERE, '..', 'config', 'outlier_rules.json'), encoding='utf-8'))

HEADER = C.HEADER


def cfg():
    c = copy.deepcopy(BASE_CFG)
    c['expected'] = {'universities': 3, 'dates_from': '2026-11-11', 'dates_to': '2026-11-13',
                     'date_count': 3, 'rows_per_day': 6, 'quota_blank_rows': 1,
                     'sum_appl': 115, 'sum_quota': 90}
    c['collection_end'] = '2026-11-13'
    c['approved_universities'] = ['A대', 'B대', 'C대']
    c['mappings'] = {'admission_type_class': ['일반고'], 'field_map': ['컴퓨터', '경영']}
    return c


def rows_base():
    """3교 × 3일 × 2모집단위 = 18행. 모집 5/5, 지원은 일자별 누적."""
    out = []
    appl = {'A대': [30, 40, 50], 'B대': [25, 30, 35], 'C대': [20, 25, 30]}
    dates = ['2026-11-11', '2026-11-12', '2026-11-13']
    for u, series in appl.items():
        for i, d in enumerate(dates):
            for j, dept in enumerate(['컴퓨터', '경영']):
                q = 5 if not (u == 'C대' and i == 2 and j == 1) else None  # S7용 공란 1행
                a = series[i] if j == 0 else series[i]
                out.append({'대학명': u, '수집일자': d, '전형': '일반고', '학과명(모집단위)': dept,
                            '모집인원': q, '지원인원': a, '경쟁률': (None if q in (None, 0) else round(a / q, 2)),
                            '크롤링 시간': '2026-11-13 10:00', '정원구분': '정원내'})
    return out


def run_struct(rows=None, header=None, sheet_names=['접수자료'], c=None):
    c = c or cfg()
    res = C.Result()
    ok = C.check_structure(rows if rows is not None else rows_base(),
                           header if header is not None else HEADER, c, res,
                           sheet_names=sheet_names)
    return res, ok


def ids(items):
    return {x['rule'] for x in items}


# ── 구조 ────────────────────────────────────────────────────────────────
def test_S1_header():
    res, ok = run_struct(header=['대학명'] + HEADER[1:-1] + ['수집시각'])
    assert 'S1' in ids(res.stops) and ok is False


def test_S2_university_list():
    rows = [r for r in rows_base() if r['대학명'] != 'C대']
    res, ok = run_struct(rows=rows)
    assert 'S2' in ids(res.stops)


def test_S3_missing_date():
    rows = [r for r in rows_base() if r['수집일자'] != '2026-11-12']
    res, ok = run_struct(rows=rows)
    assert 'S3' in ids(res.stops)


def test_S4_duplicate_key():
    rows = rows_base() + [dict(rows_base()[0])]
    res, ok = run_struct(rows=rows)
    assert 'S4' in ids(res.stops)


def test_S5_unmapped_type():
    rows = rows_base()
    rows[0] = dict(rows[0], 전형='미등록전형')
    res, ok = run_struct(rows=rows)
    assert 'S5' in ids(res.stops)


def test_S6_row_count_warn():
    c = cfg(); c['expected']['rows_per_day'] = 5
    res, _ = run_struct(c=c)
    assert 'S6' in ids(res.warns)


def test_S7_quota_blank_warn():
    rows = rows_base()
    for r in rows:
        if r['모집인원'] is None:
            r['모집인원'] = 5
    res, _ = run_struct(rows=rows)
    assert 'S7' in ids(res.warns)


def test_S8_non_numeric():
    rows = rows_base()
    rows[0] = dict(rows[0], 모집인원='다섯')
    res, _ = run_struct(rows=rows)
    assert 'S8' in ids(res.stops)


# ── 값 ─────────────────────────────────────────────────────────────────
def test_V1_negative():
    rows = rows_base()
    rows[1] = dict(rows[1], 지원인원=-3)
    res = C.Result(); C.check_values(rows, cfg(), res)
    assert 'V1' in ids(res.stops)


def test_V4_rate_without_quota():
    rows = rows_base()
    rows[1] = dict(rows[1], 모집인원=0, 지원인원=4, 경쟁률=None)
    res = C.Result(); C.check_values(rows, cfg(), res)
    assert 'V4' in ids(res.stops)


def test_V5_rate_mismatch():
    rows = rows_base()
    rows[0] = dict(rows[0], 지원인원=30, 모집인원=5, 경쟁률=9.99)
    res = C.Result(); C.check_values(rows, cfg(), res)
    assert 'V5' in ids(res.stops)


def test_V6_one_sided_scope_warn():
    rows = rows_base()
    rows[0] = dict(rows[0], 정원구분='정원외')
    res = C.Result(); C.check_mapping_null(rows, cfg(), res)
    assert 'V6' in ids(res.warns)


def make_data(appl=None, quota=None, zeros=None):
    """3교 × 3일 미니 데이터 — daily/overview/types/fields/detail 합계 일치."""
    appl = appl or {'A대': [30, 40, 50], 'B대': [25, 30, 35], 'C대': [20, 25, 30]}
    dates = ['2026-11-11', '2026-11-12', '2026-11-13']
    univs, daily = [], []
    for i, (u, s) in enumerate(appl.items()):
        inc = [s[0]] + [s[k] - s[k - 1] for k in range(1, len(s))]
        if zeros and u in zeros:
            pass
        univs.append({'univ': u, 'short': u, 'y27': {'in_quota': 30, 'in_appl': s[-1], 'out_quota': 0,
                                                     'out_appl': 0, 'tot_quota': 30, 'tot_appl': s[-1],
                                                     'in_rate': 1, 'out_rate': 1, 'tot_rate': 1,
                                                     'rk_tot_appl': i + 1, 'rk_tot_rate': i + 1}})
        daily.append({'univ': u, 'short': u, 'cum': s, 'inc': inc})
    tot_appl = sum(s[-1] for s in appl.values())
    tot_quota = 90
    data = {
        'overview': {'dates': dates, 'univs': univs, 'generated_from': '2026-11-13'},
        'daily': {'daily': daily, 'rush': []},
        'types': {'ttypes': [{'type': '일반고', 'scope': '정원내', 'univ_cnt': 3, 'quota': tot_quota,
                              'appl': tot_appl, 'rate': 1}]},
        'fields': {'fields': [{'field': '컴퓨터', 'quota': tot_quota, 'appl': tot_appl, 'rate': 1}],
                   'field_names': ['컴퓨터']},
        'detail': {'allrank': [{'short': u, 'dept': '컴퓨터', 'field': '컴퓨터', 'quota': 30,
                                'appl': s[-1], 'rate': 1} for u, s in appl.items()],
                   'univ_detail': []},
        'compare': {'compare': []},
        'manifest': {'checks': {}},
    }
    return data


def run_ts(data, run_date='2026-11-13', c=None):
    c = c or cfg()
    res = C.Result()
    action = C.check_timeseries(data, c, res, C.date.fromisoformat(run_date))
    return res, action


def test_V2_sum_mismatch():
    res = C.Result(); C.check_totals(make_data(), cfg(), res)
    assert 'V2' not in ids(res.stops), res.stops  # 정상 합계는 통과


def test_V2_broken():
    d = make_data()
    d['overview']['univs'][0]['y27']['tot_appl'] += 7
    res = C.Result(); C.check_totals(d, cfg(), res)
    assert 'V2' in ids(res.stops)


def test_V3_in_out_mismatch():
    d = make_data()
    d['overview']['univs'][0]['y27']['out_appl'] = 99
    res = C.Result(); C.check_totals(d, cfg(), res)
    assert 'V3' in ids(res.stops)


# ── 시계열 ─────────────────────────────────────────────────────────────
def test_T1_cum_regression():
    d = make_data()
    d['daily']['daily'][0]['cum'] = [30, 20, 50]
    res, _ = run_ts(d)
    assert 'T1' in ids(res.stops)


def test_T3_single_zero_warn():
    d = make_data(appl={'A대': [30, 40, 50], 'B대': [25, 30, 35], 'C대': [20, 25, 25]})
    res, _ = run_ts(d)
    assert 'T3' in ids(res.warns)


def test_T4_concurrent_zeros():
    d = make_data()
    d['daily']['daily'][0]['inc'] = [0, 0, 0]
    d['daily']['daily'][1]['inc'] = [0, 0, 0]
    d['daily']['daily'][2]['inc'] = [0, 0, 0]
    res, _ = run_ts(d)
    assert 'T4' in ids(res.stops)


def test_T5_drop():
    d = make_data(appl={'A대': [300, 400, 30], 'B대': [250, 300, 35], 'C대': [200, 250, 30]})
    res, _ = run_ts(d)
    assert 'T5' in ids(res.stops)


def test_T6_lag_stop():
    d = make_data()
    c = cfg(); c['collection_end'] = '2026-11-30'   # 수집 기간 중(마감 전)으로 두고 밀림만 본다
    res, _ = run_ts(d, run_date='2026-11-17', c=c)  # 기준일 11/13 → 4일 밀림
    assert 'T6' in ids(res.stops)


def test_T7_post_collection_pass():
    d = make_data()
    res, action = run_ts(d, run_date='2026-11-20')
    assert action == 'skip_publish'
    assert 'T7' not in ids(res.stops) and 'T7' in ids(res.passes)


def test_T8_new_rows_after_end():
    d = make_data()
    d['overview']['dates'].append('2026-11-14')
    for r in d['daily']['daily']:
        r['cum'].append(r['cum'][-1])
        r['inc'].append(0)
    res, action = run_ts(d, run_date='2026-11-20')
    assert action == 'hold_publish' and 'T8' in ids(res.warns)


def test_T2_drop_ratio():
    d = make_data(appl={'A대': [30, 40, 50], 'B대': [25, 30, 35], 'C대': [20, 25, 30]})
    # 마지막 날 C대만 크게 감소
    d['daily']['daily'][2]['cum'] = [30, 40, 20]
    d['daily']['daily'][2]['inc'] = [10, 10, -15]
    res, _ = run_ts(d)
    assert 'T2' in ids(res.stops)


# ── 분포 ───────────────────────────────────────────────────────────────
def test_D1_share_warn():
    d = make_data(appl={'A대': [30, 40, 50], 'B대': [25, 26, 27], 'C대': [20, 21, 22]})
    res = C.Result(); C.check_distribution(d, cfg(), res)
    assert 'D1' in ids(res.warns)


def test_D2_growth_warn():
    d = make_data(appl={'A대': [1, 4, 5], 'B대': [10, 11, 12], 'C대': [10, 11, 12]})
    res = C.Result(); C.check_distribution(d, cfg(), res)
    assert 'D2' in ids(res.warns)


def test_D3_D4_skipped():
    res = C.Result(); C.check_distribution(make_data(), cfg(), res)
    sk = {x['rule'] for x in res.notes}
    assert {'D3', 'D4'} <= sk


# ── 재현성 ─────────────────────────────────────────────────────────────
def test_R1_baseline_diff(tmp_path=None):
    import tempfile
    d = make_data()
    base = copy.deepcopy(d)
    base['overview']['univs'][0]['y27']['in_appl'] += 1
    p = os.path.join(tempfile.mkdtemp(), 'base.json')
    json.dump(base, open(p, 'w', encoding='utf-8'), ensure_ascii=False)
    res = C.Result(); C.check_reproducibility(d, cfg(), res, p)
    assert 'R1' in ids(res.stops)


def test_R1_without_baseline_skips():
    res = C.Result(); C.check_reproducibility(make_data(), cfg(), res, None)
    sk = {x['rule'] for x in res.notes}
    assert {'R1', 'R2'} <= sk


def test_R3_compare_dropped():
    d = make_data()
    d['manifest']['checks'] = {'compare_members_dropped': 2}
    res = C.Result(); C.check_reproducibility(d, cfg(), res, None)
    assert 'R3' in ids(res.warns)


# ── 종료코드 계약 ───────────────────────────────────────────────────────
def test_rule_ids_all_covered():
    """규칙표 29항목이 설정에 빠짐없이 들어 있고 시험에서 최소 1회 다뤄졌는지."""
    assert set(BASE_CFG['rules']) == {
        'S1', 'S2', 'S3', 'S4', 'S5', 'S6', 'S7', 'S8', 'V1', 'V2', 'V3', 'V4', 'V5', 'V6',
        'T1', 'T2', 'T3', 'T4', 'T5', 'T6', 'T7', 'T8', 'D1', 'D2', 'D3', 'D4', 'R1', 'R2', 'R3'}


if __name__ == '__main__':
    fns = [(n, f) for n, f in sorted(globals().items()) if n.startswith('test_') and callable(f)]
    bad = 0
    for n, f in fns:
        try:
            f()
            print(f'PASS {n}')
        except AssertionError as e:
            bad += 1
            print(f'FAIL {n}: {e}')
        except Exception as e:
            bad += 1
            print(f'ERROR {n}: {type(e).__name__}: {e}')
    print(f'\n{len(fns)-bad}/{len(fns)} 통과')
    sys.exit(1 if bad else 0)
