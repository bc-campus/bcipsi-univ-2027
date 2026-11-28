#!/usr/bin/env python3
"""ZIP 기본 경로(vendor/) 점검 — 검수 1회차 지적 2번.

자동 갱신이 기본값만으로 돌 수 있는지 확인한다.
  · vendor/convert.py 가 있고, 매핑 supplements 6종과 수시1차 스냅샷을 읽을 수 있다
  · publish.py 의 기본 --convert 경로가 vendor/convert.py 와 일치한다
  · 워크플로가 그 기본값을 쓰는지(별도 --convert 인자 없이) 확인한다
"""
import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'vendor'))

def test_vendor_files_exist():
    for rel in ['vendor/convert.py', 'vendor/supplements/univ_catalog.json',
                'vendor/supplements/field_catalog.json', 'vendor/supplements/field_map.json',
                'vendor/supplements/compare_membership.json',
                'vendor/supplements/admission_type_class.json',
                'vendor/supplements/type_canon.json',
                'vendor/supplements/수시1차_snapshot.json']:
        assert (ROOT / rel).exists(), rel


def test_convert_imports_and_loads_supplements():
    import convert
    sup = convert.load_supplements(ROOT / 'vendor' / 'supplements')
    assert set(sup['sup']) == set(convert.SUPPLEMENT_IDS)
    snap = json.loads((ROOT / 'vendor/supplements/수시1차_snapshot.json').read_text(encoding='utf-8'))
    assert snap, '수시1차 스냅샷 비어 있음'


def test_publish_default_convert_path():
    src = (ROOT / 'scripts/publish.py').read_text(encoding='utf-8')
    assert "default='vendor/convert.py'" in src
    assert (ROOT / 'vendor/convert.py').exists()


def test_workflow_uses_default_path():
    yml = (ROOT / '.github/workflows/daily-update.yml').read_text(encoding='utf-8')
    assert 'scripts/publish.py' in yml
    assert '--convert' not in yml, '워크플로가 기본 경로를 쓰지 않고 --convert 로 우회'


if __name__ == '__main__':
    bad = 0
    fns = [(n, f) for n, f in sorted(globals().items()) if n.startswith('test_') and callable(f)]
    for n, f in fns:
        try:
            f(); print('PASS', n)
        except AssertionError as e:
            bad += 1; print('FAIL', n, ':', e)
        except Exception as e:
            bad += 1; print('ERROR', n, ':', type(e).__name__, e)
    print(f'\n{len(fns)-bad}/{len(fns)} 통과')
    sys.exit(1 if bad else 0)
