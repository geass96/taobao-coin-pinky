# -*- coding: utf-8 -*-
import re
OCR_RE = re.compile(r'^ocr "(.*)" @(\d+),(\d+)$')
ACT_WORDS = ["去完成", "去逛逛", "逛一逛", "立即领", "去领币", "去领取", "立即领取", "领取奖励", "去领", "去看看", "已完成", "已领取", "已领完", "去逛逛"]

def ocr_lines(t):
    out = []
    for ln in t.splitlines():
        m = OCR_RE.match(ln.strip())
        if m:
            out.append(dict(text=m.group(1).strip(), x=int(m.group(2)), y=int(m.group(3))))
    return out

def ocr_rows(t):
    """Return task rows from OCR: title (x/y), subtitle, button text + coords."""
    ls = ocr_lines(t)
    rows = []
    for i, l in enumerate(ls):
        if ("（" in l["text"] or "(" in l["text"]) and "/" in l["text"] and l["x"] < 800:
            # subtitle: next line within 110 px below and x < 700
            sub = ""
            for l2 in ls:
                if 0 < l2["y"] - l["y"] <= 110 and l2["x"] < 700 and l2 is not l:
                    sub = l2["text"]; break
            btn = None
            for b in ls:
                bt = b["text"].strip()
                if b["x"] > 850 and abs(b["y"] - l["y"]) <= 120 and any(w == bt or w in bt for w in ACT_WORDS):
                    if btn is None or abs(b["y"] - l["y"]) < abs(btn["y"] - l["y"]):
                        btn = b
            rows.append(dict(title=l["text"], ty=l["y"], tx=l["x"], sub=sub, btn=btn))
    rows.sort(key=lambda r: r["ty"])
    return rows

def show(t):
    for r in ocr_rows(t):
        b = r["btn"]
        print(f"  y={r['ty']:4d} {r['title']:<30} | {r['sub']:<22} | {b['text'] if b else '-':<5} @{b['x'] if b else 0},{b['y'] if b else 0}")

def balance(t):
    m = (re.search(r'ocr "[^"]*宝币[^0-9]{0,8}(\d{4,7})[^"]*" @\d+,(?:1\d\d|2[0-4]\d)', t)
         or re.search(r'text "(\d{4,7})"\s*@(?:4\d\d|5\d\d),(?:1[5-9]\d|2[0-4]\d)', t)
         or re.search(r'button "(\d+), 抵', t)
         or re.search(r'button "[^"]*,\s*(\d{4,6})"\s*@\d+,2[0-3]\d', t)
         or re.search(r'ocr "[^"]*?\b(\d{4,6})\b[^"]*?@4\d\d,2[01]\d', t)
         or re.search(r'ocr "[^"]*?(\d{4,5})\s*抵', t))
    if m: return int(m.group(1))
    m = re.search(r'text "抵(\d+(?:\.\d+)?)元"', t)
    return int(round(float(m.group(1)) * 100)) if m else None
