# -*- coding: utf-8 -*-
"""AdbCoin: fast_run.Coin 的 adb 主屏实现（无 Pinky companion）。

每条 phone_observe 用 adb screencap + RapidOCR 识别屏幕，再合成为 fast_run 认识的 Pinky observe 文本：
  screen 1200x2670 · app: 淘宝 (com.taobao.taobao) · portrait · keyboard hidden
  [101] button "赚更多金币" @601,721
  [102] button "去完成" @1049,2341
  ...
  ocr "文字" @x,y
按钮/卡片按 OCR 行与规则合成（不依赖 uiautomator dump：小米 15 上 dump 常卡 idle 12s 失败）。
点击 ref → 坐标由最近一次 observe 的 refs 表解析。
"""
import re
import time
import random

from adb_ctl import AdbPhone

W, H = 1200, 2670

APP_NAMES = {
    "com.taobao.taobao": "淘宝",
    "com.tmall.wireless": "天猫",
    "com.taobao.idlefish": "闲鱼",
    "com.taobao.litetao": "淘宝特价版",
    "com.baidu.searchbox": "百度",
    "com.eg.android.AlipayGphone": "支付宝",
    "com.taobao.live": "点淘",
    "com.miui.home": "桌面",
}

ACT_WORDS = ("去完成", "去逛逛", "逛一逛", "立即领", "去领币", "领取奖励", "立即领取", "去领取",
             "去领", "去看看", "已完成", "已领取", "已领完", "去签到", "领888")
DIALOG_WORDS = ("本次允许", "始终允许")
HOT_WORDS = ("近一个月", "点击近一周", "行业新趋", "行业口碑", "成交近一周")
# 出现这些词才把「¥…/金币已抵」行当商品卡（避免在搜索发现页被误判成网格）
PRODUCT_MARKS = ("秒可领", "综合", "销量", "筛选", "加入购物车", "金币已抵", "官方立减", "立即购买")


def _clean(s):
    return s.replace('"', "'").strip()


class AdbCoin:
    def __init__(self, serial=None, scale=0.5):
        self.ph = AdbPhone(**({"serial": serial} if serial else {}))
        self.scale = scale
        self.refs = {}
        self.lines = []
        self._next = 101
        self.last_observe = 0.0

    def close(self):
        pass

    # ---------------- observe ----------------
    def _focus_pkg(self):
        rc, out, err = self.ph.sh("dumpsys window | grep mCurrentFocus")
        m = re.findall(r'([A-Za-z][\w.]*)/[\w.$]+', out or "")
        return m[-1] if m else ""

    def _screen_line(self, pkg):
        if not pkg:
            return "screen %dx%d · portrait · keyboard hidden" % (W, H)
        name = APP_NAMES.get(pkg)
        if not name:
            if pkg.startswith("com.taobao"):
                name = "淘宝系"
            elif "launcher" in pkg or pkg.endswith(".home"):
                name = "桌面"
            else:
                name = pkg
        return "screen %dx%d · app: %s (%s) · portrait · keyboard hidden" % (W, H, name, pkg)

    def observe(self):
        t0 = time.time()
        img = self.ph.screencap()
        lines = self.ph.ocr(img, scale=self.scale)
        pkg = self._focus_pkg()
        self.lines = lines
        self.last_observe = time.time() - t0
        return self._compose(lines, pkg)

    # ---------------- 拟人落点 ----------------
    @staticmethod
    def _box_point(x, y, box):
        """在元素文本 bbox 放大的可点区域内随机取点（不再每次点同一像素）。"""
        if box:
            x0, y0, x1, y1 = box
            w, h = max(1, x1 - x0), max(1, y1 - y0)
            half_w = max(w * 0.55, 24)
            half_h = max(h * 0.75, 18)
            nx = x + random.uniform(-half_w, half_w)
            ny = y + random.uniform(-half_h, half_h)
        else:
            nx = x + random.uniform(-10, 10)
            ny = y + random.uniform(-10, 10)
        return int(min(W - 24, max(24, nx))), int(min(H - 90, max(150, ny)))

    def _box_at(self, x, y):
        """按 OCR 行 bbox（略放大）定位坐标所在的那行文字，返回其 bbox。"""
        best = None
        for l in self.lines:
            padx = max(24, int(l["w"] * 0.30))
            pady = max(14, int(l["h"] * 0.55))
            if l["x0"] - padx <= x <= l["x1"] + padx and l["y0"] - pady <= y <= l["y1"] + pady:
                d = abs(l["x"] - x) + abs(l["y"] - y)
                if best is None or d < best[0]:
                    best = (d, (l["x0"], l["y0"], l["x1"], l["y1"]))
        return best[1] if best else None

    def _compose(self, lines, pkg):
        self.refs = {}
        self.lines = lines
        els = []

        def add(role, label, x, y, box=None):
            ref = self._next
            self._next += 1
            self.refs[ref] = {"x": int(x), "y": int(y), "box": box}
            els.append((ref, role, _clean(label), int(x), int(y)))

        alltxt = " ".join(l["text"] for l in lines)
        has_prod_ctx = any(k in alltxt for k in PRODUCT_MARKS)
        for l in lines:
            txt = _clean(l["text"])
            n = txt.replace(" ", "").replace("\u3000", "")
            x, y = l["x"], l["y"]
            box = (l["x0"], l["y0"], l["x1"], l["y1"])
            if not n:
                continue
            if n in ACT_WORDS or n in DIALOG_WORDS:
                add("button", n, x, y, box)
            elif "赚更多金币" in n:
                add("button", "赚更多金币", x, y, box)
            elif "领淘金币" in n:
                add("button", "领淘金币", x, y, box)
            elif n.startswith("展开"):
                # 折叠态：Pinky 树里是 button "更多金币等你赚, 展开"
                add("button", "更多金币等你赚, 展开", x, y, box)
            elif n in ("关闭", "关闭按钮"):
                add("button", n, x, y, box)
            elif n == "首页":
                add("button", "首页", x, y, box)
            elif "推荐" in n and y > 2300:
                add("tab", n, x, y, box)
            elif any(k in n for k in HOT_WORDS):
                add("button", txt, x, y, box)
            elif has_prod_ctx and ("¥" in txt or "￥" in txt or "金币已抵" in txt) and 480 <= y <= 2300:
                # 商品卡：label 加长到 >=20 字以命中 fast_run._is_product / feed_cards
                add("button", txt + " 商品 正品保证 包邮 官方立减", x, y, box)
            else:
                add("text", txt, x, y, box)

        els.sort(key=lambda e: (e[4], e[3]))
        out = [self._screen_line(pkg)]
        for ref, role, label, x, y in els:
            out.append("[%d] %s \"%s\" @%d,%d" % (ref, role, label, x, y))
        for l in lines:
            out.append('ocr "%s" @%d,%d' % (_clean(l["text"]), l["x"], l["y"]))
        return "\n".join(out)

    # ---------------- actions ----------------
    def _launch(self, app):
        # 统一用 monkey 拉 LAUNCHER：`am start -n .../welcome.Welcome` 在其他 App 置顶时会
        # 报 "intent has been delivered to currently running top-most instance" 而不切回来（12-25 实测）
        self.ph.sh("monkey -p %s -c android.intent.category.LAUNCHER 1" % app)

    def call(self, name, args=None):
        args = args or {}
        settle = float(args.get("settle_ms") or 0) / 1000.0
        if name == "phone_connect":
            return "connected (adb main screen %s) | task: %s" % (self.ph.serial, args.get("task", ""))
        if name == "phone_handoff":
            return "handoff: adb 主屏模式无 handoff，忽略"
        if name == "phone_release":
            return "released (%s)" % args.get("outcome", "")
        if name == "phone_observe":
            return self.observe()
        if name == "phone_tap":
            if args.get("ref") is not None:
                info = self.refs.get(int(args["ref"]))
                if info is None:
                    raise RuntimeError("unknown ref %s" % args["ref"])
                x, y = self._box_point(info["x"], info["y"], info.get("box"))
            else:
                x0, y0 = int(args["x"]), int(args["y"])
                x, y = self._box_point(x0, y0, self._box_at(x0, y0))
            self.ph.tap(x, y, jitter=0)
            time.sleep(max(0.28, settle * random.uniform(0.85, 1.55)) + random.uniform(0.03, 0.18))
            return "tapped @%d,%d" % (x, y)
        if name in ("phone_swipe", "phone_drag"):
            f, t = args["from"], args["to"]
            dur = max(120, int(args.get("duration_ms") or 400))
            via = [(p["x"], p["y"]) for p in (args.get("via") or [])]
            pts = [(f["x"], f["y"])] + via + [(t["x"], t["y"])]
            ok = False
            if name == "phone_drag" or via:
                try:
                    ok = self.ph.drag(pts, dur=dur)
                except Exception:
                    ok = False
            if not ok:
                self.ph.swipe(f["x"], f["y"], t["x"], t["y"], dur=dur)
            time.sleep(min(0.9, max(0.15, settle / 1000.0)) * random.uniform(0.7, 1.6))
            return "%s %d,%d -> %d,%d %dms (%s)" % (name, f["x"], f["y"], t["x"], t["y"], dur,
                                                    "motionevent" if ok else "swipe-fallback")
        if name == "phone_key":
            k = args.get("key", "back")
            time.sleep(random.uniform(0.12, 0.55))
            self.ph.key(k)
            time.sleep(max(0.28, settle * random.uniform(0.8, 1.6)) + random.uniform(0.02, 0.16))
            return "key %s" % k
        if name == "phone_launch":
            self._launch(args.get("app", "com.taobao.taobao"))
            time.sleep(random.uniform(0.45, 0.95))
            return "launched %s" % args.get("app", "")
        return "unsupported: " + name
