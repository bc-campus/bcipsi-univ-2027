#!/usr/bin/env python3
"""
[주요대학 접수 대시보드] 원천 크롤링 엑셀 → data/ JSON 변환기

담당: 데이터맨 / 지시: 총괄팀장(cc) #msg:12873071 (2단계), 원본 정정: 매니저 #msg:12874493
        「2027학년도 대학별 접수 자료.xlsx」가 크롤러가 저장하는 원본 (설계서·지시문의 '일일 접수 자료' 표기는 이 파일로 정정)

원칙
  · AI 호출 없음. 규칙·매핑은 supplements/ 의 버전관리된 파일로만 주입한다.
  · 화면·숫자 변경 금지: 승인 기준(index.html 3965a61d)과 수치 전수 대조가 0건일 때만 통과.
  · NULL 은 0 이 아니다. 모집인원 공란은 공란으로 남기고, 경쟁률은 계산하지 않는다.
  · 정원내/정원외·계열·비교군 배정은 원천 열에서 추론하지 않는다(추론 금지). 매핑에 없으면 FAIL.
  · 같은 입력 → 같은 출력(멱등). 파일은 정렬된 순서로만 만든다.

사용
  python3 convert.py --xlsx <원본.xlsx> --out data/
  python3 convert.py --xlsx <원본.xlsx> --out data/ --check tests/baseline_수시2차.json
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

KST = timezone(timedelta(hours=9))
SCHEMA_VERSION = "1.0"
SUPPLEMENT_IDS = (
    "univ_catalog",
    "field_catalog",
    "field_map",
    "compare_membership",
    "admission_type_class",
    "type_canon",
)


class CheckError(Exception):
    """치명 조건 — 비정상 산출물을 만들지 않고 중단한다."""


# ── 값 변환 ────────────────────────────────────────────────────────────────
def to_int(v):
    """엑셀 셀 → 정수. 공란/문자 공란은 None(0 아님)."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).replace(",", "").strip()
    if s == "":
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def div(a, q):
    """경쟁률 = 지원 ÷ 모집. 모집이 없거나 공란이면 None."""
    if a is None or q in (None, 0):
        return None
    return a / q


def nz(v):
    """JS 숫자 표기와 맞춘다: 정수값 실수는 정수로(193.0 → 193)."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def r2(v):
    """화면과 같은 2자리 반올림(파이썬 round, 승인 기준 산출과 동일)."""
    return None if v is None else nz(round(v, 2))


def r4(v):
    return None if v is None else nz(float(Decimal(str(v)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)))


def r6(v):
    return None if v is None else nz(float(Decimal(str(v)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)))


DEDUPE_RANK = {"same": 1, "near": 0}


def dedupe_members(key):
    """같은 본교학과 안의 같은 대학·학과는 1회만 — 우선순위 same > near.

    returns (members, collapsed). collapsed 는 접힌 중복 행(감사 기록):
    입력 순서를 유지하고, 남는 쪽 kind 는 우선순위가 높은 값(same > near).
    """
    kept, index, collapsed = [], {}, []
    for m in key["members"]:
        sig = (m["short"], m["dept"])
        if sig not in index:
            index[sig] = len(kept)
            kept.append({"short": m["short"], "dept": m["dept"], "kind": m["kind"]})
            continue
        i = index[sig]
        prev = kept[i]
        if DEDUPE_RANK.get(m["kind"], 0) > DEDUPE_RANK.get(prev["kind"], 0):
            win, lose = m["kind"], prev["kind"]
            kept[i]["kind"] = m["kind"]
        else:
            win, lose = prev["kind"], m["kind"]
        collapsed.append({"key": key["key"], "short": sig[0], "dept": sig[1],
                          "dropped_kind": lose, "kept_kind": win})
    return kept, collapsed


def assert_no_duplicate_members(compare, label):
    """산출 compare 안에 같은 대학·학과가 두 번 들어가면 FAIL — 화면에 2번 표시되는 결함."""
    bad = []
    for c in compare:
        seen = set()
        for i in c["items"]:
            sig = (i["short"], i["dept"])
            if sig in seen:
                bad.append(f"{c['dept']} · {sig[0]} {sig[1]}")
            seen.add(sig)
    if bad:
        raise CheckError(f"{label} 비교 항목 중복 {len(bad)}건: " + "; ".join(bad))


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ── 매핑 로드 ──────────────────────────────────────────────────────────────
def load_supplements(d: Path):
    sup = {sid: json.loads((d / f"{sid}.json").read_text(encoding="utf-8")) for sid in SUPPLEMENT_IDS}
    univ_order = [(u["univ"], u["short"]) for u in sup["univ_catalog"]["univs"]]
    short_of = {u: s for u, s in univ_order}
    full_of = {s: u for u, s in univ_order}
    field_order = [f["field"] for f in sup["field_catalog"]["fields"]]
    field_parent = {f["field"]: f["parent"] for f in sup["field_catalog"]["fields"]}
    field_map = {(r["short"], r["dept"]): r["field"] for r in sup["field_map"]["map"]}
    cls = {(r["univ"], r["type"]): (r["class"], r["basis"]) for r in sup["admission_type_class"]["pairs"]}
    canon = {r["type"]: r["canonical"] for r in sup["type_canon"]["map"]}
    type_order = [(r["type"], r["scope"]) for r in sup["type_canon"]["order"]]
    return dict(sup=sup, univ_order=univ_order, short_of=short_of, full_of=full_of,
                field_order=field_order, field_parent=field_parent, field_map=field_map,
                cls=cls, canon=canon, type_order=type_order)


# ── 원천 적재 ──────────────────────────────────────────────────────────────
def read_rows(xlsx: Path):
    import openpyxl

    wb = openpyxl.load_workbook(xlsx, read_only=True, data_only=True)
    if "접수자료" not in wb.sheetnames:
        raise CheckError(f"시트 '접수자료' 없음 — 실제 시트: {wb.sheetnames}")
    ws = wb["접수자료"]
    header = None
    rows = []
    for i, r in enumerate(ws.iter_rows(values_only=True)):
        if i == 0:
            header = tuple(str(c).strip() if c is not None else "" for c in r)
            continue
        if r[0] in (None, ""):
            continue
        d = r[1]
        day = d.strftime("%Y-%m-%d") if isinstance(d, datetime) else str(d)[:10]
        stamp = r[7]
        rows.append({
            "day": day,
            "univ": str(r[0]).strip(),
            "type": str(r[2]).strip(),
            "dept": str(r[3]).strip(),
            "quota": to_int(r[4]),
            "appl": to_int(r[5]),
            "rate_raw": r[6],
            "stamp": stamp.strftime("%Y-%m-%d %H:%M:%S") if isinstance(stamp, datetime) else (str(stamp) if stamp else None),
        })
    expect = ("대학명", "수집일자", "전형", "학과명(모집단위)", "모집인원", "지원인원", "경쟁률", "크롤링 시간")
    if header != expect:
        raise CheckError(f"원천 헤더 불일치 — 기대 {expect} / 실제 {header}")
    return rows


# ── 변환 ───────────────────────────────────────────────────────────────────
def build(rows, sup):
    univ_order = sup["univ_order"]
    short_of = sup["short_of"]
    cls = sup["cls"]
    canon = sup["canon"]
    field_order = sup["field_order"]
    field_parent = sup["field_parent"]
    field_map = sup["field_map"]

    days = sorted({r["day"] for r in rows})
    if not days:
        raise CheckError("원천 행 0 — 게시 중단")
    basis = days[-1]
    latest = [r for r in rows if r["day"] == basis]

    # 1) 분류 — 매핑에 없는 (대학, 전형) 조합은 임의 배정하지 않는다.
    unknown_cls = sorted({(r["univ"], r["type"]) for r in latest if (r["univ"], r["type"]) not in cls})
    if unknown_cls:
        raise CheckError("정원내외 매핑 없는 (대학,전형): " + "; ".join(f"{u}|{t}" for u, t in unknown_cls))
    unknown_type = sorted({r["type"] for r in latest if r["type"] not in canon})
    if unknown_type:
        raise CheckError("전형 정규화 매핑 없음: " + "; ".join(unknown_type))
    unknown_univ = sorted({r["univ"] for r in latest if r["univ"] not in short_of})
    if unknown_univ:
        raise CheckError("대학 카탈로그에 없는 대학: " + "; ".join(unknown_univ))

    for r in latest:
        r["scope"] = cls[(r["univ"], r["type"])][0]
        r["canon"] = canon[r["type"]]

    # 2) 모집단위(학과) 집계 — 모집인원 공란은 공란 유지
    deps = {}
    for r in latest:
        k = (r["short"] if False else short_of[r["univ"]], r["dept"])
        d = deps.setdefault(k, {"qi": 0, "ai": 0, "qo": 0, "ao": 0,
                                "q_null": True, "a_null": True,
                                "n_in": 0, "n_in_q": 0, "n_out": 0, "n_out_q": 0})
        if r["quota"] is not None:
            d["q_null"] = False
            if r["scope"] == "정원내":
                d["qi"] += r["quota"]
                d["n_in_q"] += 1
            else:
                d["qo"] += r["quota"]
                d["n_out_q"] += 1
        if r["scope"] == "정원내":
            d["n_in"] += 1
        else:
            d["n_out"] += 1
        if r["appl"] is not None:
            d["a_null"] = False
            if r["scope"] == "정원내":
                d["ai"] += r["appl"]
            else:
                d["ao"] += r["appl"]

    unmapped_field = sorted({f"{sh}|{dp}" for (sh, dp) in deps if (sh, dp) not in field_map})
    if unmapped_field:
        raise CheckError("계열 매핑 없는 모집단위: " + "; ".join(unmapped_field))

    dep_rows = []
    for (sh, dp), d in deps.items():
        q = None if d["q_null"] else d["qi"] + d["qo"]
        a = None if d["a_null"] else d["ai"] + d["ao"]
        dep_rows.append({
            "short": sh, "dept": dp, "field": field_map[(sh, dp)],
            "quota": q, "appl": a, "rate": nz(div(a, q)),
            # 정원내/외 값은 그 구분의 행이 없거나 모집인원이 전부 공란이면 null (0으로 채우지 않음)
            "quota_in": d["qi"] if d["n_in_q"] else None,
            "appl_in": d["ai"] if d["n_in"] else None,
            "quota_out": d["qo"] if d["n_out_q"] else None,
            "appl_out": d["ao"] if d["n_out"] else None,
        })
    by_univ = defaultdict(list)
    for d in dep_rows:
        by_univ[d["short"]].append(d)

    # 3) 대학 요약 + 순위
    univs = []
    for full, sh in univ_order:
        rs = by_univ.get(sh, [])
        qi = sum(x["quota_in"] or 0 for x in rs)
        ai = sum(x["appl_in"] or 0 for x in rs)
        qo = sum(x["quota_out"] or 0 for x in rs)
        ao = sum(x["appl_out"] or 0 for x in rs)
        rated = sorted([x for x in rs if x["rate"]], key=lambda x: -x["rate"])  # 지원율 0·null 제외(승인 기준)
        univs.append({
            "univ": full, "short": sh,
            "in_quota": qi, "in_appl": ai, "out_quota": qo, "out_appl": ao,
            "tot_quota": qi + qo, "tot_appl": ai + ao,
            "in_rate": nz(div(ai, qi)), "out_rate": nz(div(ao, qo)), "tot_rate": nz(div(ai + ao, qi + qo)),
            "top5": [{"dept": x["dept"], "quota": x["quota"], "appl": x["appl"], "rate": x["rate"]} for x in rated[:5]],
            "low5": [{"dept": x["dept"], "quota": x["quota"], "appl": x["appl"], "rate": x["rate"]} for x in sorted(rated[-5:], key=lambda x: x["rate"])],
        })

    def rank(key):
        order = sorted(univs, key=lambda u: -(u[key] if u[key] is not None else -1))
        pos, prev, same = {}, None, 0
        for i, u in enumerate(order, 1):
            pos[u["short"]] = i
        return pos

    for key, out in (("in_appl", "rk_in_appl"), ("tot_appl", "rk_tot_appl"),
                     ("in_rate", "rk_in_rate"), ("tot_rate", "rk_tot_rate")):
        p = rank(key)
        for u in univs:
            u[out] = p[u["short"]]

    # 4) 일자별 누계·증분 (전 대학 지원인원 합)
    cum = defaultdict(dict)
    for r in rows:
        cum[r["univ"]][r["day"]] = cum[r["univ"]].get(r["day"], 0) + (r["appl"] or 0)
    daily, rush = [], []
    for full, sh in univ_order:
        ser = [cum[full].get(d, 0) for d in days]
        inc = [ser[0]] + [ser[i] - ser[i - 1] for i in range(1, len(ser))]
        daily.append({"univ": full, "short": sh, "cum": ser, "inc": inc})
        total, last_day = ser[-1], ser[-1] - ser[-2] if len(ser) > 1 else ser[-1]
        rush.append({"univ": full, "short": sh, "total": total, "last_day": last_day,
                     "share": r4(last_day / total) if total else None})
    rush.sort(key=lambda x: -(x["share"] if x["share"] is not None else -1))

    # 5) 계열(46) 집계 — heat 셀은 대학×계열 지원율(2자리)
    fq = defaultdict(lambda: {"univs": set(), "dept_cnt": 0, "q": 0, "a": 0, "rates": []})
    for d in dep_rows:
        x = fq[d["field"]]
        x["univs"].add(d["short"])
        x["dept_cnt"] += 1
        x["q"] += d["quota"] or 0
        x["a"] += d["appl"] or 0
        if d["rate"] is not None:
            x["rates"].append(d["rate"])
    fields = []
    for f in field_order:
        x = fq.get(f)
        if not x:
            continue
        rs = sorted(x["rates"])
        fields.append({"field": f, "parent": field_parent[f], "univ_cnt": len(x["univs"]),
                       "dept_cnt": x["dept_cnt"], "quota": x["q"], "appl": x["a"],
                       "rate": nz(div(x["a"], x["q"])),
                       "med": nz(statistics.median(rs)) if rs else None,
                       "max": nz(max(rs)) if rs else None, "min": nz(min(rs)) if rs else None})
    fidx = {f: i for i, f in enumerate(field_order)}
    heat = []
    for full, sh in univ_order:
        cells = [None] * len(field_order)
        agg = defaultdict(lambda: [0, 0])
        for d in dep_rows:
            if d["short"] != sh:
                continue
            agg[d["field"]][0] += d["quota"] or 0
            agg[d["field"]][1] += d["appl"] or 0
        for f, (q, a) in agg.items():
            cells[fidx[f]] = r2(div(a, q))
        heat.append({"short": sh, "cells": cells})

    # 6) 전형 유형(19) — 표시 순서 고정, 새 조합은 FAIL
    tagg = defaultdict(lambda: {"univs": set(), "q": 0, "a": 0})
    for r in latest:
        x = tagg[(r["canon"], r["scope"])]
        x["univs"].add(r["univ"])
        x["q"] += r["quota"] or 0
        x["a"] += r["appl"] or 0
    extra = sorted(set(tagg) - set(sup["type_order"]))
    if extra:
        raise CheckError("표시 순서에 없는 전형 유형(새 유형 — 확인 필요): " + "; ".join(f"{t}|{s}" for t, s in extra))
    ttypes = [{"type": t, "scope": s, "univ_cnt": len(tagg[(t, s)]["univs"]),
               "quota": tagg[(t, s)]["q"], "appl": tagg[(t, s)]["a"],
               "rate": nz(div(tagg[(t, s)]["a"], tagg[(t, s)]["q"]))}
              for t, s in sup["type_order"] if (t, s) in tagg]

    # 7) 학과 랭킹(516) — 지원율 내림차순, null 뒤로
    # 승인 기준 순서 = 대학(약칭 오름차순) → 지원율 내림차순
    allrank = [{"short": d["short"], "dept": d["dept"], "field": d["field"],
                "quota": d["quota"], "appl": d["appl"], "rate": d["rate"]}
               for d in sorted(dep_rows, key=lambda d: (d["short"], -(d["rate"] or 0)))]

    # 8) 본교 기준 비교 — 비교군은 매핑(승계) 고정, 값만 원천에서 재계산
    dept_index = {(d["short"], d["dept"]): d for d in dep_rows}
    compare, dropped, deduped = [], [], []
    for key in sup["sup"]["compare_membership"]["keys"]:
        me = dept_index.get(("부천대", key["dept"]))
        if me is None:
            raise CheckError(f"본교 비교 기준 모집단위 없음: {key['dept']}")
        items = [{"short": "부천대", "dept": key["dept"],
                  "quota": me["quota"], "appl": me["appl"], "rate": me["rate"], "kind": "me",
                  "in_q": me["quota_in"], "in_a": me["appl_in"], "in_r": r6(div(me["appl_in"], me["quota_in"]))}]
        members, collapsed = dedupe_members(key)
        deduped += collapsed
        for m in members:
            d = dept_index.get((m["short"], m["dept"]))
            if d is None:
                dropped.append({"key": key["key"], "short": m["short"], "dept": m["dept"], "kind": m["kind"]})
                continue
            items.append({"short": m["short"], "dept": m["dept"],
                          "quota": d["quota"], "appl": d["appl"], "rate": d["rate"], "kind": m["kind"],
                          "in_q": d["quota_in"], "in_a": d["appl_in"], "in_r": r6(div(d["appl_in"], d["quota_in"]))})
        rated_items = [i for i in items if i["rate"] is not None]
        my = me["rate"]
        superiors = [i for i in items if i["kind"] != "me" and i["kind"] == "same"
                     and i["rate"] is not None and my is not None and i["rate"] > my]
        compare.append({
            "dept": key.get("label") or key["dept"], "key": key["key"],
            "me": {"quota": me["quota"], "appl": me["appl"], "rate": me["rate"],
                   "rank": 1 + len(superiors),
                   "of": 1 + sum(1 for i in items if i["kind"] == "same"),
                   "in_q": me["quota_in"], "in_a": me["appl_in"],
                   "in_r": r6(div(me["appl_in"], me["quota_in"]))},
            "same": sum(1 for i in items if i["kind"] == "same"),
            "near": sum(1 for i in items if i["kind"] == "near"),
            "univ_cnt": len({i["short"] for i in items}),
            "items": sorted(items, key=lambda i: -(i["rate"] if i["rate"] is not None else -1)),
        })
    assert_no_duplicate_members(compare, "본교 기준 비교")

    # 9) 정합성 검사
    tot = {
        "sum_univs_appl": sum(u["tot_appl"] for u in univs),
        "sum_allrank_appl": sum(r["appl"] or 0 for r in allrank),
        "sum_fields_appl": sum(f["appl"] for f in fields),
        "sum_ttypes_appl": sum(t["appl"] for t in ttypes),
        "sum_daily_final": sum(d["cum"][-1] for d in daily),
        "sum_univs_quota": sum(u["tot_quota"] for u in univs),
        "sum_allrank_quota": sum(r["quota"] or 0 for r in allrank),
        "sum_fields_quota": sum(f["quota"] for f in fields),
    }
    checks = {
        "rows": len(latest),
        "dates": len(days),
        "universities": len({r["univ"] for r in latest}),
        "dept_units": len(dep_rows),
        "quota_blank_rows": sum(1 for r in latest if r["quota"] is None),
        "appl_blank_rows": sum(1 for r in latest if r["appl"] is None),
        "unclassified_rows": 0,
        "compare_univ_daily_17": len({d["short"] for d in daily}) == len(univ_order),
        **tot,
    }
    checks["totals_agree"] = (len({v for k, v in tot.items() if k.endswith("appl")}) == 1
                              and len({v for k, v in tot.items() if k.endswith("quota")}) == 1)
    checks["compare_members_dropped"] = len(dropped)
    checks["compare_members_deduped"] = len(deduped)
    fails = [k for k in ("sum_univs_appl", "sum_allrank_appl", "sum_fields_appl",
                         "sum_ttypes_appl", "sum_daily_final") if tot[k] != tot["sum_univs_appl"]]
    if fails:
        raise CheckError("지원인원 합계 불일치: " + ", ".join(f"{k}={tot[k]}" for k in fails))
    qf = [k for k in ("sum_allrank_quota", "sum_fields_quota") if tot[k] != tot["sum_univs_quota"]]
    if qf:
        raise CheckError("모집인원 합계 불일치: " + ", ".join(f"{k}={tot[k]}" for k in qf))
    # 중복은 기준일뿐 아니라 전 기간에서 금지 — 과거 중복 1행이 일자 누계를 왜곡한다
    dup_all = len(rows) - len({(r["day"], r["univ"], r["type"], r["dept"]) for r in rows})
    dup_latest = checks["rows"] - len({(r["univ"], r["type"], r["dept"]) for r in latest})
    checks["duplicate_rows_all_days"] = dup_all
    checks["duplicate_rows_basis_day"] = dup_latest
    if dup_all or dup_latest:
        raise CheckError(f"복합키(수집일자·대학·전형·모집단위) 중복 {dup_all}행 / 기준일 {dup_latest}행")

    # 10) 승인 기준과 같은 키 모양으로 조립(정수·실수 타입 손실 없음)
    dataset = {
        "generated_from": basis,
        "dates": days,
        "univs": [{"univ": u["univ"], "short": u["short"],
                   "y27": {k: u[k] for k in ("in_quota", "in_appl", "out_quota", "out_appl", "top5", "low5",
                                             "tot_quota", "tot_appl", "in_rate", "out_rate", "tot_rate",
                                             "rk_in_appl", "rk_tot_appl", "rk_in_rate", "rk_tot_rate")},
                   "track": None, "y26": None, "diff": None} for u in univs],
        "daily": daily, "fields": fields, "field_names": list(field_order),
        "heat": heat, "ttypes": ttypes, "compare": compare, "rush": rush, "allrank": allrank,
        "note_quota_unlimited": "대학이 '제한없음/◈'로 공시한 모집인원은 집계에서 제외됨",
        "meta": {
            "basis_date": basis,
            "collection_window": {"from": days[0], "to": basis, "days": len(days)},
            "source": {
                "file": "구글드라이브/2027학년도 대학별 접수 자료.xlsx",
                "sha256": None,  # 호출부에서 채움
                "modified_kst": None,
            },
            "stamp_range": [min(r["stamp"] for r in latest if r["stamp"]),
                            max(r["stamp"] for r in latest if r["stamp"])],
            "maps": {k: sup["sup"][k].get("version") for k in SUPPLEMENT_IDS},
            "compare_rule": {"membership": "supplements/compare_membership.json (승계 고정)",
                             "rate_null_excluded": True,
                             "duplicate_policy": "같은 본교학과 안 같은 대학·학과는 1회만, 우선순위 same > near",
                             "deduped": deduped},
            "ttypes_rule": "supplements/type_canon.json (원천 전형명 정규화 19종)",
            "null_rule": "모집인원 공란·모집 0은 경쟁률 미계산(null). 0으로 채우지 않음",
        },
        "checks": checks,
    }
    return dataset, dropped, dataset["univs"]


# ── 분할 산출(설계서 2장) ──────────────────────────────────────────────────
def split_files(ds, univs, period):
    basis = ds.get("meta", {}).get("basis_date") or ds.get("generated_from")
    common = {"schema_version": SCHEMA_VERSION, "period": period,
              "basis_date": basis, "generated_from": ds["generated_from"]}
    overview = dict(common)
    overview["dates"] = ds["dates"]
    overview["univs"] = [{"univ": u["univ"], "short": u["short"],
                          "y27": {k: u["y27"][k] for k in ("in_quota", "in_appl", "out_quota", "out_appl",
                                                          "tot_quota", "tot_appl", "in_rate", "out_rate",
                                                          "tot_rate", "rk_in_appl", "rk_tot_appl",
                                                          "rk_in_rate", "rk_tot_rate")}} for u in univs]
    overview["note_quota_unlimited"] = ds["note_quota_unlimited"]
    detail = dict(common)
    detail["allrank"] = ds["allrank"]
    detail["univ_detail"] = [{"short": u["short"], "top5": u["y27"]["top5"], "low5": u["y27"]["low5"]} for u in univs]
    return {
        "overview": overview,
        "daily": {**common, "daily": ds["daily"], "rush": ds["rush"]},
        "compare": {**common, "compare": ds["compare"]},
        "fields": {**common, "fields": ds["fields"], "field_names": ds["field_names"]},
        "types": {**common, "ttypes": ds["ttypes"], "heat": ds["heat"], "heat_fields": ds["field_names"]},
        "detail": detail,
    }


def write_period(out_root: Path, period_dir: str, files):
    d = out_root / period_dir
    d.mkdir(parents=True, exist_ok=True)
    written = {}
    for name, payload in files.items():
        p = d / f"{name}.json"
        p.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        written[name] = {"path": f"{period_dir}/{name}.json", "bytes": p.stat().st_size,
                         "sha256": sha256_file(p)}
    return written


# ── 승인 기준 대조 ─────────────────────────────────────────────────────────
def diff_walk(a, b, path="", extras=None):
    """a=승인 기준, b=새 산출. 기준의 모든 키·값·순서를 비교하고, 새 쪽 추가 키는 extras에 모은다."""
    out = []
    extras = [] if extras is None else extras
    if isinstance(a, dict) and isinstance(b, dict):
        for k in a:
            if k not in b:
                out.append((path + "/" + str(k), "missing_in_new", a[k], None))
            else:
                out += diff_walk(a[k], b[k], path + "/" + str(k), extras)
        for k in b:
            if k not in a:
                extras.append(path + "/" + str(k))
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append((path, "length", len(a), len(b)))
        for i, (x, y) in enumerate(zip(a, b)):
            out += diff_walk(x, y, f"{path}[{i}]", extras)
    else:
        num = (int, float)
        if isinstance(a, bool) or isinstance(b, bool):
            same = a == b
        elif isinstance(a, num) and isinstance(b, num):
            same = float(a) == float(b)
        else:
            same = a == b
        if not same:
            rel = "type" if not (isinstance(a, num) and isinstance(b, num)) and type(a) is not type(b) else "value"
            out.append((path, rel, a, b))
    return out


def flatten(obj, path="", out=None):
    out = [] if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            flatten(v, f"{path}/{k}", out)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            flatten(v, f"{path}[{i}]", out)
    else:
        out.append((path, obj))
    return out


def main():
    ap = argparse.ArgumentParser()
    here = Path(__file__).resolve().parent
    ap.add_argument("--xlsx", required=True)
    ap.add_argument("--supplements", default=str(here / "supplements"))
    ap.add_argument("--out", default=str(here / "data"))
    ap.add_argument("--period", default="수시2차")
    ap.add_argument("--check", help="승인 기준 JSON(수시2차 datasets) 경로 — 0건이면 PASS")
    ap.add_argument("--diff-csv", default=None)
    ap.add_argument("--audit-csv", default=None)
    a = ap.parse_args()

    xlsx = Path(a.xlsx)
    out = Path(a.out)
    sup = load_supplements(Path(a.supplements))
    rows = read_rows(xlsx)
    ds, dropped, univs = build(rows, sup)

    src_sha = sha256_file(xlsx)
    modified = datetime.fromtimestamp(xlsx.stat().st_mtime, KST).strftime("%Y-%m-%d %H:%M")
    ds["meta"]["source"]["sha256"] = src_sha
    ds["meta"]["source"]["modified_kst"] = modified
    ds["meta"]["compare_rule"]["dropped"] = dropped

    files = split_files(ds, univs, a.period)

    # 수시1차: 원천(크롤러)에 09/30 자료가 없으므로 고정 스냅샷을 supplements로 배포
    s1_src = Path(a.supplements) / "수시1차_snapshot.json"
    period_files = {f"2027/{a.period}": files}
    supplements_used = {k: sup["sup"][k] for k in SUPPLEMENT_IDS}
    if s1_src.exists():
        s1 = json.loads(s1_src.read_text(encoding="utf-8"))
        assert_no_duplicate_members(s1["compare"], "수시1차(고정 스냅샷)")
        s1_univs = [{"univ": u["univ"], "short": u["short"], "y27": u["y27"]} for u in s1["univs"]]
        period_files["2027/수시1차"] = split_files(s1, s1_univs, "수시1차")

    written = {}
    for pdir, f in period_files.items():
        written[pdir] = write_period(out, pdir, f)

    # 고정 자산: 원천으로 재생성 불가한 값(2026 마감 비교, 화면 상수)은 그대로 배포
    frozen = {}
    for name, rel, sp in (("y26t1", "2027/수시2차/y26t1.json", "y26t1_2026-11-21.json"),
                          ("page_constants", "page_constants.json", "page_constants.json")):
        sp_path = Path(a.supplements) / sp
        if not sp_path.exists():
            continue
        payload = json.loads(sp_path.read_text(encoding="utf-8"))
        body = payload.get("data", payload)
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(body, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        frozen[name] = {"path": rel, "bytes": dest.stat().st_size, "sha256": sha256_file(dest),
                        "provenance": payload.get("provenance", {})}

    supdir = out / "supplements"
    supdir.mkdir(parents=True, exist_ok=True)
    for k, v in supplements_used.items():
        (supdir / f"{k}.json").write_text(json.dumps(v, ensure_ascii=False, indent=1), encoding="utf-8")

    gen = hashlib.sha256(("|".join(f"{p}/{n}:{m['sha256']}" for p, fs in written.items()
                                  for n, m in sorted(fs.items()))).encode()).hexdigest()[:16]
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "generation_id": gen,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": ds["meta"]["source"],
        "periods": {
            "수시2차": {"available": True,
                        "basis_date": ds["meta"]["basis_date"],
                        "collection_window": ds["meta"]["collection_window"],
                        "files": written.get(f"2027/{a.period}", {})},
            "수시1차": ({"available": True, "basis_date": "2026-09-30",
                         "source": "supplements/수시1차_snapshot.json (원천 크롤러에 09/30 자료 없음 — 고정)",
                         "files": written["2027/수시1차"]} if "2027/수시1차" in written
                        else {"available": False}),
            "정시": {"available": False, "reason": "2027-01-04 접수 시작 전"},
        },
        "checks": ds["checks"],
        "frozen_assets": frozen,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"generation_id={gen} basis={ds['meta']['basis_date']} rows={ds['checks']['rows']} "
          f"univs={ds['checks']['universities']} depts={ds['checks']['dept_units']} "
          f"quota={ds['checks']['sum_univs_quota']} appl={ds['checks']['sum_univs_appl']} "
          f"blank_quota_rows={ds['checks']['quota_blank_rows']} dropped_members={len(dropped)}")
    for pdir, fs in written.items():
        for n, m in fs.items():
            print(f"  {m['path']:44s} {m['bytes']:>8,d} B  {m['sha256'][:12]}")

    if a.check:
        base = json.loads(Path(a.check).read_text(encoding="utf-8"))
        base_nometa = {k: v for k, v in base.items() if k != "meta"}
        new_nometa = {k: v for k, v in ds.items() if k != "meta"}
        extras = []
        diffs = diff_walk(base_nometa, new_nometa, "", extras)
        base_sha = (base.get("meta", {}).get("source") or {}).get("sha256")
        if base_sha and base_sha != src_sha:
            diffs.append(("/meta/source/sha256", "source_mismatch", base_sha, src_sha))
        if a.diff_csv:
            with open(a.diff_csv, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["path", "kind", "baseline", "new"])
                for row in diffs:
                    w.writerow(row)
        if a.audit_csv:
            base_flat = dict(flatten(base_nometa))
            new_flat = dict(flatten(new_nometa))
            with open(a.audit_csv, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["키", "승인기준값", "새산출값", "일치"])
                for k in base_flat:
                    bv, nv = base_flat[k], new_flat.get(k)
                    ok = (bv == nv) or (isinstance(bv, (int, float)) and isinstance(nv, (int, float))
                                        and not isinstance(bv, bool) and not isinstance(nv, bool)
                                        and float(bv) == float(nv))
                    w.writerow([k, json.dumps(bv, ensure_ascii=False), json.dumps(nv, ensure_ascii=False), "O" if ok else "X"])
            print(f"audit csv: {a.audit_csv} ({len(base_flat)}개 수치·필드)")
        if diffs:
            print(f"CHECK FAIL — 차이 {len(diffs)}건")
            for row in diffs[:25]:
                print("  ", row)
            sys.exit(2)
        print("CHECK PASS — 승인 기준과 차이 0건")
        if extras:
            print(f"  (새 산출에만 있는 검사·메타 키 {len(extras)}개: " + ", ".join(extras[:8]) + ")")
    return 0


if __name__ == "__main__":
    sys.exit(main())
