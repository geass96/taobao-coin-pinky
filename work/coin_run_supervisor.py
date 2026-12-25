# -*- coding: utf-8 -*-
"""Supervise fast_run.py / adb_run.py: when a slider captcha page shows up, suspend the child so the
owner can slide manually, and record pid/task in captcha_hold.json.

Usage: python coin_run_supervisor.py <suffix> [fast_run/adb_run args...]
  COIN_RUNNER=adb_run.py python coin_run_supervisor.py t1 --max=3 --minutes=12 --risk=slow
"""
import os, sys, time, json, subprocess
import psutil

WORK = os.path.dirname(os.path.abspath(__file__))
SUFFIX = sys.argv[1] if len(sys.argv) > 1 else "run"
EXTRA = sys.argv[2:]
DAY = time.strftime("%Y-%m-%d")
LOG = os.path.join(WORK, "fast_run_%s_%s.stdout.log" % (DAY, SUFFIX))
STATE = os.path.join(WORK, "captcha_hold.json")
CHILD_ARGS = ["--log=fast_run_%s_%s.jsonl" % (DAY, SUFFIX)] + EXTRA
RUNNER = os.environ.get("COIN_RUNNER", "fast_run.py")   # adb 主屏方案：COIN_RUNNER=adb_run.py


def main():
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    out = open(LOG, "a", encoding="utf-8")
    out.write("\n## SUPERVISOR START %s\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
    out.flush()
    proc = subprocess.Popen(
        [sys.executable, RUNNER] + CHILD_ARGS, cwd=WORK, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    p = psutil.Process(proc.pid)
    last_task = ""
    held = False
    for line in proc.stdout:
        if held:
            try:
                if p.status() != psutil.STATUS_STOPPED:
                    held = False
                    out.write("## RESUMED %s\n" % time.strftime("%H:%M:%S"))
            except psutil.NoSuchProcess:
                pass
        out.write(line)
        out.flush()
        s = line.rstrip("\n")
        if s.strip().startswith("=="):
            last_task = s.split("==", 1)[1].strip()
        if (("captcha/slider page" in s) or ("出现验证码" in s)) and not held:
            held = True
            try:
                p.suspend()
                ok = p.status() == psutil.STATUS_STOPPED
            except Exception as e:
                ok = False
                out.write("## SUSPEND_FAIL %r\n" % (e,))
            st = {"pid": proc.pid, "held_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                  "held_ok": ok, "line": s, "last_task_line": last_task}
            with open(STATE, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=1)
            out.write("## HOLD %s pid=%d ok=%s task=%s\n" % (time.strftime("%H:%M:%S"), proc.pid, ok, last_task[:80]))
            out.flush()
    rc = proc.wait()
    out.write("## EXIT rc=%s %s\n" % (rc, time.strftime("%H:%M:%S")))
    out.flush()
    out.close()


if __name__ == "__main__":
    main()
