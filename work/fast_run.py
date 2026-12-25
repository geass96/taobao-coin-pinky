# -*- coding: utf-8 -*-
"""fast_run.py — optimized single-process 淘金币 task runner (Pinky MCP). NEVER orders.

Design (2026-12-22 v5):
  * one Pinky session for the whole batch (connect once, optional auto-handoff)
  * rows come from the accessibility TREE first (card label has 标题(x/y), 副标题, +奖励;
    right button has ref/coords) -> tap by ref, OCR is only a fallback
  * landing pages are polled for 「任务已完成」 instead of fixed sleeps
  * priority = reward / estimated seconds
  * zero-delta blacklist (2 strikes) + per-task attempt cap
  * blank background display vs real cross-app distinguished
  * FORBIDDEN_TITLE / FORBIDDEN_SUB: never taps 下单/购买/充值/支付 tasks
  * v5 效率: 点击后余额零成本短路 / 0 增量宽限按任务类分级(延迟类 4s, 其余 1.2s) /
    handle_list 更短轮询 / 少空转 / 跨 App 去 dwell
  * v5 风控: 重尾 think、滑动时长随距离变化、--risk=fast|normal|slow 节奏档位、
    登录页检测(停批)、验证码命中即降速+连续命中写冷却文件(跨进程 fast_run_cooldown.json)、
    游戏类/人工类分离(--games / --manual)
Usage:
  python fast_run.py --dry [--only=substr]
  python fast_run.py [--max=N] [--minutes=N] [--risk=fast|normal|slow] [--games] [--manual]
                     [--allow-cautious] [--only=substr] [--log=file.jsonl] [--cooldown=SEC]
"""
import json, math, os, random, re, subprocess, sys, time
from pinky_coin import Coin, parse
from ocr_rows import ocr_lines, balance
from runner import screen_line, APPS

DEVICE = os.environ.get("PINKY_DEVICE", "")   # 手机设备 id；留空由 Pinky 选唯一在线设备（adb 方案自动探测）
ADB = os.environ.get("ADB_EXE", os.environ.get("PINKY_ADB", r"D:\Pinky\adb.exe"))   # 仅用于 am start 拉回淘宝主页（BACK 关不掉的页面）
TAOBAO_HOME = "com.taobao.taobao/com.taobao.tao.welcome.Welcome"
TASK = "完成淘金币每日任务（不下单）"
TAP_SETTLE = 400
KEY_SETTLE = 400
SWIPE_SETTLE = 400
DWELL_OTHER = 7.0
SEARCH_DWELL = None   # 搜一搜停留秒数（None=按行内要求/页面提示自动；--search-dwell=SEC 强制）
GAME_DWELL = 5.0      # 小游戏落地页（合成订单→火爆连连消）只需停留浏览约 5s
GAME_LANDING = ("火爆连连消", "立即去合成", "合成4级红包")   # 小游戏落地页特征词（不点任何弹窗按钮）
EXT_MAX = 1           # 列表/网格落地连续 2 次 0 增量时，允许“更长停留/滑动”扩展重试的次数（之后才拉黑）

# ---- 风险/节奏档位（2026-12-22 v5，--risk=fast|normal|slow 覆盖）----
RISK = "normal"
RISK_PACE = {"fast": (1.6, 2.8), "normal": (2.5, 4.8), "slow": (4.0, 7.5)}
CAPTCHA_COOLDOWN_SEC = 900      # 连续命中滑块达 STOP_AFTER_CAPTCHA 后写冷却文件（秒）
STOP_AFTER_CAPTCHA = 2          # 单批连续命中滑块达此数 -> 停批 + 写冷却，跨进程生效

FORBIDDEN_TITLE = ["下单", "购买", "买限时", "充值", "充话费", "支付订单", "去支付", "确认支付",
                   "付款", "领券购买", "立即购买", "立即抢购", "抢购", "去结算", "结算", "免单购买"]
FORBIDDEN_SUB = ["下单得", "购买得", "充值", "买限时", "支付订单", "去支付", "确认支付", "付款", "去结算"]
# 主人 2026-12-25 确认的豁免：标题虽带禁词/游戏词，但实际只是“浏览5秒”的推广页/小游戏页
SAFE_BROWSE = ("充话费0元起",)        # 充话费0元起！= 逛一逛 5 秒推广页，不是充值（仅当副标题/动作无禁词时放行）
SAFE_GAMES = ("玩一玩修仙小游戏", "玩三国冰河时代游戏")    # 进入小游戏页停留约 5s 即完成（副标题含「玩5秒」的同类游戏也放行）


def is_safe_game(r):
    t = (r.get("title") or "") + " " + (r.get("sub") or "")
    return any(w in t for w in SAFE_GAMES) or "玩5秒" in t
# 2026-12-24 实测：「合成订单」落地是普通小游戏浏览任务（火爆连连消，停留 ~5s 即完成 +40；游戏里的
# 「立即去合成」弹窗是其自己的推广，不用点也不要点），不是下单类 -> 已从 CAUTIOUS 移除，当普通浏览任务处理。
CAUTIOUS = []
# 游戏类：默认跳过；--games 或 --manual 放开（半自动、不稳，见知识卡）
GAMES = ["游戏", "玩一玩", "玩趣味游戏"]
# 人工类：AI试穿/趣味课堂无法全自动，--manual 仅调试放开
# 2026-12-24：语音搜索已改自动流程（handle_voice：点第一个示例词→结果页停 ~10s→BACK，不需要真说话）；
# 若页面改版导致示例词定位失败会返回 voice-noop（不拉黑），可把 "语音搜索" 加回 MANUAL 退回手动。
MANUAL = ["AI试穿", "AI 试穿", "试穿", "趣味课堂"]
DONE_WORDS = ("已完成", "已领取", "已领完")
ACT_WORDS = ("去完成", "去逛逛", "逛一逛", "立即领", "去领币", "领取奖励", "立即领取", "去领取", "去领", "去看看", "已完成", "已领取", "已领完")
BTN_OK = ("去完成", "去逛逛", "逛一逛", "立即领", "去领币", "领取奖励", "立即领取", "去领取", "去领", "去看看", "领888")
ALIPAY_WORDS = ("蚂蚁", "支付宝", "芝麻", "金豆", "百县")
DONE_TXT = ("任务已完成", "领取成功")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def norm(s):
    return s.replace(" ", "").replace("\u3000", "").replace("（", "(").replace("）", ")").replace("／", "/").strip()


def observe(c, ocr=True):
    return c.call("phone_observe", {"ocr": ocr} if ocr else {})


# ---------------- human-like layer (anti-风控) ----------------
# 社区经验(LiarrDev/taobao-browse-tasks, czl0325/coin11-tb #76)：固定坐标/直线/匀速
# 的 input swipe 最易被风控聚类。故所有点击前加随机"思考"、落点抖动，滑动改贝塞尔弧
# 线+起终点抖动+变速，节奏全部随机化。
JITTER_PX = 6          # 点击落点抖动像素
SWIPE_JITTER = 12      # 滑动起终点抖动像素
HUMAN_CURVE = True     # 滑动是否走贝塞尔弧线(phone_drag)，失败自动回退 phone_swipe


def rnd(lo, hi):
    return random.uniform(lo, hi)


def jit(v, px=JITTER_PX):
    return int(v) + random.randint(-px, px)


def think():
    """点击前的随机"思考"延迟：重尾分布（多数很短，偶尔明显停顿），比均匀分布更像人。"""
    if random.random() < 0.12:
        time.sleep(rnd(0.8, 2.0))
    else:
        time.sleep(rnd(0.12, 0.45))


def _bez(p0, p1, p2, t):
    return ((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0],
            (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1])


def human_swipe(c, x1, y1, x2, y2, intent="滚动", settle=SWIPE_SETTLE):
    """拟人化滑动：起终点抖动 + 贝塞尔弧线 + 时长随距离变化 + 变速。优先 phone_drag，异常回退 phone_swipe。"""
    x1, y1 = jit(x1, SWIPE_JITTER), jit(y1, SWIPE_JITTER)
    x2, y2 = jit(x2, SWIPE_JITTER), jit(y2, SWIPE_JITTER)
    time.sleep(rnd(0.15, 0.55))
    dist = math.hypot(x2 - x1, y2 - y1)
    # 时长随滑动距离变化（人类滑得越远越久），并加随机
    dur = int(min(1200, max(220, dist * rnd(0.5, 0.95) + rnd(60, 170))))
    if HUMAN_CURVE:
        mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        dx, dy = x2 - x1, y2 - y1
        n = math.hypot(-dy, dx) or 1.0
        off = rnd(-55, 55)                       # 控制点垂直偏移，形成轻微弧线
        cx, cy = mx + (-dy) / n * off, my + dx / n * off
        p0, p1, p2 = (x1, y1), (cx, cy), (x2, y2)
        # 弧线控制点数量/位置随机（1–3 个 via 点），让每次滑动路径都不同
        nt = random.choice((1, 2, 2, 3))
        ts = sorted(rnd(0.15, 0.4) + (0.72 - 0.28) * i / max(1, nt - 1) * rnd(0.85, 1.0) for i in range(nt)) if nt > 1 else [rnd(0.3, 0.68)]
        via = [{"x": int(a), "y": int(b)} for a, b in (_bez(p0, p1, p2, t) for t in ts)]
        try:
            c.call("phone_drag", {"from": {"x": x1, "y": y1}, "to": {"x": x2, "y": y2},
                                  "via": via, "duration_ms": dur, "intent": intent, "settle_ms": settle})
            time.sleep(rnd(0.2, 0.6))
            return
        except Exception as e:
            log("   human_swipe drag failed -> fallback swipe:", str(e)[:80])
    c.call("phone_swipe", {"from": {"x": x1, "y": y1}, "to": {"x": x2, "y": y2},
                           "duration_ms": dur, "intent": intent, "settle_ms": settle})
    time.sleep(rnd(0.2, 0.6))


def browse_swipe_details(c):
    """详情页里的拟人浏览动作：多数上滑翻看，偶尔回滑/短滑，距离时长随机（不固定同一条轨迹）。"""
    kind = random.random()
    if kind < 0.18:
        human_swipe(c, rnd(560, 660), rnd(1120, 1320), rnd(540, 660), rnd(1680, 1880), "详情页回看滑动")
    elif kind < 0.34:
        human_swipe(c, rnd(560, 660), rnd(1780, 1920), rnd(540, 660), rnd(1400, 1540), "详情页轻滑")
    else:
        human_swipe(c, rnd(540, 680), rnd(1720, 1920), rnd(520, 680), rnd(1040, 1300), "详情页浏览滑动")


def tapxy(c, x, y, intent, do_jitter=True):
    think()
    xx, yy = (jit(x), jit(y)) if do_jitter else (int(x), int(y))
    return c.call("phone_tap", {"x": xx, "y": yy, "intent": intent, "settle_ms": TAP_SETTLE})


def tap_ref(c, ref, intent):
    think()
    return c.call("phone_tap", {"ref": ref, "intent": intent, "settle_ms": TAP_SETTLE})


def back(c, intent="返回淘金币任务面板"):
    return c.call("phone_key", {"key": "back", "intent": intent, "settle_ms": KEY_SETTLE})


def in_taobao(t):
    # 精确匹配主淘宝包名：「淘宝特价版 (com.taobao.litetao)」也含 "app: 淘宝"，不能算
    return "app: 淘宝 (com.taobao.taobao)" in screen_line(t)


def blank(t):
    sl = screen_line(t)
    return bool(sl) and "app:" not in sl


def find_el(t, pred):
    for e in parse(t):
        if pred(e):
            return e
    return None


def allocr(t):
    return "".join(norm(l["text"]) for l in ocr_lines(t))


def btn_labels(t):
    return [e["label"].strip('"') for e in parse(t) if e["role"] == "button"]


def poll_until(c, pred, timeout, interval=0.15):
    t = observe(c)
    end = time.time() + timeout
    while not pred(t) and time.time() < end:
        time.sleep(interval)
        t = observe(c)
    return t


def poll_observe(c, wait):
    time.sleep(max(0.0, wait - 0.3))
    return observe(c)


# ---------------- sheet state ----------------

def sheet_open(t):
    for l in ocr_lines(t):
        n = norm(l["text"])
        if "今日速赚" in n or "更多金币等你赚" in n:
            return True
    for e in parse(t):
        lab = e["label"]
        if "今日速赚" in lab or "更多金币等你赚" in lab:
            return True
    return False


def collapsed(t):
    if any(e["role"] == "button" and "更多金币" in e["label"] and "展开" in e["label"] for e in parse(t)):
        return True
    for l in ocr_lines(t):
        n = norm(l["text"])
        if n.startswith("展开") and l["y"] > 2200:
            return True
    return False


# ---------------- row parsing ----------------

def _is_img(p):
    return p.startswith("O1CN") or p.lower().endswith((".jpg", ".png", ".webp")) or p.startswith("http")


def tree_rows(t):
    """Task rows from the accessibility tree: card button with 标题(x/y) + right action button."""
    els = parse(t)
    cards = [e for e in els if e["role"] == "button" and e["x"] < 900 and 300 < e["y"] < 2660
             and re.search(r'\(\d+/\d+\)', e["label"])]
    acts = [e for e in els if e["role"] == "button" and e["x"] > 950 and 300 < e["y"] < 2680
            and e["label"].strip('"') in ACT_WORDS]
    out = []
    for c in cards:
        parts = [p.strip() for p in c["label"].strip('"').split(",")]
        ti = next((i for i, p in enumerate(parts) if re.search(r'\(\d+/\d+\)', p)), None)
        if ti is None:
            continue
        title = norm(parts[ti])
        m = re.search(r'\((\d+)/(\d+)\)', title)
        if not m:
            continue
        cur, tot = int(m.group(1)), int(m.group(2))
        sub = ""
        for p in parts[ti + 1:]:
            if _is_img(p) or p.startswith("+") or p.startswith("http"):
                continue
            sub = p
            break
        reward = None
        for p in parts:
            mm = re.match(r'^\+\s*(\d+)', p.strip())
            if mm:
                reward = int(mm.group(1))
                break
        if not acts:
            continue
        a = min(acts, key=lambda e: abs(e["y"] - c["y"]))
        if abs(a["y"] - c["y"]) > 15:
            continue
        out.append(dict(title=title, sub=sub, act=a["label"].strip('"'), x=a["x"], y=a["y"], ref=a["ref"],
                        card_ref=c["ref"], cur=cur, tot=tot, need=None, reward=reward, src="tree"))
    out.sort(key=lambda r: r["y"])
    return out


def rows_from_ocr(t):
    ls = ocr_lines(t)
    ACTSET = set(ACT_WORDS) | {"去签到"}
    def clean(s):
        return norm(s).replace("（", "(").replace("）", ")").replace("／", "/")

    rights = []
    for l in ls:
        n = clean(l["text"])
        if l["x"] >= 900 and 450 < l["y"] < 2670 and n in ACTSET:
            rights.append(dict(text=n, x=l["x"], y=l["y"]))
    out = []
    for l in ls:
        if l["x"] >= 820 or not (420 < l["y"] < 2660):
            continue
        n = clean(l["text"])
        m = re.search(r'\(\s*(\d+)\s*/\s*(\d+)\s*\)', n)
        if m:
            cur, tot = int(m.group(1)), int(m.group(2))
        elif re.search(r'\+\s*\d+', n) and len(n) <= 30 and not re.search(r'下单|购买|充值|支付|领红包|最高|额外|累计|已得', n):
            cur, tot = 0, 1
        else:
            continue
        sub = ""
        for l2 in ls:
            dy = l2["y"] - l["y"]
            if 20 <= dy <= 120 and l2["x"] < 800:
                n2 = clean(l2["text"])
                if re.search(r'\(\s*\d+\s*/\s*\d+\s*\)', n2) or n2 in ACTSET or n2.startswith("注："):
                    continue
                sub = l2["text"].strip()
                break
        act = None
        for b in rights:
            dy = b["y"] - l["y"]
            if -25 <= dy <= 100 and (act is None or abs(dy - 34) < abs((act["y"] - l["y"]) - 34)):
                act = b
        if act is None:
            continue
        out.append(dict(title=n, sub=sub, act=act["text"], x=act["x"], y=act["y"], ref=None, card_ref=None,
                        cur=cur, tot=tot, need=None, reward=None, src="ocr"))
    out.sort(key=lambda r: r["y"])
    return out


def tree_labels(t):
    return [e["label"].strip('"') for e in parse(t) if e["role"] == "button"]


def base_title(title):
    # 去掉括号进度，并归一化竖线变体（| ｜ 丨），避免同一任务因分隔符不同被重复计入
    s = re.sub(r'[（(].*?[）)]', '', title)
    s = re.sub(r'[|｜丨]', '|', s)
    return norm(s)


def _need_from_text(txt):
    txt = norm(txt)
    m = re.search(r'(?:浏览|玩)\s*(\d+)\s*[S秒]', txt) or re.search(r'(\d+)秒可领', txt)
    if m and int(m.group(1)) > 0:
        return int(m.group(1))
    return None


def enrich_need(r, labels):
    n = _need_from_text(r["title"] + " " + r["sub"])
    if n:
        r["need"] = n
        return r
    base = base_title(r["title"])
    for lab in labels:
        nl = norm(lab)
        if base and nl.startswith(base):
            n = _need_from_text(nl)
            if n:
                r["need"] = n
                return r
    if "need" not in r:
        r["need"] = None
    return r


# ---------------- 卡片式布局（「今日速赚」紧凑卡，2026-12-23 v8）----------------
# 傍晚奖励快拿完时，任务面板会塌缩成“今日速赚”紧凑卡片：每张任务是 OCR 图卡，
# 元素树里没有 button（整张卡是点击区，右侧只有 +NN 奖励徽标）。tree_rows/rows_from_ocr
# 都要求右侧有“去完成/去逛逛”按钮，故会全部漏掉。此处按 OCR 标题识别已知浏览类卡，
# 点击坐标用卡片中心(x=500, y=标题y+15)，副标题“浏览X秒”判 feed，逛清单判 list。
CARD_BROWSE = ("发现精选好物", "好物沉浸看", "看看#", "拍立淘", "逛好店",
               "神奇海洋", "芭芭农场", "省钱卡", "逛清单", "超级冰雪季", "签到领红包", "看视频逛")


def card_rows(t):
    ls = ocr_lines(t)
    out = []
    seen = set()
    for l in ls:
        txt = l["text"]
        if l["x"] > 820 or not (560 < l["y"] < 2150):
            continue
        if not any(w in txt for w in CARD_BROWSE):
            continue
        if any(w in txt for w in FORBIDDEN_TITLE):
            continue
        m = re.search(r'[（(]\s*(\d+)\s*/\s*(\d+)\s*[）)]', txt)
        cur, tot = (int(m.group(1)), int(m.group(2))) if m else (0, 1)
        if tot and cur >= tot:
            continue
        sub = ""
        for l2 in ls:
            if l2 is l or l2["x"] >= 800:
                continue
            if 18 <= l2["y"] - l["y"] <= 100:
                n2 = l2["text"]
                if re.search(r'[（(]\s*\d+\s*/\s*\d+\s*[）)]', n2) or any(w in n2 for w in CARD_BROWSE):
                    continue
                sub = n2
                break
        need = _need_from_text(sub + " " + txt)
        reward, best = None, 999
        for l3 in ls:
            if l3["x"] < 950 or abs(l3["y"] - l["y"]) > 120:
                continue
            mm = re.match(r'\+\s*(\d+)', l3["text"].strip())
            if mm and abs(l3["y"] - l["y"]) < best:
                best = abs(l3["y"] - l["y"])
                reward = int(mm.group(1))
        if not (m or need or reward is not None):
            continue
        b = base_title(txt)
        if b in seen:
            continue
        seen.add(b)
        out.append(dict(title=txt, sub=sub, act="去逛逛", x=500, y=l["y"] + 15, ref=None,
                        card_ref=None, cur=cur, tot=tot, need=need, reward=reward, src="card"))
    out.sort(key=lambda r: r["y"])
    return out


def read_rows(t):
    labels = tree_labels(t)
    rows = tree_rows(t)
    orows = rows_from_ocr(t)
    if not rows:
        rows = orows
    else:
        seen = set(base_title(r["title"]) for r in rows)
        for r in orows:
            b = base_title(r["title"])
            if b and b not in seen:
                rows.append(r)
                seen.add(b)
    # 合并卡片式布局（「今日速赚」紧凑卡：任务卡是 OCR 图卡、树里无 button）
    crows = card_rows(t)
    if crows:
        seen = set(base_title(r["title"]) for r in rows)
        for r in crows:
            b = base_title(r["title"])
            if b and b not in seen:
                rows.append(r)
                seen.add(b)
    rows = [enrich_need(r, labels) for r in rows]
    rows.sort(key=lambda r: r["y"])
    return rows


# ---------------- 深扫枚举（v7，2026-12-23）----------------
# 目的：批次开始时把任务面板“折叠线以下”的任务也枚举出来。v6 展开后只要当屏能读出行就不再下滑，
# 于是当可见的“7 段轮换浏览池”持续供给候选时，循环永远不会下滑，会漏掉下方的跨 App / 拍立淘等高收益任务。
# 深扫只在“首屏已像长列表”时执行（或 --deep-scan 强制），避免短面板白付一次滑动+弹层收起重开的冤枉时间。

def scan_inventory(c, t, max_screens=3):
    """向下逐屏枚举任务面板所有行，按 base_title 去重。返回 (回到顶部的 observe, inv: dict key->row)。"""
    inv = {}

    def merge(rs):
        new = 0
        for r in rs:
            k = key_of(r)
            if k not in inv:
                inv[k] = r
                new += 1
            elif (r["act"] not in DONE_WORDS and not r["act"].startswith("已")) and \
                    (inv[k]["act"] in DONE_WORDS or inv[k]["act"].startswith("已")):
                inv[k] = r   # 优先保留“可操作”的快照
        return new

    merge(read_rows(t))
    screens = 0
    for _ in range(max_screens):
        human_swipe(c, 600, 2200, 600, 1050, "深扫任务列表")
        time.sleep(0.4)
        t = observe(c)
        if not sheet_open(t):
            log("   scan: sheet collapsed -> reopen & stop")
            t = open_panel(c, t)
            break
        rs = read_rows(t)
        screens += 1
        if not rs or merge(rs) == 0:
            break   # 本屏无新任务 -> 到底
    # 回到顶部（复用既有“回到任务列表顶部”的 3 次下滑）
    for _ in range(3):
        human_swipe(c, 600, 1200, 600, 2150, "回到任务列表顶部")
        time.sleep(0.22)
    t = observe(c)
    if not sheet_open(t):
        t = open_panel(c)
    log("   scan: %d screen(s), %d unique task(s)" % (screens, len(inv)))
    return t, inv


def _row_actionable(r, blacklist, attempts, only, manual, games, allow_cautious):
    if r["act"] in DONE_WORDS or r["act"].startswith("已"):
        return False
    if r["tot"] and r["cur"] >= r["tot"]:
        return False
    if is_forbidden(r):
        return False
    if is_skip_manual(r, manual, games):
        return False
    if not allow_cautious and any(w in r["title"] for w in CAUTIOUS):
        return False
    k = key_of(r)
    if k in blacklist:
        return False
    cap = max(3, r["tot"] + 1) if r["tot"] > 1 else 3
    if attempts.get(k, [0, 0])[0] >= cap:
        return False
    if only and only not in r["title"]:
        return False
    return True


def pick_offview_nudge(inv, view_rows, blacklist, attempts, only, manual, games, allow_cautious):
    """从深扫清单里找“金币/秒明显更高、但当前不在视野内”的可操作任务 key（>25% 才值得多滑）。"""
    view_keys = set(key_of(r) for r in view_rows)
    view_scores = [reward_of(r) / estimate_secs(r) for r in view_rows
                   if _row_actionable(r, blacklist, attempts, only, manual, games, allow_cautious)]
    best_view = max(view_scores) if view_scores else 0.0
    off = [r for r in inv.values()
           if _row_actionable(r, blacklist, attempts, only, manual, games, allow_cautious)
           and key_of(r) not in view_keys]
    if not off:
        return None
    off.sort(key=lambda r: -(reward_of(r) / estimate_secs(r)))
    top = off[0]
    top_score = reward_of(top) / estimate_secs(top)
    if best_view == 0.0 or top_score > best_view * 1.25:
        return key_of(top)
    return None


def bring_into_view(c, t, key, max_screens=4):
    """在当前面板向下滚动查找指定 key 的任务行；找到返回 (t, fresh_row)，否则 (t, None)。"""
    def find(rows):
        return next((r for r in rows if key_of(r) == key
                     and r["act"] not in DONE_WORDS and not r["act"].startswith("已")), None)

    hit = find(read_rows(t))
    if hit:
        return t, hit
    for _ in range(max_screens):
        human_swipe(c, 600, 2200, 600, 1050, "查找目标任务")
        time.sleep(0.4)
        t = observe(c)
        if not sheet_open(t):
            t = open_panel(c, t)
            if not sheet_open(t):
                return t, None
        hit = find(read_rows(t))
        if hit:
            return t, hit
    return t, None


# ---------------- safety filters ----------------

def _mask(s):
    # 「去支付宝农场」不是「去支付」：先屏蔽 支付宝 再查禁词
    return s.replace("支付宝", "ALIPAY")


def is_forbidden(r):
    title = _mask(r["title"])
    sub = _mask(norm(r["sub"]))
    act = _mask(r["act"])
    if any(w in title for w in SAFE_BROWSE) and not any(w in sub for w in FORBIDDEN_SUB) \
            and not any(w in act for w in FORBIDDEN_TITLE):
        return False
    if any(w in title for w in FORBIDDEN_TITLE):
        return True
    if any(w in act for w in FORBIDDEN_TITLE):
        return True
    if any(w in sub for w in FORBIDDEN_SUB):
        return True
    return False


def reward_of(r):
    if r.get("reward"):
        return r["reward"]
    for src in (r["sub"], r["title"]):
        m = re.search(r'\+\s*(\d+)', norm(src))
        if m:
            v = int(m.group(1))
            return v if 0 < v <= 200 else 30
    return 30


def estimate_secs(r):
    title = r["title"]
    if "逛清单" in title:
        return 30
    if "搜一搜" in title:
        # 搜一搜真实耗时 = 25s 浏览硬计时 + ~13s 导航(点热词→点商品→3×back) ≈ 38s。
        # 之前按 need+6≈21s 估，被严重低估 → 排序错误地偏爱搜一搜，挤掉了更快的 feed 任务。
        return int(SEARCH_DWELL + 13) if SEARCH_DWELL else 40
    if any(w in title for w in ALIPAY_WORDS):
        return 12
    if r.get("need"):
        return r["need"] + 6
    if "浏览" in r["sub"] or "答题" in r["sub"] or "游戏" in r["sub"]:
        return 16
    return 10


def key_of(r):
    return base_title(r["title"])


# ---------------- persistent blacklist ----------------
BL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fast_run_blacklist.json")
COOLDOWN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fast_run_cooldown.json")


def load_blacklist():
    """按天持久化黑名单：{date: [key, ...]}；仅加载今天的条目。"""
    today = time.strftime("%Y-%m-%d")
    try:
        with open(BL_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return set()
    keys = data.get(today, []) if isinstance(data, dict) else []
    return set(keys)


def save_blacklist(bl):
    today = time.strftime("%Y-%m-%d")
    try:
        with open(BL_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    # 只保留今天，避免文件膨胀
    data = {today: sorted(set(bl))}
    try:
        with open(BL_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=0)
    except Exception:
        pass


# ---------------- 风控冷却（跨进程持久化） ----------------

def load_cooldown_until():
    """返回冷却截止时间戳（epoch 秒）；无/过期返回 0。"""
    try:
        with open(COOLDOWN_FILE, encoding="utf-8") as f:
            return float(json.load(f).get("until", 0))
    except Exception:
        return 0.0


def set_cooldown(seconds, reason=""):
    try:
        with open(COOLDOWN_FILE, "w", encoding="utf-8") as f:
            json.dump({"until": time.time() + seconds,
                       "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "reason": reason}, f, ensure_ascii=False)
    except Exception:
        pass


def clear_cooldown():
    try:
        os.remove(COOLDOWN_FILE)
    except Exception:
        pass


# ---------------- navigation ----------------

def tap_expand(c, t):
    e = find_el(t, lambda e: e["role"] == "button" and "更多金币" in e["label"] and "展开" in e["label"])
    if e:
        tap_ref(c, e["ref"], "展开任务列表")
        return
    z = next((l for l in ocr_lines(t) if norm(l["text"]).startswith("展开")), None)
    if z:
        tapxy(c, z["x"], z["y"], "展开任务列表")
    else:
        tapxy(c, 1047, 2625, "展开任务列表")


def open_panel(c, t=None):
    """Bring the 淘金币 sheet to a state with readable rows. Returns latest observe text."""
    if t is None:
        t = observe(c)
    other_streak = 0
    top_swipes = 0
    for _ in range(16):
        if not in_taobao(t):
            other_streak += 1
            log("   open_panel: %s -> launch taobao (streak %d)" % (
                "blank" if blank(t) or not screen_line(t) else "other app", other_streak))
            # 连续拉不起淘宝（如停在 天猫/闲鱼 的深层 Activity）：先回桌面再启动，避免空转
            if other_streak >= 2:
                try:
                    c.call("phone_key", {"key": "home", "intent": "回到桌面后重开淘宝", "settle_ms": 400})
                    time.sleep(0.5)
                except Exception as e:
                    log("   open_panel: home key failed:", str(e)[:80])
            c.call("phone_launch", {"app": "com.taobao.taobao"})
            t = poll_until(c, lambda x: in_taobao(x) and parse(x), 7.0)
            continue
        other_streak = 0
        if not parse(t) and not ocr_lines(t):
            # 淘宝进程在但页面空白（加载中/异常）：等一会，仍空则重拉
            log("   open_panel: taobao page empty -> wait")
            t = poll_until(c, lambda x: parse(x) or ocr_lines(x), 2.0)
            if not parse(t) and not ocr_lines(t):
                c.call("phone_launch", {"app": "com.taobao.taobao"})
                t = poll_until(c, lambda x: parse(x) or ocr_lines(x), 5.0)
            continue
        if sheet_open(t):
            if collapsed(t):
                log("   open_panel: expand")
                tap_expand(c, t)
                t = poll_until(c, lambda x: sheet_open(x) and not collapsed(x), 3.0)
                # 展开后若是树已能读出行，就不再多滑一屏（省 ~5s）；读不到再滑
                time.sleep(0.35)
                t = observe(c)
                if sheet_open(t) and read_rows(t):
                    continue
                human_swipe(c, 600, 2200, 600, 1000, "滚动任务列表")
                time.sleep(0.4)
                t = observe(c)
                continue
            if read_rows(t):
                return t
            log("   open_panel: sheet open but no rows -> nudge")
            for _ in range(2):
                human_swipe(c, 600, 1300, 600, 1750, "露出任务标题")
                time.sleep(0.3)
            t = observe(c)
            if sheet_open(t) and read_rows(t):
                return t
            human_swipe(c, 600, 2200, 600, 1000, "滚动任务列表")
            time.sleep(0.4)
            t = observe(c)
            if not sheet_open(t):
                continue
            if read_rows(t):
                return t
            for _ in range(3):
                human_swipe(c, 600, 1200, 600, 2150, "回到任务列表顶部")
                time.sleep(0.25)
            t = observe(c)
            if sheet_open(t) and read_rows(t):
                return t
            log("   open_panel: sheet empty -> close & reopen")
            back(c, "关闭空任务面板")
            t = poll_observe(c, 0.5)
            continue
        e = find_el(t, lambda e: e["role"] == "button" and e["label"].strip('"') == "赚更多金币")
        if e:
            log("   open_panel: tap 赚更多金币 @%d,%d" % (e["x"], e["y"]))
            tapxy(c, e["x"], e["y"], "打开金币任务面板")
            t = poll_until(c, lambda x: sheet_open(x) or find_el(x, lambda e: e["label"].strip('"') == "赚更多金币") is None, 2.5)
            continue
        e = find_el(t, lambda e: e["label"].strip('"') == "领淘金币")
        if e and not sheet_open(t):
            log("   open_panel: tap 领淘金币 @%d,%d ref=%s" % (e["x"], e["y"], e.get("ref")))
            if e.get("ref") and e["role"] == "button":
                tap_ref(c, e["ref"], "打开淘金币页面")
            else:
                tapxy(c, e["x"], e["y"], "打开淘金币页面")
            t = poll_until(c, lambda x: sheet_open(x) or find_el(x, lambda e: e["role"] == "button" and e["label"].strip('"') == "赚更多金币") is not None, 2.0)
            if sheet_open(t) or find_el(t, lambda e: e["role"] == "button" and e["label"].strip('"') == "赚更多金币"):
                continue
            cl = find_el(t, lambda e: e["role"] == "button" and e["label"].strip('"') in ("关闭按钮", "关闭") and 300 < e["y"] < 2400)
            if cl:
                log("   open_panel: tap had no effect -> close popup", cl["label"].strip('"'))
                tap_ref(c, cl["ref"], "关闭弹窗")
                t = poll_observe(c, 0.6)
                continue
            log("   open_panel: tap had no effect, back")
            back(c, "返回上一页")
            t = poll_observe(c, 0.6)
            continue
        cl = find_el(t, lambda e: e["role"] == "button" and e["label"].strip('"') in ("关闭按钮", "关闭") and 1300 < e["y"] < 2300)
        if cl:
            tap_ref(c, cl["ref"], "关闭弹窗")
            t = poll_observe(c, 0.6)
            continue
        home = find_el(t, lambda e: e["role"] == "button" and e["label"].strip('"') == "首页")
        if home:
            log("   open_panel: tap bottom 首页")
            tap_ref(c, home["ref"], "回到淘宝首页")
            t = poll_observe(c, 0.6)
            tb = find_el(t, lambda e: e["role"] == "tab" and "推荐" in e["label"])
            if tb and not find_el(t, lambda e: e["label"].strip('"') == "领淘金币"):
                log("   open_panel: tap tab 推荐")
                tap_ref(c, tb["ref"], "切到首页推荐")
                t = poll_observe(c, 0.7)
            # 首页 feed 可能已滚动过：下滑回顶部露出「领淘金币」
            for _ in range(4):
                if find_el(t, lambda e: e["label"].strip('"') == "领淘金币"):
                    break
                human_swipe(c, 600, 800, 600, 2200, "回到首页顶部")
                time.sleep(0.35)
                t = observe(c)
            continue
        # 首页 feed 被滚下去时「领淘金币」入口滚出屏幕、底部导航也可能认不出：先下拉几次回顶
        if top_swipes < 2 and in_taobao(t) and not sheet_open(t):
            top_swipes += 1
            log("   open_panel: entry not visible -> scroll home to top (%d)" % top_swipes)
            for _ in range(4):
                human_swipe(c, 600, 800, 600, 2200, "回到首页顶部")
                time.sleep(0.35)
                t = observe(c)
                if find_el(t, lambda e: e["label"].strip('"') in ("领淘金币", "赚更多金币", "首页")
                           or (e["role"] == "tab" and "推荐" in e["label"])):
                    break
            continue
        back(c, "返回淘金币页")
        t = poll_observe(c, 0.6)
    return t


def allow_dialogs(c, t):
    for _ in range(3):
        a = find_el(t, lambda e: e["role"] == "button" and e["label"].strip('"') in ("本次允许", "始终允许"))
        if a:
            log("   dialog ->", a["label"].strip('"'))
            tap_ref(c, a["ref"], "允许跳转App完成淘金币任务")
            t = poll_observe(c, 0.7)
            continue
        z = next((l for l in ocr_lines(t) if norm(l["text"]) in ("本次允许", "始终允许")), None)
        if z:
            log("   dialog(OCR) ->", norm(z["text"]))
            tapxy(c, z["x"], z["y"], "允许跳转App完成淘金币任务")
            t = poll_observe(c, 0.7)
            continue
        break
    return t


# ---------------- landing handlers ----------------

def need_from_screen(t, r=None, default=8):
    txt = allocr(t)
    for e in parse(t):
        if e["role"] == "button" and len(e["label"]) < 80:
            txt += norm(e["label"])
    n = _need_from_text(txt)
    if n:
        return n + 3
    if r and r.get("need"):
        return r["need"] + 3
    return default


def sleep_until(end):
    while True:
        left = end - time.time()
        if left <= 0:
            return
        time.sleep(min(0.4, left))


def list_counter(t):
    for e in parse(t):
        lab = e["label"].strip('"')
        if e["role"] == "text" and lab.isdigit() and e["y"] < 320 and e["x"] < 520:
            return int(lab)
    for l in ocr_lines(t):
        if l["y"] < 320:
            m = re.search(r'已得\s*(\d+)', l["text"])
            if m:
                return int(m.group(1))
    return None


def handle_list(c, r, ext=False):
    per = 30
    m = re.search(r'每\s*15\s*秒\s*(\d+)\s*金币', norm(r.get("title", "") + " " + r.get("sub", "")))
    if m:
        per = int(m.group(1))
    target = (r["tot"] * per) if r["tot"] else per * 2
    budget = 65 if ext else 45
    rounds = 24 if ext else 16
    log("   [list] target 已得>=%d%s" % (target, " (ext: 更长滑动)" if ext else ""))
    t0 = time.time()
    for i in range(rounds):
        human_swipe(c, 600, 2200, 600, 1000 if ext else 1200, "浏览购物清单")
        time.sleep(rnd(1.0, 1.6))
        t = observe(c, ocr=False)
        cnt = list_counter(t)
        if cnt is None:
            t = observe(c)   # 树里没有计数文本时补一次 OCR，读左上角「已得 N」
            cnt = list_counter(t)
        log("     scroll %d -> 已得 %s (%.0fs)" % (i + 1, cnt, time.time() - t0))
        if cnt is not None and cnt >= target:
            break
        if time.time() - t0 > budget:
            break


def feed_cards(t):
    return [e for e in parse(t) if e["role"] == "button" and ("¥" in e["label"] or "金币已抵" in e["label"])
            and len(e["label"]) > 15 and 400 < e["y"] < 2200]


def is_grid(t):
    """商品瀑布流/网格页：有「秒可领」文字，或元素树里有多张带 ¥/金币已抵 的商品卡。"""
    if sheet_open(t):
        return False
    if "秒可领" in allocr(t):
        return True
    return len(feed_cards(t)) >= 2


def is_game_landing(t, r=None):
    """小游戏落地页（如「合成订单」→ TMSActivity「火爆连连消」）：只停留浏览，不点游戏里的任何弹窗按钮。"""
    if sheet_open(t):
        return False
    ocr = allocr(t)
    if any(w in ocr for w in GAME_LANDING):
        return True
    if bool(r and "合成订单" in r.get("title", "") and "小游戏" in ocr):
        return True
    if r and is_safe_game(r) and not (is_done_page(t) or is_captcha(t)):
        # 小游戏（修仙/三国等）：全屏游戏页有时 OCR 只剩几个字，没法靠特征词；
        # 用排除法：没有待点的中间按钮、也不是淘宝主页/搜索/清单/商品/已完成页，就按游戏页处理
        btn = find_el(t, lambda e: e["role"] == "button" and e["label"].strip('"') in BTN_OK and e["y"] > 300)
        home_marks = ("推荐", "关注", "闪购", "我的淘宝", "购物车", "领淘金币", "首页", "88VIP", "视频", "消息",
                      "搜索宝贝", "历史搜索", "秒可领", "加入购物车", "立即购买", "购物清单", "浏览15秒得")
        if not btn and not any(k in ocr for k in home_marks):
            log("   [game] 小游戏落地页 OCR: %s" % [l["text"][:16] for l in ocr_lines(t)][:5])
            return True
    return False


def pull_taobao_home(c, r=None):
    """小游戏/深层页 BACK 关不掉：用 `am start -n com.taobao.taobao/com.taobao.tao.welcome.Welcome` 拉回淘宝主页；
    am start 失败或仍停在小游戏页时回退 phone_launch。"""
    ok = False
    try:
        pr = subprocess.run([ADB] + (["-s", DEVICE] if DEVICE else []) + ["shell", "am", "start", "-n", TAOBAO_HOME],
                            capture_output=True, text=True, timeout=10)
        out = ((pr.stdout or "") + " " + (pr.stderr or "")).strip().replace("\n", " ")
        ok = pr.returncode == 0 and "Error" not in out and "Exception" not in out and "does not exist" not in out
        log("   am start home: rc=%s ok=%s %s" % (pr.returncode, ok, out[:80]))
    except Exception as e:
        log("   am start home failed:", str(e)[:80])
    time.sleep(0.8)
    t = observe(c)
    if not ok or is_game_landing(t, r):
        log("   am start 未离开小游戏 -> phone_launch taobao")
        c.call("phone_launch", {"app": "com.taobao.taobao"})
        t = poll_until(c, in_taobao, 6.0)
    return t


def handle_feed(c, t, r, ext=False):
    need = max(need_from_screen(t, r, 10), (r.get("need") or 0) + 3)
    # 商品详情停留：2026-12-24 实测「发现精选好物」页提示 10s/15s 但脚本 dwell 10s 不够（加载耗时算在内），
    # 手动停 ~25–30s 才入账 -> dwell = max(15, need + 10)；ext 兜底再拉长。
    dwell = max(15, need + 10) + rnd(0, 3.5)
    if ext:
        dwell = max(28, dwell + 8) + rnd(0, 3.5)
    cards = feed_cards(t)
    on_grid = "秒可领" in allocr(t) or len(cards) >= 2
    if on_grid and cards:
        # 不固定点第 1 张卡：在前几张里随机选；落点由 AdbCoin 在卡片文字 bbox 内随机，降低「同坐标连点」特征
        card = random.choice(cards[:min(3, len(cards))])
        log("   [feed] grid cards=%d pick=%d need=%ss dwell=%.1fs tap @%d,%d%s" % (
            len(cards), cards.index(card), need, dwell, card["x"], card["y"], " (ext)" if ext else ""))
        time.sleep(rnd(1.3, 2.6))  # 随机等待页面渲染，避免过快点击被风控
        if card.get("ref"):
            tap_ref(c, card["ref"], "进入商品详情浏览")
        else:
            tapxy(c, card["x"], card["y"], "进入商品详情浏览")
        end = time.time() + dwell
        swiped, next_swipe = 0, time.time() + dwell * rnd(0.35, 0.5)
        while time.time() < end:
            if swiped < 2 and time.time() >= next_swipe:
                browse_swipe_details(c)
                swiped += 1
                next_swipe = time.time() + dwell * rnd(0.3, 0.45)
            time.sleep(rnd(0.45, 1.15))
            tt = observe(c)
            if is_captcha(tt):
                log("   [feed] 商品详情出现验证码 -> 不自动解，退出")
                back(c, "退出验证页")
                poll_observe(c, 0.5)
                return "captcha"
        back(c, "浏览完成返回")
        t = poll_observe(c, 0.5)
        # 回到网格页（任务面板未开）再返回任务面板
        if not sheet_open(t):
            if ext:
                log("   [feed/ext] 回网格页再滑动延长浏览")
                human_swipe(c, 600, 2000, 600, 1100, "延长商品网格浏览")
                time.sleep(rnd(1.2, 1.8))
                t = observe(c)
            if sheet_open(t):
                return "feed"
            back(c, "返回淘金币任务面板")
            t = poll_observe(c, 0.5)
        return "feed"
    else:
        log("   [feed] detail need=%ss dwell=%.1fs%s" % (need, dwell, " (ext)" if ext else ""))
        end = time.time() + dwell
        swiped, next_swipe = 0, time.time() + dwell * rnd(0.35, 0.5)
        while time.time() < end:
            if swiped < 2 and time.time() >= next_swipe:
                browse_swipe_details(c)
                swiped += 1
                next_swipe = time.time() + dwell * rnd(0.3, 0.45)
            time.sleep(rnd(0.45, 1.15))
            tt = observe(c)
            if is_captcha(tt):
                log("   [feed] 详情页出现验证码 -> 不自动解，退出")
                back(c, "退出验证页")
                poll_observe(c, 0.5)
                return "captcha"
        back(c, "浏览完成返回")
        t = poll_observe(c, 0.5)
        return "feed"


def _is_product(e):
    if e["role"] != "button" or len(e["label"]) < 20 or e["y"] < 500:
        return False
    lab = e["label"]
    return ("¥" in lab or "金币已抵" in lab or "官方立减" in lab or "热销爆款" in lab or "正品保证" in lab)


def _pick_product(t):
    """结果页商品：在可见商品卡里随机选（池子放宽到前 6 个，不再固定前 3）。"""
    ps = [e for e in parse(t) if _is_product(e)]
    pool = ps[:min(6, len(ps))]
    return random.choice(pool) if pool else None


HOT_WORDS = ("近一个月", "点击近一周", "行业新趋", "行业口碑", "成交近一周")


def _hot_words(t):
    """搜索发现页可见热搜词按钮列表（不止第一个，随机挑一个点）。"""
    return [e for e in parse(t) if e["role"] == "button" and any(k in e["label"] for k in HOT_WORDS)]


def handle_search(c, t, r):
    """搜一搜你心仪的宝贝：搜索发现页点热搜词 -> 结果页点商品 -> 停留~25s -> 回面板。"""
    # 等发现页就绪：轮询 hot(热搜词) 或 prod(商品) 出现，避免页面半加载时误判 noop
    hots = []
    prod = None
    end = time.time() + 8
    while True:
        hots = _hot_words(t)
        prod = _pick_product(t)
        if (hots and not prod) or prod or time.time() >= end:
            break
        time.sleep(0.5)
        t = observe(c)
    if hots and not prod:
        hot = random.choice(hots[:min(6, len(hots))])
        log("   [search] 点搜索发现热搜词:", hot["label"].strip('"')[:18])
        if hot.get("ref"):
            tap_ref(c, hot["ref"], "点击搜索发现热搜词")
        else:
            tapxy(c, hot["x"], hot["y"], "点击搜索发现热搜词")
        # 轮询结果页，等商品卡出现（最多 7s）
        end = time.time() + 7
        while time.time() < end:
            time.sleep(0.5)
            t = observe(c)
            prod = _pick_product(t)
            if prod:
                break
    if not prod:
        log("   [search] no product; give up")
        return "search-noop"
    log("   [search] 点商品浏览:", prod["label"].strip('"')[:18])
    if prod.get("ref"):
        tap_ref(c, prod["ref"], "浏览搜索结果商品")
    else:
        tapxy(c, prod["x"], prod["y"], "浏览搜索结果商品")
    # 停留：页面提示「浏览25秒可领」。实测 16.6s 零到账 -> 平台计时按 25s，不冒险压缩。
    if SEARCH_DWELL is not None:
        dwell = SEARCH_DWELL + rnd(0.3, 0.9)
    else:
        dwell = rnd(25.3, 25.9)
    log("   [search] dwell %.1fs" % dwell)
    end = time.time() + dwell
    swiped, next_swipe = 0, time.time() + dwell * rnd(0.4, 0.6)
    while time.time() < end:
        if swiped < 2 and time.time() >= next_swipe:
            browse_swipe_details(c)
            swiped += 1
            next_swipe = time.time() + dwell * rnd(0.3, 0.4)
        time.sleep(min(1.0, max(0.05, end - time.time())))
    for i in range(3):
        back(c, "返回任务面板")
        time.sleep(rnd(0.32, 0.75))
        t = observe(c)
        log("   [search] back %d sheet=%s" % (i + 1, sheet_open(t)))
        if sheet_open(t):
            break
    return "search"


# ---------------- 语音搜索（2026-12-24 自动流程）----------------
# 实测：VoiceEntryActivity → 点示例词（当时是「阿拉比卡咖啡豆」）→ SearchActivity 结果页 → 停 ~10s → BACK → +20，任务消失。
# 不需要真的说话；示例词会轮换，故已知词优先，其次元素树短按钮/文本，再退到 OCR 短词。定位失败返回 voice-noop（不拉黑）。

VOICE_HINTS = ("阿拉比卡咖啡豆", "咖啡豆")
VOICE_SKIP = ("取消", "返回", "关闭", "完成", "搜索", "按住", "松开", "说完了", "语音", "去完成", "去逛逛",
              "立即领", "允许", "跳过", "帮助", "反馈", "设置", "历史", "清空", "删除", "试试", "这样说",
              "你可以", "比如", "例如", "换一换", "更多", "说点", "我想")


def is_search_results(t):
    """搜索结果页（点示例词/热词后）：商品卡出现，或「综合/销量/筛选/价格」等结果页标志。"""
    if sheet_open(t):
        return False
    if find_el(t, _is_product):
        return True
    ocr = allocr(t)
    return any(w in ocr for w in ("综合", "销量", "筛选", "价格")) and not any(w in ocr for w in ("按住说话", "语音输入"))


def is_voice_page(t, r=None):
    """语音搜索落地页：页面有语音页特征词，或任务标题是「语音搜索」且不在结果页/商品页。"""
    if sheet_open(t):
        return False
    ocr = allocr(t) + " " + " ".join(btn_labels(t))
    if any(w in ocr for w in ("按住说话", "松开说话", "松开 说话", "语音输入", "说出你想", "语音搜索")):
        return True
    return bool(r and "语音搜索" in r.get("title", "")
                and not find_el(t, _is_product) and not is_search_results(t) and not is_grid(t))


def _voice_word(t):
    """找语音页的示例词：返回 (text, x, y, ref) 或 None。ref 非空优先按元素点。"""
    texts = [(l["text"].strip(), l["x"], l["y"], None) for l in ocr_lines(t)]
    texts += [(e["label"].strip('"'), e["x"], e["y"], e.get("ref")) for e in parse(t)
              if e["role"] in ("button", "text") and e.get("ref")]
    for w in VOICE_HINTS:
        for txt, x, y, ref in texts:
            if w in txt and 300 < y < 2400 and not any(s in txt for s in VOICE_SKIP):
                return txt, x, y, ref

    def good(txt):
        n = norm(txt)
        if not (2 <= len(n) <= 10) or re.search(r'\d|[a-zA-Z]{3,}|[？?。！!，,、：:]', n):
            return False
        if any(s in n for s in VOICE_SKIP) or any(w in n for w in CARD_BROWSE + tuple(FORBIDDEN_TITLE)):
            return False
        return True

    cand = [(txt, x, y, ref) for txt, x, y, ref in texts if 500 < y < 2350 and 60 < x < 900 and good(txt)]
    if not cand:
        return None
    # 优先元素的 y 靠上者；同 y 时元素树(ref)优先
    cand.sort(key=lambda c: (c[2], 0 if c[3] else 1, c[1]))
    return cand[0]


def handle_voice(c, t, r):
    """语音搜索得金币：进入语音页 -> 点第一个示例词 -> 结果页停 ~10s -> BACK（不需要真的说话）。"""
    word = None
    end = time.time() + 6
    while time.time() < end:
        word = _voice_word(t)
        if word or (not in_taobao(t)):
            break
        time.sleep(0.5)
        t = observe(c)
    if not word:
        log("   [voice] 未找到示例词（页面改版/OCR 不可靠）-> 跳过，不拉黑")
        return "voice-noop"
    txt, x, y, ref = word
    log("   [voice] 点示例词:", txt[:16])
    if ref:
        tap_ref(c, ref, "点击语音搜索示例词")
    else:
        tapxy(c, x, y, "点击语音搜索示例词")
    # 等结果页（SearchActivity）出现
    end = time.time() + 8
    t = observe(c)
    while time.time() < end and not is_search_results(t):
        time.sleep(0.5)
        t = observe(c)
    if not is_search_results(t):
        log("   [voice] 点示例词后未进入结果页 -> 返回，不拉黑")
        back(c, "返回淘金币任务面板")
        poll_observe(c, 0.5)
        return "voice-noop"
    dwell = rnd(10.3, 11.2)
    log("   [voice] 结果页 dwell %.1fs" % dwell)
    time.sleep(dwell)
    for i in range(3):
        back(c, "返回任务面板")
        time.sleep(rnd(0.32, 0.75))
        t = observe(c)
        log("   [voice] back %d sheet=%s" % (i + 1, sheet_open(t)))
        if sheet_open(t):
            break
    return "voice"


def is_captcha(t):
    """验证码/滑块页：绝不自动解，直接退出并提示人工过验证。"""
    labs = " ".join(btn_labels(t))
    ocr = allocr(t) + " " + labs
    keys = ("拖动滑块", "滑块验证", "请按住滑块", "向右滑动填充", "请完成以下验证",
            "安全验证", "拼图验证", "人机验证", "刷脸验证", "请完成验证", "滑动验证",
            "摇一摇")
    if any(k in ocr for k in keys):
        return True
    return ("滑块" in labs) and ("反馈" in labs or "验证" in ocr or "拖动" in ocr)


def is_login_page(t):
    """识别被风控踢下线后的登录页：命中即停批并请用户手动重登（既费时又是强风控信号）。"""
    if sheet_open(t):
        return False
    s = allocr(t) + " " + " ".join(btn_labels(t))
    strong = ("手机号登录", "一键登录", "密码登录", "短信验证码登录", "账号密码登录",
              "同意协议并登录", "请先登录", "登录/注册", "登录淘宝账号")
    if any(k in s for k in strong):
        return True
    if ("登录" in s and any(k in s for k in ("手机号", "验证码", "一键登录", "密码"))
            and not any(k in s for k in ("赚更多金币", "今日速赚", "淘金币", "任务已完成"))):
        return True
    return False


def is_delayed_credit(r, note):
    """该任务的到账可能延迟数秒（商品网格/清单/搜索/拍立淘等），下 0 增量判定时值得多等。"""
    if note in ("feed", "list", "search", "voice", "game", "landing", "landing-timeout"):
        return True
    t = r.get("title", "") + r.get("sub", "")
    return any(w in t for w in ("好物", "精选", "看看", "特价", "搜一搜", "拍立淘", "逛清单", "购物单", "语音", "合成订单"))


def is_skip_manual(r, manual, games):
    """按标题判断是否因‘人工类/游戏类’而跳过。"""
    t = r["title"]
    if any(w in t for w in MANUAL) and not manual:
        return True
    if any(w in t for w in GAMES) and not (manual or games) and not is_safe_game(r):
        return True
    return False


def is_done_page(t):
    if any(any(k in l for k in DONE_TXT) for l in btn_labels(t)):
        return True
    ocr = allocr(t)
    return any(k in ocr for k in DONE_TXT)


def wait_landing(c, t, r, ext=False):
    """On the landing page after tapping a task. Acts on intermediate buttons and polls for completion."""
    t0 = time.time()
    need = need_from_screen(t, r, 8)
    deadline = t0 + max(need + 3, 6)
    intermediate = 0
    note = "landing"
    last_log = 0
    search_tried = False
    while time.time() < deadline:
        if sheet_open(t):
            return t, "sheet-returned"
        if blank(t):
            log("   blank background display -> relaunch taobao")
            c.call("phone_launch", {"app": "com.taobao.taobao"})
            t = poll_until(c, lambda x: not blank(x), 6.0)
            note = "blank"
            continue
        if not in_taobao(t):
            log("   other app:", screen_line(t)[:90])
            sl = screen_line(t)
            if "支付宝" in sl or "com.eg.android.AlipayGphone" in sl:
                sleep_until(time.time() + DWELL_OTHER)
            else:
                time.sleep(rnd(0.4, 0.9))
            c.call("phone_launch", {"app": "com.taobao.taobao"})
            t = poll_until(c, in_taobao, 6.0)
            for _ in range(3):
                if sheet_open(t):
                    break
                back(c, "返回淘金币任务面板")
                t = poll_observe(c, 0.5)
            return t, "other-app"
        if is_login_page(t):
            log("   !! 检测到登录页 -> 停止本批，需用户手动重登")
            return t, "login-lost"
        if is_game_landing(t, r):
            # 小游戏落地页（合成订单→火爆连连消）：只需停留浏览约 5s 即完成；不点游戏里的任何弹窗/按钮，
            # BACK 关不掉，用 am start 拉回淘宝主页。
            log("   [game] 小游戏落地页 -> 停留浏览（不点任何弹窗/按钮），随后 am start 回淘宝主页")
            dwell = max(GAME_DWELL, float(r.get("need") or 0))
            # 落地页还在加载时先等加载完（最多 12s），再开始计停留秒数
            dl = time.time() + 12
            while time.time() < dl and any(k in allocr(t) for k in ("正在加载", "加载中", "游戏资源")):
                time.sleep(0.5)
                t = observe(c)
            log("   [game] 停留 %.0fs" % dwell)
            sleep_until(time.time() + dwell)
            t = pull_taobao_home(c, r)
            return t, "game"
        if is_done_page(t):
            return t, "completed"
        if is_captcha(t):
            log("   captcha/slider page -> 不自动解，退出")
            back(c, "退出验证页")
            t = poll_observe(c, 0.5)
            return t, "captcha"
        ocr = allocr(t)
        # 购物清单落地页：2026-12-24 实测 OCR 常把「淘宝购物清单」读残，放宽为包含「购物清单」/「浏览15秒得」
        if any(k in ocr for k in ("每浏览15秒得", "淘宝购物单", "淘宝购物清单", "购物清单", "浏览15秒得")):
            handle_list(c, r, ext=ext)
            return observe(c), "list"
        if is_voice_page(t, r):
            note = handle_voice(c, t, r)
            return observe(c), note
        if "秒可领" in ocr or "加入购物车" in ocr or "立即购买" in ocr or is_grid(t):
            note = handle_feed(c, t, r, ext=ext)
            return observe(c), note
        # 搜索页（搜一搜你心仪的宝贝）：搜索发现点热搜词 -> 点商品 -> 停~25s
        if "搜索宝贝" in ocr or "历史搜索" in ocr or find_el(t, lambda e: "搜索发现" in e["label"]):
            note = handle_search(c, t, r)
            return observe(c), note
        # intermediate action on the landing page (e.g. 领888, 去完成, 立即领取)
        if intermediate < 2:
            b = find_el(t, lambda e: e["role"] == "button" and e["label"].strip('"') in BTN_OK
                        and not any(w in e["label"] for w in FORBIDDEN_TITLE) and e["y"] > 300)
            if b:
                log("   intermediate:", b["label"].strip('"')[:30], "@%d,%d" % (b["x"], b["y"]))
                tap_ref(c, b["ref"], "继续任务")
                intermediate += 1
                t = poll_observe(c, 0.7)
                t = allow_dialogs(c, t)
                continue
        if time.time() - last_log > 3:
            last_log = time.time()
            labs = [l[:24] for l in btn_labels(t) if l.strip()][:6]
            log("   waiting on landing %.0fs/%ss | btn %s | ocr %s" % (time.time() - t0, need, labs, [l["text"][:16] for l in ocr_lines(t)][:5]))
        time.sleep(rnd(0.18, 0.38))
        t = observe(c)
    return t, note + "-timeout"


# ---------------- task execution ----------------

def still_same_sheet(t, r):
    if not sheet_open(t):
        return False
    for x in read_rows(t):
        if key_of(x) == key_of(r) and x["act"] == r["act"]:
            return True
    return False


def refresh_row(c, r):
    """重新观察面板并取同 key/act 行的最新坐标与 ref（任务列表可能重排或坐标漂移）。找不到返回 None。"""
    t = poll_observe(c, 0.2)
    if not sheet_open(t):
        return None
    for x in read_rows(t):
        if key_of(x) == key_of(r) and x["act"] == r["act"]:
            fresh = {"x": x["x"], "y": x["y"], "card_ref": x.get("card_ref"), "ref": x.get("ref")}
            return dict(r, **fresh)
    return None


def _digits_join(s):
    """去掉数字之间的空格/逗号（OCR 常把余额读成「17 845」「17,845」）。"""
    return re.sub(r'(?<=\d)[\s,，]+(?=\d)', '', s)


def balance_relaxed(t):
    """余额兜底解析（ocr_rows.balance 读不到时）：
    1) 带「宝币/淘宝币」锚点的 OCR 行，容忍数字间空格/逗号与「。」等噪声；
    2) 顶部栏裸数字：「今日速赚」紧凑卡布局把余额放在左上角金币图标旁（x≈200–300, y≈200），
       不再有「宝币」字样，旧正则的 x 400–600 / 纯 text 约束都会漏掉 -> 此处按顶栏区域放宽读取。
    """
    for l in ocr_lines(t):
        s = _digits_join(l["text"])
        m = re.search(r'(?:宝币|淘宝币)[^\d]{0,8}(\d{4,7})', s)
        if m:
            return int(m.group(1))
    cands = []
    for e in parse(t):
        lab = e["label"].strip('"')
        if e["role"] == "text" and re.fullmatch(r'\d{4,7}', lab) and 110 <= e["y"] <= 330 and 100 <= e["x"] <= 700:
            cands.append((e["y"], e["x"], int(lab)))
    for l in ocr_lines(t):
        if not (110 <= l["y"] <= 330) or l["x"] > 700:
            continue
        raw = l["text"]
        if re.search(r'元|秒|%|[:：]|¥|红包|任务', raw) or re.search(r'[（(]\s*\d+\s*/\s*\d+', raw):
            continue
        if "金币" in raw and ("今日速赚" in raw or "赚" in raw):
            continue   # 「今日速赚N 淘金币」标题；但余额若被 OCR 并成「淘金币 17845」仍可读
        s = _digits_join(raw).strip()
        m = re.match(r'^[^\d]{0,4}(\d{4,7})(?!\d)', s)
        if m:
            cands.append((l["y"], l["x"], int(m.group(1))))
    if cands:
        cands.sort(key=lambda v: (v[0], v[1]))
        return cands[0][2]
    return None


def _bal(t):
    """单次观察的余额：先走 ocr_rows.balance，读不到再用放宽解析。"""
    b = balance(t)
    return b if b is not None else balance_relaxed(t)


def read_balance(c, t, tries=3):
    """读面板余额：等面板稳定/多次重试（紧凑布局顶部左上角裸数字、数字间空格逗号均可读）。"""
    for i in range(tries):
        b = _bal(t)
        if b is not None:
            return b
        if i + 1 < tries:
            time.sleep(rnd(0.35, 0.6))
            t = observe(c)
    return None


def do_task(c, r, b0):
    t_start = time.time()
    ext = bool(r.get("ext"))
    log("== %s | %s | %s @%d,%d ref=%s | cur %d/%d need %s rw %d | bal %s%s" % (
        r["title"], r["sub"], r["act"], r["x"], r["y"], r.get("ref"), r["cur"], r["tot"], r.get("need"), reward_of(r), b0,
        " | EXT" if ext else ""))
    if r.get("ref"):
        tap_ref(c, r["ref"], "做任务：" + r["title"])
    elif r.get("x") and r.get("y"):
        tapxy(c, r["x"], r["y"], "做任务：" + r["title"])
    else:
        tapxy(c, r["x"], r["y"], "做任务：" + r["title"])
    t = observe(c)
    end = time.time() + 1.2
    while still_same_sheet(t, r) and time.time() < end:
        time.sleep(0.15)
        t = observe(c)
    if still_same_sheet(t, r):
        log("   tap had no effect; refresh & retry")
        rr = refresh_row(c, r)
        if rr is not None:
            r = rr
        # 顶部遮挡带（y<560，靠近面板头部/浮层）：短下拖把该行移入可点区域后再刷一次
        if r["y"] < 560:
            human_swipe(c, 600, 720, 600, 900, "下拉避开顶部遮挡")
            time.sleep(0.3)
            rr = refresh_row(c, r)
            if rr is not None:
                r = rr
        if r.get("ref"):
            tap_ref(c, r["ref"], "重试：" + r["title"])
        else:
            tapxy(c, r["x"], r["y"], "重试：" + r["title"])
        time.sleep(0.4)
        t = observe(c)
        if still_same_sheet(t, r):
            log("   still on sheet -> give up this attempt")
            return t, 0, "noop"
    t = allow_dialogs(c, t)
    # 零成本短路：点击后若在面板内即时到账（签到/88VIP/领红包等），余额已增 -> 跳过落地等待
    if b0 is not None:
        bt = _bal(t)
        if bt is not None and bt - b0 > 0:
            if not sheet_open(t):
                back(c, "返回淘金币任务面板"); t = poll_observe(c, 0.4)
                if not sheet_open(t):
                    back(c, "返回淘金币任务面板"); t = poll_observe(c, 0.4)
            if not sheet_open(t):
                t = open_panel(c, t)
            log("   quick-credit +%d -> skip landing wait (%.1fs)" % (bt - b0, time.time() - t_start))
            return t, bt - b0, "quick"
    note = "taobao"
    if is_captcha(t):
        log("   captcha/slider page -> 不自动解，退出")
        back(c, "退出验证页")
        t = poll_observe(c, 0.5)
        note = "captcha"
    elif blank(t):
        log("   blank background display -> relaunch taobao")
        c.call("phone_launch", {"app": "com.taobao.taobao"})
        t = poll_until(c, lambda x: not blank(x), 6.0)
        note = "blank"
    elif not in_taobao(t):
        log("   other app:", screen_line(t)[:90])
        sl = screen_line(t)
        if "支付宝" in sl or "com.eg.android.AlipayGphone" in sl:
            sleep_until(time.time() + DWELL_OTHER)
            note = "alipay"
        else:
            # 其他 App（闲鱼/特价版/天猫/安全服务等）不登录不操作，尽快回淘宝
            time.sleep(rnd(0.4, 0.9))
            note = "other-app"
        c.call("phone_launch", {"app": "com.taobao.taobao"})
        t = poll_until(c, in_taobao, 6.0)
        for _ in range(3):
            if sheet_open(t):
                break
            back(c, "返回淘金币任务面板")
            t = poll_observe(c, 0.5)
    else:
        t, note = wait_landing(c, t, r, ext=ext)
        if note == "game":
            # 小游戏页 BACK 关不掉，wait_landing 已用 am start 拉回淘宝主页 -> 直接重开任务面板
            t = open_panel(c, t)
        elif not sheet_open(t):
            back(c, "返回淘金币任务面板")
            t = poll_observe(c, 0.5)
            if not sheet_open(t):
                back(c, "返回淘金币任务面板")
                t = poll_observe(c, 0.5)
    if not sheet_open(t):
        t = open_panel(c, t)
    b1 = read_balance(c, t)
    delta = None if (b0 is None or b1 is None) else b1 - b0
    if delta == 0:
        # 到账可能延迟：仅对延迟到账类多等 4s，其余 1.2s 即可（省 2–3s/零任务）
        grace = 4.0 if is_delayed_credit(r, note) else 1.2
        end = time.time() + grace
        while time.time() < end:
            time.sleep(0.3)
            t2 = observe(c)          # 需带 OCR：紧凑卡布局余额在 OCR 顶栏里
            b2 = _bal(t2)
            if b2 is not None and b2 != b0:
                b1, delta, t = b2, b2 - b0, t2
                break
    log("   done in %.1fs | bal %s -> %s (delta %s) [%s]" % (time.time() - t_start, b0, b1, delta, note))
    return t, delta, note


# ---------------- main loop ----------------

def connect(c):
    """Connect with the fixed TASK name. Other scripts must use the same TASK to share the lease."""
    r = ""
    conn = {"task": TASK, "apps": APPS}
    if DEVICE:
        conn["device"] = DEVICE
    for attempt in range(24):
        r = c.call("phone_connect", conn)
        first = r.splitlines()[0] if r else ""
        if "lease_held" in first:
            log("lease_held (other session holds it), wait 4s:", first[:110])
            time.sleep(4)
            continue
        if "paused" in first and "in control" in r:
            log("phone in person's control -> handoff")
            h = c.call("phone_handoff", {"reason": "请在 Pinky 里把手机控制权交还给 Agent，以便继续淘金币任务"})
            log("handoff:", h.splitlines()[0][:100])
            r = c.call("phone_connect", conn)
            first = r.splitlines()[0] if r else ""
        log("connect:", first[:100])
        return r
    log("connect failed:", r[:200])
    return r


def main():
    global SEARCH_DWELL
    dry = "--dry" in sys.argv
    manual = "--manual" in sys.argv
    games = "--games" in sys.argv
    allow_cautious = "--allow-cautious" in sys.argv
    reset_bl = "--reset-blacklist" in sys.argv
    deep_scan_req = "--deep-scan" in sys.argv      # 强制深扫（验证/长列表）
    no_deep_scan = "--no-deep-scan" in sys.argv    # 关闭深扫
    risk = RISK
    cooldown_override = None
    pace = None
    maxn = 40
    minutes = 20.0
    only = None
    logfile = None
    for a in sys.argv[1:]:
        if a.startswith("--max="):
            maxn = int(a.split("=", 1)[1])
        elif a.startswith("--minutes="):
            minutes = float(a.split("=", 1)[1])
        elif a.startswith("--only="):
            only = a.split("=", 1)[1]
        elif a.startswith("--log="):
            logfile = a.split("=", 1)[1]
        elif a.startswith("--pace="):
            pace = float(a.split("=", 1)[1])
        elif a.startswith("--risk="):
            risk = a.split("=", 1)[1]
        elif a.startswith("--cooldown="):
            cooldown_override = int(a.split("=", 1)[1])
        elif a.startswith("--search-dwell="):
            SEARCH_DWELL = float(a.split("=", 1)[1])
    if risk not in RISK_PACE:
        risk = "normal"
    pace_lo, pace_hi = RISK_PACE[risk]
    if pace is not None:
        pace_lo, pace_hi = pace, pace * 1.6 + 0.8
    # 风控冷却：跨进程生效，避免脚本重启后马上又刷触发滑块
    if cooldown_override == 0:
        clear_cooldown()
    cd = load_cooldown_until()
    if cd and time.time() < cd and not dry:
        left = int((cd - time.time()) / 60) + 1
        log("!! 风控冷却中，约 %d 分钟后再试（强制清除：--cooldown=0）" % left)
        return
    if dry and cd and time.time() < cd:
        log("(提示：当前处于风控冷却期，dry 只读不受影响)")
    c = Coin()
    connect(c)
    t_end = time.time() + minutes * 60
    attempts = {}   # key -> [total, zero_streak]
    extended = {}   # key -> 已用“更长停留/滑动”扩展重试次数（列表/网格连续 0 增量时不直接拉黑）
    unknown_count = 0   # 余额读不到、未能确认是否到账的任务数
    nudged = set()   # 已经因深扫优先级滚过去找过的任务 key（避免反复滚）
    blacklist = set() if reset_bl else load_blacklist()
    if blacklist:
        log("loaded persistent blacklist (%d): %s" % (len(blacklist), ", ".join(sorted(blacklist))))
    captcha_streak = 0
    done_count = 0
    gain_total = 0
    t0 = time.time()
    t = open_panel(c)
    log("panel open=%s collapsed=%s bal=%s rows=%d" % (sheet_open(t), collapsed(t), read_balance(c, t), len(read_rows(t))))
    # 深扫枚举：长列表(首屏≥6行)、--deep-scan 或 --dry 时执行，枚举折叠线以下的任务并打印完整清单
    # （adb 主屏模式一屏只能 OCR 到 ~3 行，只看 rows 会把“还有任务在下面”误判成列表清空）
    inv = {}
    if not no_deep_scan and (deep_scan_req or dry or len(read_rows(t)) >= 6):
        t, inv = scan_inventory(c, t)
        if inv:
            order = sorted(inv.values(), key=lambda r: -(reward_of(r) / estimate_secs(r)))
            log("DEEP-SCAN inventory (%d unique):" % len(inv))
            for r in order:
                if r["act"] in DONE_WORDS or r["act"].startswith("已") or (r["tot"] and r["cur"] >= r["tot"]):
                    tag = "DONE"
                elif is_forbidden(r):
                    tag = "FORBID"
                elif is_skip_manual(r, manual, games):
                    tag = "MANUAL"
                elif any(w in r["title"] for w in CAUTIOUS) and not allow_cautious:
                    tag = "CAUTIOUS"
                else:
                    tag = "TODO"
                log("  [scan] %-6s %-30s | %-5s rw %d est %ds score %.2f | cur %d/%d" % (
                    tag, r["title"], r["act"], reward_of(r), estimate_secs(r),
                    reward_of(r) / estimate_secs(r), r["cur"], r["tot"]))
    n = 0
    long_rest_at = random.randint(max(2, maxn // 3), max(2, (2 * maxn) // 3)) if maxn >= 3 else None
    long_rest_done = False
    while n < maxn and time.time() < t_end:
        if not sheet_open(t):
            t = open_panel(c, t)
            if not sheet_open(t):
                log("!! cannot open panel:", screen_line(t)[:90])
                break
        rows = read_rows(t)
        # 深扫优先级：清单里有“明显更划算但当前视野外”的任务时，先滚过去把它带到视野内，
        # 再走正常挑选（避免被当屏不断刷新、耗时更长的“7 段轮换浏览池”长期霸占批次）。
        if inv and not dry:
            nk = pick_offview_nudge(inv, rows, blacklist, attempts, only, manual, games, allow_cautious)
            if nk and nk not in nudged:
                nudged.add(nk)
                t, r2 = bring_into_view(c, t, nk)
                if r2 is not None:
                    log("   deep-scan nudge -> %s (off-view, higher rate)" % nk)
                    rows = read_rows(t)
                else:
                    log("   deep-scan nudge -> %s not found (rotated?), skip" % nk)
        if dry:
            for r in rows:
                tag = "DONE" if (r["act"] in DONE_WORDS or r["act"].startswith("已") or (r["tot"] and r["cur"] >= r["tot"])) else \
                      "FORBID" if is_forbidden(r) else \
                      "MANUAL" if is_skip_manual(r, manual, games) else \
                      "CAUTIOUS" if (any(w in r["title"] for w in CAUTIOUS) and not allow_cautious) else "TODO"
                log("  %-8s %-34s | %-26s | %-5s @%d,%d ref=%s | cur %d/%d need %s rw %d | score %.2f" % (
                    tag, r["title"], r["sub"][:26], r["act"], r["x"], r["y"], r.get("ref"), r["cur"], r["tot"], r.get("need"), reward_of(r), reward_of(r) / estimate_secs(r)))
            log("dry rows=%d bal=%s src=%s" % (len(rows), _bal(t), rows[0]["src"] if rows else "-"))
            break
        cands = []
        for r in rows:
            if r["act"] in DONE_WORDS or r["act"].startswith("已"):
                continue
            if r["tot"] and r["cur"] >= r["tot"]:
                continue
            if is_forbidden(r):
                continue
            if is_skip_manual(r, manual, games):
                continue
            if not allow_cautious and any(w in r["title"] for w in CAUTIOUS):
                continue
            key = key_of(r)
            if key in blacklist:
                continue
            cap = max(3, r["tot"] + 1) if r["tot"] > 1 else 3
            if attempts.get(key, [0, 0])[0] >= cap:
                continue
            if only and only not in r["title"]:
                continue
            cands.append(r)
        if not cands:
            log("-- no candidate in view (%d rows); scroll" % len(rows))
            human_swipe(c, 600, 2200, 600, 1000, "滚动任务列表")
            time.sleep(0.45)
            t = observe(c)
            if not sheet_open(t):
                log("   sheet closed after scroll -> reopen")
                t = open_panel(c)
                continue
            rows2 = read_rows(t)
            if len(rows2) == 0:
                # 列表在底部被裁切：小幅下滑露出标题
                human_swipe(c, 600, 1300, 600, 1750, "露出任务标题")
                time.sleep(0.35)
                t = observe(c)
                continue
            if len(rows2) == len(rows) and all(key_of(a) == key_of(b) for a, b in zip(rows, rows2)):
                log("   bottom reached; scroll back to top")
                for _ in range(3):
                    human_swipe(c, 600, 1200, 600, 2150, "回到任务列表顶部")
                    time.sleep(0.25)
                t = observe(c)
                if not sheet_open(t):
                    t = open_panel(c)
                rows3 = read_rows(t)
                still = [r for r in rows3 if not is_forbidden(r) and r["act"] not in DONE_WORDS and not r["act"].startswith("已")
                         and not (r["tot"] and r["cur"] >= r["tot"]) and key_of(r) not in blacklist
                         and attempts.get(key_of(r), [0, 0])[0] < (max(3, r["tot"] + 1) if r["tot"] > 1 else 3)
                         and not is_skip_manual(r, manual, games)
                         and not (not allow_cautious and any(w in r["title"] for w in CAUTIOUS))
                         and (not only or only in r["title"])]
                if not still:
                    log("--- no actionable tasks left (bal %s)" % _bal(t))
                    break
            continue
        cands.sort(key=lambda r: (-(reward_of(r) / estimate_secs(r)) * rnd(0.75, 1.25), r["y"]))
        r = cands[0]
        key = key_of(r)
        st = attempts.setdefault(key, [0, 0])
        st[0] += 1
        b0 = read_balance(c, t)
        r["ext"] = r.get("ext") or (extended.get(key, 0) > 0)
        t, delta, note = do_task(c, r, b0)
        n += 1
        if note == "login-lost":
            log("!! 账号已掉登录（风控）-> 停止本批，请用户手动重登后再跑")
            set_cooldown(CAPTCHA_COOLDOWN_SEC, "login-lost")
            break
        if delta is None:
            unknown_count += 1
            log("   balance unknown; not counted（余额读不到，本次到账未确认）")
        elif delta > 0:
            done_count += 1
            gain_total += delta
            st[1] = 0
            captcha_streak = 0   # 成功到账即打断“连续命中滑块”
        else:
            if note in ("search-noop", "voice-noop"):
                # 页面半加载/语音页未就绪导致的瞬时 noop：不计黑名单，下次重试
                log("   %s(瞬时页面未就绪/示例词未定位) -> 不拉黑，重试" % note)
            elif note == "captcha":
                # 验证码是风控信号，不是任务本身坏；累计到阈值就停批 + 写冷却（跨进程生效）
                captcha_streak += 1
                pace_lo, pace_hi = RISK_PACE["slow"]   # 首次命中即转慢速节奏
                log("   captcha 命中 x%d（不拉黑任务；转慢速节奏）" % captcha_streak)
                if captcha_streak >= STOP_AFTER_CAPTCHA:
                    set_cooldown(CAPTCHA_COOLDOWN_SEC, "captcha x%d" % captcha_streak)
                    log("!! 连续命中滑块 x%d -> 停批并冷却 %ds，等风控降温再跑" % (captcha_streak, CAPTCHA_COOLDOWN_SEC))
                    break
            else:
                st[1] += 1
                # 需登录的其他 App 一次 0 增量即拉黑；其余 2 次
                hard = note in ("other-app",)
                landed_list_grid = note in ("list", "feed")
                if st[1] >= (1 if hard else 2):
                    if landed_list_grid and extended.get(key, 0) < EXT_MAX:
                        # 列表/网格落地连续 2 次 0 增量：不直接拉黑，标记走“滑动/更长停留”扩展策略再试
                        extended[key] = extended.get(key, 0) + 1
                        st[1] = 0
                        st[0] = max(0, st[0] - 1)   # 归还本次尝试计数，允许扩展重试
                        log("   zero delta x2 (%s landing) -> 不拉黑，下轮改用滑动/更长停留策略 (ext %d/%d)" % (
                            note, extended[key], EXT_MAX))
                    else:
                        blacklist.add(key)
                        save_blacklist(blacklist)
                        log("   blacklist %s (zero delta x%d%s%s)" % (
                            key, st[1], ", hard" if hard else "", ", ext exhausted" if landed_list_grid else ""))
        log("   [%d] total +%d coins, %d tasks, %.1fs elapsed, %.1fs/task" % (n, gain_total, done_count, time.time() - t0, (time.time() - t0) / max(1, n)))
        if logfile:
            try:
                with open(logfile, "a", encoding="utf-8") as f:
                    f.write(json.dumps(dict(ts=time.strftime("%Y-%m-%d %H:%M:%S"), title=r["title"], act=r["act"], sub=r["sub"],
                                            reward=reward_of(r), need=r.get("need"), b0=b0, delta=delta, note=key), ensure_ascii=False) + "\n")
            except Exception:
                pass
        # 任务间节奏 + 随机化（按 --risk 档位）+ 偶尔“走神”多停几秒
        pause = rnd(pace_lo, pace_hi)
        if random.random() < 0.12:
            pause += rnd(2.0, 5.5)
        time.sleep(max(0.0, pause))
        # 批内中段一次长停顿（放下手机 30–90s，模拟临时走开）；离本批结束太近则不打断
        if (long_rest_at and not long_rest_done and n >= long_rest_at and n < maxn
                and t_end - time.time() > 120):
            rest = rnd(30.0, 90.0)
            log("   -- 中途放下手机 %.0fs（批内休整）" % rest)
            time.sleep(rest)
            long_rest_done = True
    t = observe(c)
    bfin = read_balance(c, t)
    if bfin is None:
        log("--- FINAL bal=UNKNOWN(余额未知) | tasks credited=%d | coins +%d (仅计已确认到账；另有 %d 个任务余额读不到、未计入，实际到账可能更多) | %.1fs | %.1fs/task" % (
            done_count, gain_total, unknown_count, time.time() - t0, (time.time() - t0) / max(1, n)))
    elif unknown_count:
        log("--- FINAL bal=%s | tasks credited=%d | coins +%d (另有 %d 个任务余额读不到、未计入) | %.1fs | %.1fs/task" % (
            bfin, done_count, gain_total, unknown_count, time.time() - t0, (time.time() - t0) / max(1, n)))
    else:
        log("--- FINAL bal=%s | tasks credited=%d | coins +%d | %.1fs | %.1fs/task" % (
            bfin, done_count, gain_total, time.time() - t0, (time.time() - t0) / max(1, n)))
    try:
        c.call("phone_release", {"outcome": "done", "summary": "淘金币任务优化批跑：+%d 金币，%d 个任务到账" % (gain_total, done_count)})
    except Exception:
        pass
    c.close()


if __name__ == "__main__":
    main()
