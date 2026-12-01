"""東京芸術劇場コンサートホールの公式座席表 PDF から座席の位置と番号を取り出す。"""
import collections
import math

import pymupdf


def load(pdf_path):
    doc = pymupdf.open(pdf_path)
    page = doc[0]
    seats = []
    for d in page.get_drawings():
        if d.get("type") == "fs" and d.get("fill") == (1.0, 1.0, 1.0) and len(d["items"]) == 8:
            r = d["rect"]
            if 6 <= r.width <= 11 and 6 <= r.height <= 11:
                x, y = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
                # 同じ位置に枠が二重に描かれている席がある (番号の文字が2つの枠に分かれる) ので1つにまとめる
                if any(math.dist((x, y), (o["x"], o["y"])) < 3 for o in seats):
                    continue
                seats.append({"x": x, "y": y, "chars": []})
    free = []
    raw = page.get_text("rawdict")
    for b in raw["blocks"]:
        for line in b.get("lines", []):
            line_text = "".join(ch["c"] for sp in line["spans"] for ch in sp["chars"]).strip()
            for s in line["spans"]:
                for ch in s["chars"]:
                    if ch["c"].isspace():
                        continue
                    bx = ch["bbox"]
                    c = {"x": (bx[0] + bx[2]) / 2, "y": (bx[1] + bx[3]) / 2, "c": ch["c"],
                         "dir": line["dir"], "o": ch["origin"], "line": line_text}
                    best, bd = None, 1e9
                    for st in seats:
                        dd = (st["x"] - c["x"]) ** 2 + (st["y"] - c["y"]) ** 2
                        if dd < bd:
                            best, bd = st, dd
                    if bd < 4.5 ** 2:
                        best["chars"].append(c)
                    else:
                        free.append(c)
    for st in seats:
        cs = st["chars"]
        if cs:
            dx, dy = cs[0]["dir"]
            cs.sort(key=lambda c: c["o"][0] * dx + c["o"][1] * dy)
        t = "".join(c["c"] for c in cs)
        st["num"] = int(t) if t.isdigit() else None
        del st["chars"]
    return seats, free, page.rect


def segments(seats, gap=11.5):
    """番号が1つずつ増えて隣り合う座席をつないで、列の区間を作る。"""
    by_num = collections.defaultdict(list)
    for i, s in enumerate(seats):
        if s["num"] is not None:
            by_num[s["num"]].append(i)
    nxt, prv = {}, {}
    for i, s in enumerate(seats):
        if s["num"] is None:
            continue
        best, bd = None, 1e9
        for j in by_num.get(s["num"] + 1, []):
            dd = math.dist((s["x"], s["y"]), (seats[j]["x"], seats[j]["y"]))
            if dd < bd:
                best, bd = j, dd
        if best is not None and bd < gap and best not in prv:
            nxt[i] = best
            prv[best] = i
    segs = []
    for i, s in enumerate(seats):
        if s["num"] is None or i in prv:
            continue
        seg = [i]
        while seg[-1] in nxt:
            seg.append(nxt[seg[-1]])
        segs.append(seg)
    return segs
