# -*- coding: utf-8 -*-
"""Element-ref based runner for 淘金币 tasks, with OCR fallback for reading feed headers."""
import re, sys, time, base64
from pinky_coin import Coin, parse, find
from ocr_rows import ocr_rows, ocr_lines, show, balance

APPS = ["com.taobao.taobao", "com.tmall.wireless", "com.taobao.idlefish", "com.taobao.litetao",
        "com.baidu.searchbox", "com.eg.android.AlipayGphone"]
ACT = {"去完成", "去逛逛", "逛一逛", "立即领", "去领币", "去领取", "立即领取", "领取奖励", "去领", "去看看", "去逛逛"}

def snap(c, shot=None):
    t = c.call("phone_observe", {"ocr": True})
    if shot:
        r = c.pk.call("phone_observe", {"screenshot": True})
        for x in r["result"]["content"]:
            if x.get("type") == "image":
                open(f"shots/{shot}.jpg", "wb").write(base64.b64decode(x["data"]))
    return t

def screen_line(t):
    for l in t.splitlines():
        if l.startswith("screen"):
            return l
    return ""

def erows(t):
    """Element rows: (title, cur, tot, act_ref, act_label, card_y, x)."""
    els = parse(t)
    out = []
    for e in els:
        if e["role"] == "button" and re.search(r'\(\d+/\d+\)', e["label"]):
            parts = [p.strip() for p in e["label"].split(",")]
            title = next((p for p in parts if re.search(r'\(\d+/\d+\)', p)), parts[0])
            m = re.search(r'\((\d+)/(\d+)\)', title)
            acts = [a for a in els if a["role"] == "button" and a["x"] > e["x"] and abs(a["y"] - e["y"]) <= 70
                    and a["ref"] != e["ref"] and a["label"].strip('"') in ACT | {"已完成", "已领取"}]
            a = min(acts, key=lambda a: abs(a["y"] - e["y"])) if acts else None
            out.append(dict(title=title, cur=int(m.group(1)), tot=int(m.group(2)),
                            act_ref=a["ref"] if a else None, act=a["label"].strip('"') if a else "",
                            act_x=a["x"] if a else None, act_y=a["y"] if a else None,
                            y=e["y"], x=e["x"]))
    out.sort(key=lambda r: r["y"])
    return out

def show_erows(t):
    for r in erows(t):
        print(f"  y={r['y']:4d} {r['title']:<30} -> {r['act_ref']} {r['act']}")

def need_secs(t, default=12):
    m = re.search(r'浏览\s*(\d+)\s*[S秒]', t)
    if not m:
        m = re.search(r'(\d+)\s*秒可领', t)
    return (int(m.group(1)) + 4) if m else default

def handle_feed(c, dwell=None, shot=None):
    """On feed grid or product page: per user rule tap one product, wait required secs, back out."""
    t = snap(c)
    print("   page:", screen_line(t)[:110])
    need = need_secs(t, 12)
    if dwell:
        need = max(need, dwell)
    els = parse(t)
    cards = [e for e in els if e["role"] == "button" and ("¥" in e["label"] or "金币已抵" in e["label"]) and len(e["label"]) > 15]
    on_grid = ("秒可领" in t) or ("可领" in t) or ("秒" in t and "浏览" in t)
    if on_grid and cards:
        card = next((e for e in cards if 400 < e["y"] < 2100), cards[0])
        print(f"   tap card @{card['x']},{card['y']}: {card['label'][:50]}")
        c.call("phone_tap", {"x": card["x"], "y": card["y"], "intent": "进入商品详情浏览", "settle_ms": 2000})
        time.sleep(2.5)
        t2 = snap(c)
        print("   product page:", screen_line(t2)[:110])
        time.sleep(need)
        print(f"   waited {need}s -> back")
        c.call("phone_key", {"key": "back", "intent": "浏览完成返回", "settle_ms": 1500})
        time.sleep(2)
        t3 = snap(c)
        print("   after back:", screen_line(t3)[:110])
        if "秒可领" in t3 or ("可领" in t3 and "去完成" not in t3 and "更多金币" not in t3):
            print("   still on feed grid -> back again")
            time.sleep(1.5)
            c.call("phone_key", {"key": "back", "intent": "返回淘金币任务面板", "settle_ms": 1500})
            time.sleep(1.5)
    else:
        print("   treating as product/detail page; waiting", need)
        time.sleep(need)
        c.call("phone_key", {"key": "back", "intent": "浏览完成返回", "settle_ms": 1500})
        time.sleep(1.5)

def allow_dialogs(c, t, tries=3):
    for _ in range(tries):
        sl = screen_line(t)
        els = parse(t)
        allow = next((e for e in els if e["role"] == "button" and e["label"].strip('"') in ("本次允许", "始终允许")), None)
        if allow and ("权限控制器" in sl or "安全服务" in sl or "permission" in sl or "security" in sl):
            print("   dialog ->", allow["label"])
            c.call("phone_tap", {"ref": allow["ref"], "intent": "允许跳转App完成淘金币任务", "settle_ms": 2000})
            time.sleep(2.5)
            t = snap(c)
            print("   now:", screen_line(t)[:120])
        else:
            break
    return t

def run(c, sub, dwell=None, shot=None):
    t = snap(c)
    b0 = balance(t)
    rs = [r for r in erows(t) if sub in r["title"].replace(" ", "")]
    if not rs:
        print(f"!! '{sub}' not in panel rows:"); show_erows(t); return None
    r = rs[0]
    if r["act"] in ("已完成", "已领取"):
        print(f"-- {r['title']} already {r['act']}"); return None
    if not r["act_ref"]:
        print(f"!! {r['title']} no action button"); return None
    print(f"== {r['title']} [{r['act']}] bal={b0}")
    out = c.call("phone_tap", {"ref": r["act_ref"], "intent": f"做任务：{r['title']}", "settle_ms": 2000})
    print("   tap:", out.splitlines()[0][:90])
    time.sleep(2)
    t2 = snap(c)
    print("   landed:", screen_line(t2)[:120])
    t2 = allow_dialogs(c, t2)
    sl = screen_line(t2)
    if "app: 淘宝" not in sl:
        print("   LEFT TAOBAO:", sl[:130])
        if shot: snap(c, shot=shot)
        return ("other", t2)
    if "秒可领" in t2 or "可领" in t2 or "加入购物车" in t2 or "领券购买" in t2 or "立即购买" in t2 or "金币已抵" in t2:
        handle_feed(c, dwell=dwell, shot=shot)
    else:
        print("   unknown landing; OCR:")
        for l in t2.splitlines():
            if l.startswith("ocr"): print("     ", l)
        if shot: snap(c, shot=shot)
        return ("unknown", t2)
    t3 = snap(c)
    b1 = balance(t3)
    print(f"   bal {b0} -> {b1} (delta {None if b1 is None or b0 is None else b1 - b0})")
    return ("done", t3)

if __name__ == "__main__":
    c = Coin()
    print(c.call("phone_connect", {"task": "完成淘金币每日任务（不下单）", "apps": APPS}).splitlines()[0])
    for spec in sys.argv[1:]:
        sub, _, d = spec.partition("@")
        run(c, sub, dwell=int(d) if d else None)
    t = snap(c)
    print("--- rows now ---"); show_erows(t); print("bal", balance(t))
    c.close()
