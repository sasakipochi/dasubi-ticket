"""公式座席表 PDF から座席 CSV を作る。

    .venv/bin/python tools/extract_seats.py reference/geigeki-concert-seat.pdf data/seats-geigeki-concert.csv

座標は PDF のポイント単位 (左上原点)。階・エリア・列は位置と列記号から判定し、
公式の席数内訳 (座席表右下の表) と照合して、一致しなければ失敗する。
"""
import collections
import csv
import math
import sys

from extract_seats_lib import load, segments

# 座席表右下の「座席数内訳」
OFFICIAL = {
    ("1", "main", "A-P"): 536, ("1", "main", "Q-T"): 82, ("1", "LB", ""): 29, ("1", "RB", ""): 29,
    ("2", "main", "A-H"): 274, ("2", "main", "I-O"): 287, ("2", "LB", ""): 61, ("2", "RB", ""): 61,
    ("3", "main", "A-G"): 414, ("3", "main", "H-K"): 136, ("3", "LB", ""): 45, ("3", "RB", ""): 45,
}


def area_of(x, y):
    """座標から (階, エリア) を決める。境界は座席表 PDF を見て決めた値。"""
    if y < 500:
        if x < 235:
            return "2", "LB"
        if x > 620:
            return "2", "RB"
        if 255 < x < 300 and y > 300:
            return "1", "LB"
        if 560 < x < 605 and y > 300:
            return "1", "RB"
        return "1", "main"
    if y < 886 and y >= 745 and (x < 240 or x > 620):
        return ("3", "LB") if x < 430 else ("3", "RB")
    if y < 770:
        return "2", "main"
    return "3", "main"


def label_votes(seats, seg, letters, reach=16):
    """区間の両端から列の向きに延ばした線上にある列記号を探す。"""
    votes = collections.Counter()
    if len(seg) < 2:
        return votes
    for end, prev in ((seg[0], seg[1]), (seg[-1], seg[-2])):
        e, p = seats[end], seats[prev]
        dx, dy = e["x"] - p["x"], e["y"] - p["y"]
        n = math.hypot(dx, dy)
        dx, dy = dx / n, dy / n
        best, bd = None, 1e9
        for c in letters:
            vx, vy = c["x"] - e["x"], c["y"] - e["y"]
            along = vx * dx + vy * dy
            perp = abs(-vx * dy + vy * dx)
            if 0 < along < reach and perp < 3.5 and along < bd:
                best, bd = c, along
        if best:
            votes[best["c"]] += 1
    return votes


def main(pdf, out):
    seats, free, _ = load(pdf)
    segs = segments(seats)
    letters = []
    for c in free:
        rest = "".join(ch for ch in c["line"] if not (ch.isdigit() or ch.isspace()))
        if rest == c["c"] and c["c"].isascii() and c["c"].isupper():
            letters.append(c)
    out_rows = []
    problems = []
    seg_labels = []
    for seg in segs:
        first = seats[seg[0]]
        floor, area = area_of(first["x"], first["y"])
        votes = label_votes(seats, seg, letters)
        how = "延長線上"
        if not votes:
            votes = label_votes(seats, seg, letters, reach=40)
            how = "延長線上(遠い)"
        if not votes:
            # 列の横に置かれた記号 (2階 LB/RB の A 列など)
            best, bd = None, 1e9
            for i in seg:
                for c in letters:
                    d = math.dist((seats[i]["x"], seats[i]["y"]), (c["x"], c["y"]))
                    if d < bd:
                        best, bd = c, d
            if best and bd < 12:
                votes[best["c"]] += 1
                how = "近く"
        seg_labels.append((seg, floor, area, votes))
    for seg, floor, area, votes in seg_labels:
        first = seats[seg[0]]
        if not votes:
            # 番号が続く隣の区間 (同じエリア) の列記号を引き継ぐ (2階 LB/RB の A 列の両端など)
            best, bd = None, 1e9
            for o, of, oa, ov in seg_labels:
                if o is seg or not ov or (of, oa) != (floor, area):
                    continue
                for mine, theirs, step in ((seg[-1], o[0], 1), (seg[0], o[-1], -1)):
                    if seats[theirs]["num"] == seats[mine]["num"] + step:
                        d = math.dist((seats[mine]["x"], seats[mine]["y"]), (seats[theirs]["x"], seats[theirs]["y"]))
                        if d < bd:
                            best, bd = ov, d
            if best and bd < 40:
                votes = best
                print(f"  (隣の区間から) {floor}階 {area} {first['num']}-{seats[seg[-1]]['num']} -> {best.most_common(1)[0][0]}")
        desc = f"{floor}階 {area} {first['num']}-{seats[seg[-1]]['num']} at ({first['x']:.0f},{first['y']:.0f})"
        if not votes:
            problems.append(f"列記号なし: {desc}")
            letter = "?"
        else:
            letter = votes.most_common(1)[0][0]
            if len(votes) > 1:
                problems.append(f"列記号が複数: {desc} {dict(votes)}")
        if how != "延長線上":
            print(f"  ({how}) {desc} -> {letter}")
        for i in seg:
            s = seats[i]
            out_rows.append({"floor": floor, "area": area, "row": letter, "number": s["num"],
                             "x": round(s["x"], 1), "y": round(s["y"], 1)})
    # 重複チェック
    keys = collections.Counter((r["floor"], r["area"], r["row"], r["number"]) for r in out_rows)
    for k, v in keys.items():
        if v > 1:
            problems.append(f"重複: {k} x{v}")
    # 公式内訳との照合
    got = collections.Counter()
    for r in out_rows:
        if r["area"] != "main":
            grp = ""
        else:
            grp = {"1": "A-P" if r["row"] <= "P" else "Q-T",
                   "2": "A-H" if r["row"] <= "H" else "I-O",
                   "3": "A-G" if r["row"] <= "G" else "H-K"}[r["floor"]]
        got[(r["floor"], r["area"], grp)] += 1
    for k, v in OFFICIAL.items():
        mark = "OK" if got[k] == v else "NG"
        print(f"{mark} {k[0]}階 {k[1]:4} {k[2]:3} 公式 {v:3} 抽出 {got[k]:3}")
        if got[k] != v:
            problems.append(f"席数不一致 {k}")
    for k in got:
        if k not in OFFICIAL:
            problems.append(f"想定外の区分 {k}: {got[k]}")
    print("合計", len(out_rows))
    by_row = collections.defaultdict(list)
    for r in out_rows:
        by_row[(r["floor"], r["area"], r["row"])].append(r["number"])
    for k in sorted(by_row):
        ns = sorted(by_row[k])
        print(f"  {k[0]}階 {k[1]:4} {k[2]}列 {len(ns):2}席 {ns[0]}-{ns[-1]}" + ("" if ns == list(range(ns[0], ns[-1] + 1)) else f" 欠番あり {ns}"))
    if problems:
        print("\n".join(problems))
        sys.exit(1)
    out_rows.sort(key=lambda r: (r["floor"], r["area"] != "main", r["area"], r["row"], r["number"]))
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["seat_key", "floor", "section", "row", "number", "x", "y", "sellable", "block"])
        for r in out_rows:
            section = {"main": "", "LB": "LB", "RB": "RB"}[r["area"]]
            key = f"{r['floor']}F-{section + '-' if section else ''}{r['row']}-{r['number']}"
            w.writerow([key, r["floor"], section, r["row"], r["number"], r["x"], r["y"], 1, "general"])
    print("wrote", out)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
