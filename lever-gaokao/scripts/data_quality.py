#!/usr/bin/env python3
"""Gaokao data quality engine: cross-source validation + rank-score map + anomaly detection."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb


def build_rank_map(con):
    rows = con.execute(
        "SELECT province, year, category, score, cumulative_count"
        " FROM score_range WHERE score IS NOT NULL AND cumulative_count IS NOT NULL"
        " ORDER BY province, year, category, score DESC"
    ).fetchall()
    rank_map = {}
    for province, year, category, score, cum in rows:
        key = f"{province}|{year}|{category}"
        if key not in rank_map:
            rank_map[key] = []
        rank_map[key].append({"rank": cum, "score": score})
    return rank_map


def cmd_build_rank_map(args):
    con = duckdb.connect(args.db, read_only=True)
    rank_map = build_rank_map(con)
    con.close()
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rank_map, ensure_ascii=False, indent=1), encoding="utf-8")
    total = sum(len(v) for v in rank_map.values())
    print(f"rank_map: {len(rank_map)} keys, {total} entries -> {out}")


def cmd_cross_validate(args):
    con = duckdb.connect(args.db, read_only=True)
    rank_map = build_rank_map(con)
    report = {"checked": 0, "mismatches": 0, "samples": []}
    for table in ("shandong_toudang_2026", "zhejiang_toudang_2026"):
        try:
            cols = [c[0] for c in con.execute(f"DESCRIBE {table}").fetchall()]
            rows = con.execute(f"SELECT * FROM {table}").fetchall()
        except Exception:
            continue
        si = cols.index("min_score") if "min_score" in cols else -1
        ri = cols.index("min_rank") if "min_rank" in cols else -1
        ni = cols.index("school_name") if "school_name" in cols else -1
        if si < 0 or ri < 0:
            continue
        province = "山东" if "shandong" in table else "浙江" if "zhejiang" in table else ""
        key = f"{province}|2026|综合"
        entries = rank_map.get(key, [])
        for row in rows:
            ms, mr = row[si], row[ri]
            if ms is None or mr is None:
                continue
            report["checked"] += 1
            derived = None
            for e in entries:
                if e["rank"] >= mr:
                    derived = e["score"]
                    break
            if derived is not None and derived != ms:
                report["mismatches"] += 1
                if len(report["samples"]) < 5:
                    report["samples"].append({
                        "school": row[ni] if ni >= 0 else "?",
                        "stored_score": ms, "derived_score": derived, "rank": mr,
                    })
    con.close()
    print(f"交叉验证: 检查 {report['checked']} 行, 分数不一致 {report['mismatches']} 行")
    for s in report["samples"]:
        print(f"  {s}")
    out = Path("data/reports/cross_validate.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def cmd_detect_anomalies(args):
    con = duckdb.connect(args.db, read_only=True)
    anomalies = []
    rows = con.execute("""
        SELECT university_name, COUNT(*), MIN(min_rank), MAX(min_rank),
               MAX(min_rank) - MIN(min_rank) AS spread
        FROM admission_major WHERE province='山东' AND year=2024 AND min_rank IS NOT NULL
        GROUP BY university_name HAVING COUNT(*) >= 5
          AND MAX(min_rank) - MIN(min_rank) > 300000
        ORDER BY 5 DESC LIMIT 10
    """).fetchall()
    for r in rows:
        anomalies.append({"rule": "R1_rank_spread", "school": r[0], "majors": r[1], "spread": r[4]})
    rows = con.execute("""
        SELECT university_name, major_name, min_rank FROM admission_major
        WHERE province='山东' AND year=2024 AND min_rank IS NOT NULL AND min_rank < 10 LIMIT 5
    """).fetchall()
    for r in rows:
        anomalies.append({"rule": "R2_extreme_rank", "school": r[0], "major": r[1], "rank": r[2]})
    rows = con.execute("""
        SELECT university_name, major_name, min_rank, COUNT(*) AS c
        FROM admission_major WHERE province='山东' AND year=2024 AND min_rank IS NOT NULL
        GROUP BY 1,2,3 HAVING COUNT(*) > 1 LIMIT 5
    """).fetchall()
    for r in rows:
        anomalies.append({"rule": "R3_duplicate", "school": r[0], "major": r[1], "rank": r[2], "count": r[3]})
    rows = con.execute("""
        SELECT university_name, COUNT(DISTINCT batch) AS batches,
               GROUP_CONCAT(DISTINCT batch) AS batch_list
        FROM admission_major WHERE province='山东' AND year=2024
        GROUP BY university_name HAVING COUNT(DISTINCT batch) > 1 LIMIT 10
    """).fetchall()
    for r in rows:
        anomalies.append({"rule": "R4_batch_mix", "school": r[0], "batches": r[2]})
    con.close()
    print(f"异常检测: {len(anomalies)} 条")
    for a in anomalies:
        print(f"  [{a['rule']}] {a.get('school','')}")
    out = Path("data/reports/anomalies.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(anomalies, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Gaokao data quality engine")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("build-rank-map")
    p1.add_argument("--db", default="data/gaokao.duckdb")
    p1.add_argument("--output", default="data/rank_map.json")
    p1.set_defaults(func=cmd_build_rank_map)
    p2 = sub.add_parser("cross-validate")
    p2.add_argument("--db", default="data/gaokao.duckdb")
    p2.set_defaults(func=cmd_cross_validate)
    p3 = sub.add_parser("detect-anomalies")
    p3.add_argument("--db", default="data/gaokao.duckdb")
    p3.set_defaults(func=cmd_detect_anomalies)
    p_all = sub.add_parser("all")
    p_all.add_argument("--db", default="data/gaokao.duckdb")
    p_all.add_argument("--output", default="data/rank_map.json")
    p_all.set_defaults(func=lambda a: (cmd_build_rank_map(a), cmd_cross_validate(a), cmd_detect_anomalies(a)))
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
