# -*- coding: utf-8 -*-
"""Pure-adb phone control (main screen only, no Pinky companion): screencap + RapidOCR + input/am."""
import math, os, re, sys, time, json, random, subprocess
import numpy as np
import cv2

ADB = os.environ.get("ADB_EXE", os.environ.get("PINKY_ADB", r"D:\Pinky\adb.exe"))
SERIAL = os.environ.get("ADB_SERIAL", "")   # 留空则自动选唯一在线设备

DEFAULT_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class AdbPhone:
    def __init__(self, serial=None, adb=None):
        self.adb = adb or ADB
        self.serial = serial if serial is not None else SERIAL
        self._ocr = None
        if not self.serial:
            p = subprocess.run([self.adb, "devices"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=15, creationflags=DEFAULT_FLAGS)
            devs = [ln.split()[0] for ln in p.stdout.decode("utf-8", "replace").splitlines()[1:]
                    if ln.strip().endswith("device")]
            if len(devs) == 1:
                self.serial = devs[0]

    # ---------- raw adb ----------
    def raw(self, *args, timeout=30, binary=False):
        cmd = [self.adb] + (["-s", self.serial] if self.serial else []) + [str(a) for a in args]
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, creationflags=DEFAULT_FLAGS)
        if binary:
            return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace")
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")

    def sh(self, cmd, timeout=30):
        return self.raw("shell", cmd, timeout=timeout)

    # ---------- screen ----------
    def screencap(self, retries=2):
        for i in range(retries + 1):
            rc, out, err = self.raw("exec-out", "screencap", "-p", timeout=25, binary=True)
            if rc == 0 and out[:8] == b"\x89PNG\r\n\x1a\n":
                arr = cv2.imdecode(np.frombuffer(out, np.uint8), cv2.IMREAD_COLOR)
                if arr is not None:
                    return arr
            time.sleep(0.6)
        raise RuntimeError("screencap failed: %s" % (err or "bad png")[:200])

    # ---------- OCR ----------
    def ocr(self, img, scale=0.5, min_score=0.45):
        if self._ocr is None:
            from rapidocr_onnxruntime import RapidOCR
            self._ocr = RapidOCR()
        small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        res, _ = self._ocr(small)
        out = []
        for box, text, score in (res or []):
            if score < min_score or not text.strip():
                continue
            xs = [p[0] / scale for p in box]
            ys = [p[1] / scale for p in box]
            x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
            out.append(dict(text=text.strip(), x=int((x0 + x1) / 2), y=int((y0 + y1) / 2),
                            x0=int(x0), y0=int(y0), x1=int(x1), y1=int(y1),
                            w=int(x1 - x0), h=int(y1 - y0), score=round(float(score), 2)))
        out.sort(key=lambda r: (r["y"], r["x"]))
        return out

    def observe(self, scale=0.5, shot_path=None):
        t0 = time.time()
        img = self.screencap()
        if shot_path:
            cv2.imwrite(shot_path, img)
        lines = self.ocr(img, scale=scale)
        return lines, img, time.time() - t0

    # ---------- input ----------
    def tap(self, x, y, jitter=6):
        """拟人点击：70–170ms 短按压 + 1–3px 微位移（同点/微位移 input swipe 带按压时长，替代瞬时 input tap）。"""
        if jitter:
            x += random.randint(-jitter, jitter)
            y += random.randint(-jitter, jitter)
        x, y = int(x), int(y)
        dur = random.randint(150, 320) if random.random() < 0.12 else random.randint(55, 150)
        dx, dy = random.randint(-3, 3), random.randint(-3, 3)
        self.sh("input swipe %d %d %d %d %d" % (x, y, x + dx, y + dy, dur))

    def swipe(self, x1, y1, x2, y2, dur=400):
        self.sh("input swipe %d %d %d %d %d" % (int(x1), int(y1), int(x2), int(y2), int(dur)))

    @staticmethod
    def _resample(pts, m):
        cum = [0.0]
        for a, b in zip(pts, pts[1:]):
            cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
        total = cum[-1]
        if total <= 0:
            return [pts[0]] * (m + 1)
        out, j = [], 0
        for k in range(m + 1):
            d = total * k / float(m)
            while j < len(pts) - 2 and cum[j + 1] < d:
                j += 1
            span = cum[j + 1] - cum[j]
            f = 0.0 if span <= 0 else (d - cum[j]) / span
            out.append((pts[j][0] + (pts[j + 1][0] - pts[j][0]) * f,
                        pts[j][1] + (pts[j + 1][1] - pts[j][1]) * f))
        return out

    @staticmethod
    def _profile(n, a, b):
        """不对称钟形速度曲线积分：返回 n+1 个 0..1 进度（起手加速、中段最快、末端减速；a/(a+b) 为峰值位置）。"""
        vel = [((k + 0.5) / n) ** a * (1.0 - (k + 0.5) / n) ** b for k in range(n)]
        tot = sum(vel) or 1.0
        out, acc = [0.0], 0.0
        for v in vel:
            acc += v / tot
            out.append(min(1.0, acc))
        out[-1] = 1.0
        return out

    def drag(self, points, dur=600):
        """拟人滑动：单条 adb shell 连发 touchscreen motionevent DOWN/MOVE…/UP。
        参考 SigmaDrift/WindMouse 的真人轨迹要素：弧线按弧长重采样成 ~50Hz 采样点，按不对称钟形速度曲线
        分配时间（起手加速-中段最快-收势减速，峰值位置随机），偶发中途停顿、末端过冲回拉，
        叠加垂向 OU 随机漂移与 ~9Hz 手抖；失败返回 False 由调用方回退 input swipe。"""
        if len(points) < 2:
            return False
        pts = [(float(p[0]), float(p[1])) for p in points]
        dur = max(160.0, float(dur))
        n = max(14, min(52, int(round(dur / random.uniform(14.0, 20.0)))))
        fine = self._resample(pts, 400)
        prog = self._profile(n, random.uniform(0.9, 1.9), random.uniform(0.7, 1.4))
        x0, y0 = fine[0]
        x1, y1 = fine[-1]
        dist = math.hypot(x1 - x0, y1 - y0) or 1.0
        ux, uy = (x1 - x0) / dist, (y1 - y0) / dist
        px, py = -uy, ux
        theta = random.uniform(0.5, 1.2)                 # OU 均值回归强度
        ou_amp = random.uniform(0.7, 2.0)                # 垂向漂移步幅(px)
        trem_f, trem_p = random.uniform(8.0, 12.0), random.uniform(0.0, 6.28)
        trem_amp = random.uniform(0.35, 1.2)             # 手抖幅度(px)
        overshoot = random.uniform(5.0, 16.0) if (dist > 200 and random.random() < 0.45) else 0.0
        dt = dur / n
        pause_at = set()
        if n > 18 and random.random() < 0.40:
            pause_at.add(random.randint(3, n - 4))
            if random.random() < 0.25:
                pause_at.add(random.randint(3, n - 4))
        drift = 0.0
        parts = ["input touchscreen motionevent DOWN %d %d" % (int(x0), int(y0)),
                 "sleep %.3f" % random.uniform(0.015, 0.085)]   # 按下后微停留再起滑
        for k in range(1, n + 1):
            idx = min(400, int(round(prog[k] * 400)))
            bx, by = fine[idx]
            drift = drift * math.exp(-theta * dt / 1000.0) + random.uniform(-ou_amp, ou_amp) * (dt / 16.0) ** 0.5
            trem = trem_amp * math.sin(2 * math.pi * trem_f * (k * dt / 1000.0) + trem_p)
            lat = drift + trem
            # 末端过冲回拉：progress 88% 后先越过终点最多 overshoot px 再收回
            ov = 0.0
            if overshoot and prog[k] > 0.84:
                t = (prog[k] - 0.84) / 0.16
                ov = overshoot * 4.0 * t * (1.0 - t)
            mx = int(min(1190, max(10, bx + px * lat + ux * ov)))
            my = int(min(2590, max(140, by + py * lat + uy * ov)))
            if k == n:
                mx, my = int(x1), int(y1)
            gap = dt * random.uniform(0.8, 1.3)
            if k in pause_at:
                gap += random.uniform(35.0, 120.0)       # 中途犹豫停顿
            sleep = max(0.0, gap - 20.0) / 1000.0        # 扣掉 input 进程自身 ~20ms 开销
            if sleep > 0.004:
                parts.append("sleep %.3f" % sleep)
            parts.append("input touchscreen motionevent MOVE %d %d" % (mx, my))
        parts.append("sleep %.3f" % random.uniform(0.015, 0.075))  # 松手前微停留
        parts.append("input touchscreen motionevent UP %d %d" % (int(x1), int(y1)))
        rc, out, err = self.sh("; ".join(parts), timeout=25)
        return rc == 0 and "Error" not in (out + err)

    def key(self, name):
        code = {"back": 4, "home": 3, "enter": 66}.get(name, name)
        self.sh("input keyevent %s" % code)

    # ---------- app / focus ----------
    def focus(self):
        rc, out, _ = self.sh("dumpsys window")
        m = re.findall(r"mCurrentFocus=Window\{[^}]*\s+([\w.]+)/", out)
        return m[-1] if m else ""

    def launch(self, pkg, activity=None):
        if activity:
            self.sh("am start -n %s/%s" % (pkg, activity))
        else:
            self.sh("monkey -p %s -c android.intent.category.LAUNCHER 1" % pkg)

    def force_stop(self, pkg):
        self.sh("am force-stop %s" % pkg)
