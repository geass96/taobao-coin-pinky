# -*- coding: utf-8 -*-
"""adb_run.py — fast_run.py 的 adb 主屏启动器（无 Pinky companion，手机端 app 已卸载）。

把 fast_run.Coin 换成 AdbCoin（adb_ctl + RapidOCR 合成 Pinky 格式 observe 文本），
其余逻辑（面板导航 / 落地页处理 / 风控停手 / 黑名单 / 余额校验 / --dry）全部复用 fast_run。
用法同 fast_run.py：
  python adb_run.py --dry [--only=substr]
  python adb_run.py [--max=N] [--minutes=N] [--risk=normal|slow] [--only=substr] [--log=file.jsonl]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fast_run
from adb_coin import AdbCoin


def main():
    fast_run.Coin = AdbCoin
    fast_run.main()


if __name__ == "__main__":
    main()
