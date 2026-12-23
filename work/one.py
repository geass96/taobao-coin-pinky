# -*- coding: utf-8 -*-
"""one.py — tiny interactive helper for the 淘金币 task sheet (never orders).
Usage:
  python one.py open            open coin page + 更多金币等你赚 sheet, dump buttons + shot.png
  python one.py scroll [n]      swipe sheet up n times, dump buttons + shot.png
  python one.py tap <y> [x]     tap right-side button at (x=1049,y), handle landing, report balance
  python one.py back            press back, report screen
"""
import os, sys, time, base64
sys.path.insert(0, '.')
from pinky_coin import Coin, parse
from ocr_rows import ocr_lines, balance
from runner import screen_line, APPS

FORBIDDEN = ["下单", "购买", "买限时", "充值", "充话费", "支付订单", "去支付", "确认支付", "付款"]
BTN_OK = ("去完成", "去逛逛", "逛一逛", "立即领", "去领币", "领取奖励", "立即领取", "去领取", "去领", "去看看")

def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)
def snap(c): return c.call("phone_observe", {"ocr": True})
def in_tb(t): return "app: 淘宝" in screen_line(t)
def find_el(t, pred):
    for e in parse(t):
        if pred(e): return e
    return None

def shot(c, name="shot.png"):
    r = c.pk.call("phone_observe", {"screenshot": True})
    for x in r["result"]["content"]:
        if x.get("type") == "image":
            open(name, "wb").write(base64.b64decode(x["data"]))

def dump(t):
    log(screen_line(t)[:100], "| bal", balance(t))
    for e in parse(t):
        if e["role"] == "button" and e["x"] >= 880 and 90 < e["y"] < 2670 and len(e["label"]) < 20:
            log("   R", e["ref"], e["label"], "@%d,%d" % (e["x"], e["y"]))
    for l in ocr_lines(t):
        log("   ocr @%d,%d %s" % (l["x"], l["y"], l["text"]))

def open_sheet(c):
    t = snap(c)
    for i in range(10):
        if not in_tb(t):
            c.call("phone_launch", {"app": "com.taobao.taobao"}); time.sleep(3); t = snap(c); continue
        if any("今日速赚" in l["text"] for l in ocr_lines(t)) or any("今日速赚" in e["label"] or "更多金币等你赚" in e["label"] for e in parse(t)):
            break
        e = find_el(t, lambda e: e["role"] == "button" and e["label"].strip('"') == "赚更多金币")
        if e:
            log("tap 赚更多金币 @601,721")
            c.call("phone_tap", {"x": 601, "y": 721, "intent": "打开金币任务面板", "settle_ms": 800}); time.sleep(1.4); t = snap(c); continue
        e = find_el(t, lambda e: e["label"].strip('"') == "领淘金币")
        if e:
            c.call("phone_tap", {"x": 750, "y": 550, "intent": "打开淘金币页面", "settle_ms": 800}); time.sleep(1.5); t = snap(c); continue
        c.call("phone_key", {"key": "back", "intent": "返回淘金币页", "settle_ms": 700}); time.sleep(0.9); t = snap(c)
    # expand if collapsed
    e = find_el(t, lambda e: e["role"] == "button" and "更多金币" in e["label"] and "展开" in e["label"])
    if e:
        log("expand")
        c.call("phone_tap", {"ref": e["ref"], "intent": "展开任务列表", "settle_ms": 800}); time.sleep(1.0); t = snap(c)
    return t

def allow_dialogs(c, t):
    for _ in range(3):
        a = find_el(t, lambda e: e["role"] == "button" and e["label"].strip('"') in ("本次允许", "始终允许"))
        if a:
            log("   dialog ->", a["label"])
            c.call("phone_tap", {"ref": a["ref"], "intent": "允许跳转App完成淘金币任务", "settle_ms": 800}); time.sleep(1.2); t = snap(c); continue
        z = next((l for l in ocr_lines(t) if l["text"].strip() in ("本次允许", "始终允许")), None)
        if z:
            log("   dialog(OCR) ->", z["text"])
            c.call("phone_tap", {"x": z["x"], "y": z["y"], "intent": "允许跳转App完成淘金币任务", "settle_ms": 800}); time.sleep(1.2); t = snap(c); continue
        break
    return t

def handle_list(c):
    t0 = time.time(); cnt = None
    for i in range(12):
        c.call("phone_swipe", {"from": {"x": 600, "y": 2100}, "to": {"x": 600, "y": 1200}, "duration_ms": 400, "intent": "浏览购物清单", "settle_ms": 500})
        time.sleep(3.4)
        t = c.call("phone_observe", {"ocr": False})
        cnt = None
        for e in parse(t):
            lab = e["label"].strip('"')
            if e["role"] == "text" and lab.isdigit() and e["y"] < 320 and e["x"] < 520: cnt = int(lab)
        log("     scroll %d -> 已得 %s (%.0fs)" % (i + 1, cnt, time.time() - t0))
        if cnt is not None and cnt >= 60: break
        if time.time() - t0 > 45: break

def handle_feed(c, t):
    import re
    m = re.search(r'浏览\s*(\d+)\s*[S秒]', t)
    need = (int(m.group(1)) + 3) if m else 12
    els = parse(t)
    cards = [e for e in els if e["role"] == "button" and ("¥" in e["label"] or "金币已抵" in e["label"]) and len(e["label"]) > 15]
    on_grid = ("秒可领" in t) or ("可领" in t)
    log("   [feed] grid=%s cards=%d need=%ss" % (on_grid, len(cards), need))
    if on_grid and cards:
        card = next((e for e in cards if 400 < e["y"] < 2100), cards[0])
        c.call("phone_tap", {"x": card["x"], "y": card["y"], "intent": "进入商品详情浏览", "settle_ms": 800}); time.sleep(1.2)
        time.sleep(need)
        c.call("phone_key", {"key": "back", "intent": "浏览完成返回", "settle_ms": 700}); time.sleep(1.0)
        t3 = snap(c)
        if "秒可领" in t3:
            c.call("phone_key", {"key": "back", "intent": "返回淘金币任务面板", "settle_ms": 700}); time.sleep(0.9)
    else:
        time.sleep(need)
        c.call("phone_key", {"key": "back", "intent": "浏览完成返回", "settle_ms": 700}); time.sleep(1.0)

def do_tap(c, x, y):
    t0 = snap(c); b0 = balance(t0)
    log("TAP @%d,%d | bal %s" % (x, y, b0))
    c.call("phone_tap", {"x": int(x), "y": int(y), "intent": "做任务", "settle_ms": 800})
    time.sleep(1.1)
    t = snap(c)
    log("   landed:", screen_line(t)[:70], "| OCR:", [l["text"] for l in ocr_lines(t)][:8])
    t = allow_dialogs(c, t)
    if not in_tb(t):
        log("   LEFT TAOBAO:", screen_line(t)[:90])
        time.sleep(10)
        c.call("phone_launch", {"app": "com.taobao.taobao"}); time.sleep(3.0)
        t = snap(c)
        log("   back in taobao:", screen_line(t)[:70], "| bal", balance(t))
        return
    for step in range(3):
        els = parse(t)
        if "每浏览15秒得" in t or "淘宝购物单" in t or "淘宝购物清单" in t:
            handle_list(c); break
        if ("秒可领" in t) or ("加入购物车" in t) or ("立即购买" in t) or ("领券购买" in t):
            handle_feed(c, t); break
        done_ind = any("任务已完成" in e["label"] for e in els) or any("任务已完成" in l["text"] for l in ocr_lines(t))
        b = find_el(t, lambda e: e["role"] == "button" and e["label"].strip('"') in BTN_OK)
        if b and not any(w in b["label"] for w in FORBIDDEN):
            log("   intermediate:", b["label"], "@%d,%d" % (b["x"], b["y"]))
            c.call("phone_tap", {"ref": b["ref"], "intent": "继续任务", "settle_ms": 800}); time.sleep(1.2); t = snap(c); t = allow_dialogs(c, t)
            if not in_tb(t):
                log("   LEFT TAOBAO:", screen_line(t)[:90]); time.sleep(10)
                c.call("phone_launch", {"app": "com.taobao.taobao"}); time.sleep(3.0); t = snap(c); break
            log("   now:", screen_line(t)[:70], "| OCR:", [l["text"] for l in ocr_lines(t)][:8])
            continue
        n = 1 if done_ind else 8
        log("   visit page (done_ind=%s) wait %ss | OCR: %s" % (done_ind, n, [l["text"] for l in ocr_lines(t)][:6]))
        time.sleep(n); break
    c.call("phone_key", {"key": "back", "intent": "返回淘金币任务面板", "settle_ms": 700}); time.sleep(1.0)
    t = snap(c)
    log("   after back:", screen_line(t)[:70], "| bal", balance(t))

def main():
    c = Coin()
    args = {"task": "完成淘金币每日任务（不下单）", "apps": APPS}
    dev = os.environ.get("PINKY_DEVICE", "")
    if dev:
        args["device"] = dev
    log(c.call("phone_connect", args).splitlines()[0])
    cmd = sys.argv[1] if len(sys.argv) > 1 else "open"
    if cmd == "open":
        t = open_sheet(c); dump(t); shot(c)
    elif cmd == "scroll":
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 1
        for i in range(n):
            c.call("phone_swipe", {"from": {"x": 600, "y": 2200}, "to": {"x": 600, "y": 1000}, "duration_ms": 400, "intent": "滚动任务列表", "settle_ms": 600})
            time.sleep(0.9)
        t = snap(c); dump(t); shot(c)
    elif cmd == "tap":
        y = int(sys.argv[2]); x = int(sys.argv[3]) if len(sys.argv) > 3 else 1049
        do_tap(c, x, y)
    elif cmd == "back":
        c.call("phone_key", {"key": "back", "intent": "返回", "settle_ms": 700}); time.sleep(1.0)
        t = snap(c); dump(t)
    elif cmd == "shot":
        t = snap(c); dump(t); shot(c)
    c.close()

if __name__ == "__main__":
    main()
