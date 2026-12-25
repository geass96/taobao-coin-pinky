# -*- coding: utf-8 -*-
"""Inspect/resume/kill the held fast_run.py / adb_run.py child: python resume_hold.py status|resume|kill"""
import os, sys, json
import psutil

WORK = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(WORK, "captcha_hold.json")


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    with open(STATE, encoding="utf-8") as f:
        st = json.load(f)
    p = psutil.Process(st["pid"])
    if action == "resume":
        p.resume()
        print("resumed pid=%s status=%s" % (st["pid"], p.status()))
    elif action == "kill":
        p.kill()
        print("killed pid=%s" % st["pid"])
    else:
        print(json.dumps(st, ensure_ascii=False))
        print("status:", p.status())


if __name__ == "__main__":
    main()
