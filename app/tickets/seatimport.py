"""座席 CSV の取込み。

列: seat_key,floor,section,row,number,x,y,sellable,block[,note]
- 取込み前に、追加・変更・削除の件数、重複、階別席数を表示する。
- 発券済み (有効・入場済み・仮押さえ) の席は、番号や位置が変わる変更・削除を拒否する。
"""
import csv
import io
from collections import Counter

from django.db import transaction

from .models import Seat, Ticket

FIELDS = ["seat_key", "floor", "section", "row", "number", "x", "y", "sellable", "block"]


def _parse(data):
    rows, errors = [], []
    reader = csv.DictReader(io.StringIO(data))
    missing = [f for f in FIELDS if f not in (reader.fieldnames or [])]
    if missing:
        return [], [f"列が足りません: {', '.join(missing)}"]
    for i, r in enumerate(reader, start=2):
        try:
            rows.append({
                "seat_key": r["seat_key"].strip(),
                "floor": int(r["floor"]),
                "section": (r["section"] or "").strip().upper(),
                "row": r["row"].strip().upper(),
                "number": int(r["number"]),
                "x": float(r["x"]),
                "y": float(r["y"]),
                "sellable": str(r["sellable"]).strip().lower() in ("1", "true", "yes", "y", "○"),
                "block": (r["block"] or "general").strip(),
                "note": (r.get("note") or "").strip(),
            })
        except (ValueError, KeyError, AttributeError) as e:
            errors.append(f"{i}行目: {e}")
    return rows, errors


def import_seats(performance, data, apply=False):
    rows, errors = _parse(data)
    keys = Counter(r["seat_key"] for r in rows)
    pos = Counter((r["floor"], r["section"], r["row"], r["number"]) for r in rows)
    dup_keys = [k for k, v in keys.items() if v > 1]
    dup_pos = [k for k, v in pos.items() if v > 1]
    if dup_keys:
        errors.append("seat_key の重複: " + ", ".join(dup_keys[:20]))
    if dup_pos:
        errors.append("階・区分・列・番の重複: " + ", ".join(map(str, dup_pos[:20])))
    existing = {s.seat_key: s for s in Seat.objects.filter(performance=performance)}
    sold = set(Ticket.objects.filter(seat__performance=performance, status__in=Ticket.ACTIVE)
               .values_list("seat__seat_key", flat=True))
    added, changed, removed, blocked = [], [], [], []
    new_keys = set()
    for r in rows:
        new_keys.add(r["seat_key"])
        s = existing.get(r["seat_key"])
        if s is None:
            added.append(r["seat_key"])
            continue
        diff = [f for f in ("floor", "section", "row", "number", "x", "y", "sellable", "block", "note")
                if getattr(s, f) != r[f] and not (f in ("x", "y") and abs(getattr(s, f) - r[f]) < 0.05)]
        if diff:
            changed.append((r["seat_key"], diff))
            if r["seat_key"] in sold and set(diff) & {"floor", "section", "row", "number", "sellable"}:
                blocked.append(f"{r['seat_key']} は発券済みのため {', '.join(diff)} を変更できません")
    for k in existing:
        if k not in new_keys:
            removed.append(k)
            if k in sold:
                blocked.append(f"{k} は発券済みのため削除できません")
    errors += blocked
    by_floor = Counter((r["floor"], r["section"] or "中央") for r in rows)
    by_block = Counter(r["block"] for r in rows if r["sellable"])
    report = {
        "ok": not errors, "errors": errors, "total": len(rows), "added": added, "changed": changed,
        "removed": removed, "by_floor": sorted(by_floor.items()), "by_block": sorted(by_block.items()),
        "unsellable": sum(1 for r in rows if not r["sellable"]),
    }
    if apply and not errors:
        with transaction.atomic():
            for r in rows:
                Seat.objects.update_or_create(performance=performance, seat_key=r["seat_key"],
                                              defaults={k: v for k, v in r.items() if k != "seat_key"})
            Seat.objects.filter(performance=performance, seat_key__in=removed).delete()
    return report
