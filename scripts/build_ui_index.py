#!/usr/bin/env python3
"""게시 단계 산출물 — data/ui-index.json

첫 화면이 탭 배지 숫자(계열 수·비교 학과 수·전형 유형 수·모집단위 수)를
데이터 파일을 받기 전에 표시할 수 있도록 개수만 미리 뽑아 둔다.
표시 숫자를 새로 만들지 않는다 — data/ 파일에서 센 값만 기록한다.

사용: python3 scripts/build_ui_index.py --data dist/data
"""
import argparse, json, os, sys

def jload(p):
    with open(p, encoding='utf-8') as f:
        return json.load(f)

def cnt(lst):
    return len(lst) if isinstance(lst, list) else 0

def build(data_dir):
    mf = jload(os.path.join(data_dir, 'manifest.json'))
    out = {'schema_version': '1.0', 'generation_id': mf.get('generation_id'),
           'generated_from_manifest': True, 'counts': {}, 'periods': {}}
    counts = {'compare': 0, 'ttypes': 0, 'allrank': 0, 'field_names': 0, 'univs': 0}
    for period, meta in (mf.get('periods') or {}).items():
        if meta.get('available') is False:
            out['periods'][period] = {'available': False}
            continue
        files = meta.get('files') or {}
        got = {}
        sums = {}
        for group in ('overview', 'compare', 'types', 'fields', 'detail'):
            f = files.get(group)
            if not f:
                continue
            p = os.path.join(data_dir, f['path'])
            if not os.path.exists(p):
                raise SystemExit('ui-index: 파일 없음 %s' % p)
            d = jload(p)
            if group == 'overview':
                got['univs'] = cnt(d.get('univs'))
            elif group == 'compare':
                got['compare'] = cnt(d.get('compare'))
            elif group == 'types':
                got['ttypes'] = cnt(d.get('ttypes'))
            elif group == 'fields':
                got['field_names'] = cnt(d.get('field_names'))
            elif group == 'detail':
                got['allrank'] = cnt(d.get('allrank'))
            # 첫 화면 '정합성 검사'가 쓰는 합계 — 파일에서 센 값만 기록한다(새 숫자 없음)
            if group == 'fields':
                sums['fields_appl'] = sum(int(f.get('appl') or 0) for f in d.get('fields') or [])
            elif group == 'types':
                sums['ttypes_appl'] = sum(int(t.get('appl') or 0) for t in d.get('ttypes') or [])
            elif group == 'detail':
                sums['allrank_appl'] = sum(int(x.get('appl') or 0) for x in d.get('allrank') or [])
            elif group == 'overview':
                sums['univs_appl'] = sum(int((u.get('y27') or {}).get('tot_appl') or 0) for u in d.get('univs') or [])
        got['sums'] = sums
        out['periods'][period] = dict(got, available=True)
        for k, v in got.items():
            if k == 'sums':
                continue
            counts[k] = max(counts[k], v)
    out['counts'] = counts
    p = os.path.join(data_dir, 'ui-index.json')
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, separators=(',', ':'))
    return p, counts

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default='data')
    a = ap.parse_args()
    p, c = build(a.data)
    print('wrote', p, os.path.getsize(p), 'bytes', json.dumps(c, ensure_ascii=False))
