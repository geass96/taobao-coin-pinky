# -*- coding: utf-8 -*-
"""Drive Taobao 淘金币 tasks through Pinky's local MCP server (one session)."""
import json, re, sys, time
from pinky_mcp import Pinky, show

ACTIONS = {"去完成", "去逛逛", "逛一逛", "立即领", "去领币", "领取奖励", "立即领取", "去领取", "去看看", "去领"}
SKIP_WORDS = ["下单", "购买", "买精", "买限时", "任意下单", "充值", "去支付", "确认支付", "支付订单",
              "邀请", "拉好友", "拉1人", "助力", "分享"]

LINE_RE = re.compile(r'^\[(\d+)\] (\S+) (.*?) @(\d+),(\d+)')

def parse(text):
    """Return list of dicts for element lines, plus meta lines."""
    els = []
    for ln in text.splitlines():
        m = LINE_RE.match(ln.strip())
        if m:
            els.append(dict(ref=int(m.group(1)), role=m.group(2), label=m.group(3), x=int(m.group(4)), y=int(m.group(5))))
    return els

def norm(label):
    return label.strip().strip('"')

def rows(els):
    """Task rows: card element containing (x/y) + action button at same y to the right."""
    out = []
    cards = [e for e in els if e["role"] == "button" and re.search(r'\(\d+/\d+\)', e["label"])]
    for c in cards:
        acts = [e for e in els if e["role"] == "button" and norm(e["label"]) in ACTIONS and abs(e["y"] - c["y"]) <= 70 and e["x"] > c["x"]]
        if not acts:
            continue
        a = min(acts, key=lambda e: abs(e["y"] - c["y"]))
        m = re.search(r'\((\d+)/(\d+)\)', c["label"])
        # title: first segment after image hashes - take the part containing (x/y)
        parts = [p.strip() for p in c["label"].split(",")]
        title = next((p for p in parts if re.search(r'\(\d+/\d+\)', p)), parts[0])
        out.append(dict(title=title, cur=int(m.group(1)), tot=int(m.group(2)),
                        act_ref=a["ref"], act=norm(a["label"]), card_ref=c["ref"], y=c["y"]))
    out.sort(key=lambda r: r["y"])
    return out

class Coin:
    def __init__(self):
        self.pk = Pinky(timeout=90)
    def call(self, name, args):
        r = self.pk.call(name, args)
        if r.get("error"):
            return "ERROR " + json.dumps(r["error"], ensure_ascii=False)
        res = r.get("result", {})
        txt = "\n".join(b.get("text", "") for b in res.get("content", []) if b.get("type") == "text")
        return txt
    def observe(self, wait_ms=0):
        t = self.call("phone_observe", {"wait_ms": wait_ms} if wait_ms else {})
        return t, parse(t)
    def tap(self, ref, intent="淘金币任务"):
        return self.call("phone_tap", {"ref": ref, "intent": intent, "settle_ms": 1500})
    def tapxy(self, x, y, intent="淘金币任务"):
        return self.call("phone_tap", {"x": x, "y": y, "intent": intent, "settle_ms": 1500})
    def swipe(self, direction="up", intent="滚动任务列表"):
        return self.call("phone_swipe", {"direction": direction, "intent": intent, "settle_ms": 1500})
    def key(self, k, intent="返回"):
        return self.call("phone_key", {"key": k, "intent": intent, "settle_ms": 1500})
    def launch(self, app):
        return self.call("phone_launch", {"app": app})
    def close(self):
        self.pk.close()

def find(els, pred):
    for e in els:
        if pred(e):
            return e
    return None

def report(els):
    for r in rows(els):
        print(f"  [{r['act_ref']}] {r['title']} -> {r['act']} (y={r['y']})")

if __name__ == "__main__":
    c = Coin()
    print(c.call("phone_connect", {"task": "完成淘金币每日任务（不下单）"}).splitlines()[0])
    print(c.launch("com.taobao.taobao").splitlines()[0])
    t, els = c.observe()
    e = find(els, lambda e: e["label"].strip('"') == "领淘金币")
    print("coin entry:", e)
    if e:
        print(c.tap(e["ref"], "打开淘金币页面").splitlines()[0])
    t, els = c.observe()
    e = find(els, lambda e: "赚更多金币" in e["label"])
    print("earn:", e)
    if e:
        print(c.tap(e["ref"], "打开金币任务面板").splitlines()[0])
    t, els = c.observe()
    e = find(els, lambda e: "更多金币等你赚" in e["label"] and "展开" in e["label"])
    print("expand:", e)
    if e:
        print(c.tap(e["ref"], "展开任务列表").splitlines()[0])
    time.sleep(1)
    t, els = c.observe()
    print("--- rows ---")
    report(els)
    c.close()
