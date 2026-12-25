# taobao-coin-pinky

驱动 Android 手机完成淘宝「淘金币」每日任务的 Python 脚本，两种驱动方式：

- **Pinky MCP 模式**：用 Pinky（本地便携版）的 stdio MCP（`Pinky.exe mcp`）读无障碍元素树并操作手机 → `fast_run.py`
- **adb 主屏模式**：纯 adb（`screencap` + RapidOCR 合成界面文本 + `input` 注入），手机端不需要任何 companion app → `adb_run.py`（把 `fast_run.Coin` 换成 `AdbCoin`，全部任务逻辑复用）

> **只做浏览 / 访问 / 跳转类任务；绝不执行下单、购买、付款、充值类任务**（脚本内置禁词过滤，命中即跳过）。
> 例外白名单：标题带禁词但实为浏览推广页的任务（`SAFE_BROWSE`，如「充话费0元起！」= 逛一逛 5 秒，不是充值，仅当副标题/动作无禁词时放行）、以及进入小游戏页停留 5 秒即完成的任务（`SAFE_GAMES` 标题匹配 + 副标题含「玩5秒」，如「玩一玩修仙小游戏」「玩三国冰河时代游戏」；落地页会先等加载最多 12s 再计停留，奖励可能延迟到账）。
> 遇到滑块 / 验证码一律退出、不自动破解，交由用户手动处理。

## 组成

| 文件 | 作用 |
|---|---|
| `work/pinky_mcp.py` | Pinky stdio JSON-RPC 客户端（`Pinky` 类 + CLI） |
| `work/pinky_coin.py` | `Coin` 会话封装、元素树解析 `parse` |
| `work/ocr_rows.py` | OCR 行解析与余额解析（多种界面格式） |
| `work/runner.py` | 应用白名单 `APPS`、屏幕行/落地页辅助 |
| `work/fast_run.py` | **主力 runner**：单进程批跑（树/OCR+卡片行解析、批首深扫枚举、按 ref 点击、轮询到账、金币/秒排序、0 增量拉黑、拟人化反风控层） |
| `work/one.py` | 交互助手（`open / scroll / tap / back / shot`） |
| `work/adb_ctl.py` | adb 主屏原语：`screencap` + RapidOCR、拟人点击 `tap`、拟人轨迹滑动 `drag`（motionevent）、按键/启动/置前查询 |
| `work/adb_coin.py` | `AdbCoin`：把 OCR 行合成 fast_run 认识的 Pinky observe 文本（`[ref] button "…" @x,y` + `ocr "…" @x,y`），`refs` 表解析点击坐标 |
| `work/adb_run.py` | adb 主屏启动器：`fast_run.Coin = AdbCoin` 后调用 `fast_run.main()`，参数与 `fast_run.py` 完全一致 |
| `work/coin_run_supervisor.py` | 批跑看门狗：外层读子进程输出，命中滑块/验证码文案即挂起子进程（`psutil.suspend`）并写 `captcha_hold.json`，等用户手动滑 |
| `work/resume_hold.py` | 查看 / 恢复 / 结束被挂起的子进程：`python resume_hold.py status|resume|kill` |

## 环境

- Windows
- Python 3.10+
- Pinky 模式：本地 Pinky（默认 `D:\Pinky\Pinky.exe`，可用 `PINKY_EXE` 覆盖），Android 手机经 USB 连接并在 Pinky 里授权
- adb 模式：手机开启 USB 调试并授权本机；额外 Python 依赖 `opencv-python`、`numpy`、`rapidocr-onnxruntime`；看门狗需要 `psutil`

环境变量：

| 变量 | 说明 |
|---|---|
| `PINKY_EXE` | Pinky 可执行文件路径（默认 `D:\Pinky\Pinky.exe`） |
| `PINKY_DEVICE` | Pinky 设备 id（`Pinky.exe devices` 里的 ID）；留空则让 Pinky 选唯一在线设备 |
| `PINKY_SHOTS` | 截图保存目录（默认 `work/shots`） |
| `ADB_EXE`（或 `PINKY_ADB`） | adb 可执行文件路径（默认 `D:\Pinky\adb.exe`） |
| `ADB_SERIAL` | adb 设备序列号（`adb devices` 第一列）；留空自动选唯一在线设备 |
| `COIN_RUNNER` | 看门狗启动的 runner，默认 `fast_run.py`；adb 主屏方案设为 `adb_run.py` |

## 用法

```bash
cd work
export PYTHONIOENCODING=utf-8     # Windows 控制台输出中文必须

# ---- Pinky MCP 模式 ----
python pinky_mcp.py list                    # 列出 Pinky MCP 工具
python fast_run.py --dry                    # 只读：看任务清单 + 金币/秒评分 + 禁词标注
python fast_run.py --max=30 --minutes=16 --log=fast_run_results.jsonl   # 主力批跑
python fast_run.py --deep-scan --minutes=10 # 强制批首深扫：枚举折叠线以下任务，优先滚到高收益任务
python fast_run.py --risk=slow --minutes=20 # 更保守节奏
python one.py open                          # 交互助手

# ---- adb 主屏模式（手机端无需 companion app）----
python adb_run.py --dry                     # 只读清单（open_panel 打开淘金币面板读余额与任务行）
python adb_run.py --max=10 --minutes=20 --risk=slow --log=run.jsonl

# ---- 看门狗（遇滑块挂起子进程，等主人手动滑）----
COIN_RUNNER=adb_run.py python coin_run_supervisor.py t1 --max=10 --minutes=20 --risk=slow
python resume_hold.py status                # 查看挂起记录（captcha_hold.json）与进程状态
python resume_hold.py resume                # 手动滑完验证码后恢复
python resume_hold.py kill                  # 放弃本批
```

### 常用参数

- `--dry` 只读清单；`--max=N` 最多尝试 N 个；`--minutes=N` 时间上限
- `--risk=fast|normal|slow` 任务间节奏档位
- `--only=substr` 只跑标题含关键字的任务
- `--games` 放开游戏类任务；`--manual` 放开人工类（AI试穿/课堂，仅调试）
- `--allow-cautious` 放开谨慎类；`--reset-blacklist` 清空当天黑名单；`--cooldown=SEC` / `--cooldown=0`
- `--deep-scan` 强制批首深扫枚举（默认首屏≥6行自动开，`--dry` 一律深扫并打印 `DEEP-SCAN inventory` 全量清单）；`--no-deep-scan` 关闭
- `--search-dwell=SEC` 搜一搜浏览停留秒数（仅实验；实测 16.6s 不到账、25s 为平台硬计时）
- `--log=file.jsonl` 逐任务追加 JSONL 结果

## 设计要点

- **两种驱动层可互换**：`fast_run.py` 只依赖 `Coin` 的那组 `call("phone_*")` 接口与 observe 文本格式；`AdbCoin` 用 OCR 合成同样的 `[ref] role "label" @x,y` 文本，因此黑名单、冷却、落地页处理、`--dry` 等逻辑一份代码两处复用。
- **元素树优先**：任务卡片是 button（label 含 `标题(x/y), 副标题, +奖励`），右侧动作按钮同 y 带 `ref` → 按 ref 点击（列表每次打开会重排，按坐标会点错行）；OCR 仅兜底。adb 模式下 `uiautomator dump` 在部分机型上常卡 idle 十几秒，已弃用，直接 OCR 合成。
- **落地页轮询**：轮询「任务已完成 / 领取成功」而非固定 sleep；按「奖励 / 预计秒数」排序。
- **持久黑名单**：按天写入 `fast_run_blacklist.json`，连续 2 次 0 增量拉黑（其他 App 类 1 次即拉黑）。
- **拟人化反风控层（2026-12-25 补全）**：
  - 滑动：adb 模式 `drag()` 在**单条 adb shell** 里连发 `input touchscreen motionevent DOWN/MOVE…/UP`（分多个进程逐条发无效），14–52 个采样点（~50Hz 级），沿 via 弧线按弧长重采样，时间按**不对称钟形速度曲线**分配（起手加速-中段最快-收势减速，峰值位置随机），叠加垂向 OU 随机漂移 + 8–12Hz 手抖，40% 概率中途停顿 35–120ms，45% 概率末端过冲 5–16px 再回拉；按下/松手前各停 15–85ms。Pinky 模式仍走 `phone_drag` + 1–3 个随机 via 点（每个 via 点有 0.6~1.2s 传输开销）。
  - 点击：`tap()` 改为 55–150ms 短按压（12% 概率 150–320ms）+1–3px 微位移；点击落点在元素 OCR bbox 放大区内随机取点，不再每次点同一像素。
  - 时序：`settle`/启动/按键前后停顿全部随机化；任务间重尾停顿，12% 概率多停 2–5.5s；批内中段随机一次 30–90s「放下手机」长停顿（触发点取 `maxn/3 ~ 2maxn/3`，离结束不足 2 分钟则跳过）；候选任务评分加 0.75–1.25 随机噪声。
  - 浏览行为：详情页/搜索停留中随机插 1–2 次轻滑，形态分「回看下滑 / 短滑 / 上滑」三态，起终点全随机；feed 只在可见商品卡里随机选；搜一搜在可见热搜词里随机挑一个（前 6 个），结果页商品从可见前 6 个里随机。
- **省时但不降拟人化**：展开任务面板后若已能读出行就不再补滑；搜索页商品卡轮询随机间隔；搜一搜的 25s 浏览停留是平台硬计时（实测 16.6s 不到账），不做压缩。
- **任务余量看全量 inventory，不看首屏行数**：adb 主屏 OCR 一屏只能看到 ~3 行任务，面板下拉后折叠线以下往往还有十几项；`--dry` 默认走 `scan_inventory` 逐屏枚举并按标题去重输出 `DEEP-SCAN inventory (N unique)`，判断「还有没有任务」一律以它为准。
- **open_panel 首页下拉回顶**：淘宝首页推荐流被滚下去时「领淘金币」入口会滚出屏幕、底部导航也可能认不出 —— 找不到入口时先下拉回顶（最多 4 次、每次调用最多 2 轮），仍找不到才 BACK。
- **深扫枚举（v7）**：批首逐屏下滑枚举任务面板折叠线以下的任务（按标题去重），若视野外任务「金币/秒」显著高于视野内（>1.25×）则先滚过去做；面板重排找不到则优雅跳过。行解析归一化竖线变体（`| ｜ 丨`）避免同一任务重复计数；顶部遮挡带（y<560）行点击失败时先短下拉移入可点区再重刷坐标重试。
- **搜一搜估算修正**：真实耗时 ≈ 25s 硬计时 + 导航，`estimate_secs` 按 `SEARCH_DWELL+13` 估算，避免排序误偏爱搜一搜。
- **卡片式布局（v8）**：傍晚奖励将尽时任务面板会塌缩为「今日速赚」紧凑卡——任务卡是 OCR 图卡、元素树里没有 button，只有右侧 `+NN` 奖励徽标。`card_rows()` 按 OCR 标题识别已知浏览类卡、解析进度/「浏览X秒」/奖励，按卡片中心点击；`read_rows()` 将树行、OCR 行、卡片行三路合并去重。
- **风控信号**：滑块/验证码关键词检测（命中即退出、不破解；连续命中写 `fast_run_cooldown.json` 跨进程冷却）；登录页检测（停批提示用户重登）。看门狗 `coin_run_supervisor.py` 可在命中验证码文案时 `psutil.suspend()` 挂起子进程并落盘 `captcha_hold.json`，把手机交给用户手动滑完后再 `resume`。
- **包名精确匹配**：只认 `com.taobao.taobao`（「淘宝特价版」也含「淘宝」字样，不能误判）。
- **禁词**：`下单/购买/买限时/充值/充话费/支付订单/去支付/确认支付/付款/领券购买/立即购买/立即抢购/抢购/去结算/结算/免单购买`（`_mask` 先把「支付宝」换成 ALIPAY，避免误伤「支付宝系」任务）。豁免白名单见 `SAFE_BROWSE` / `SAFE_GAMES`（只按标题窄匹配，副标题或动作仍含禁词时不放行）。
- **小游戏页**：`is_game_landing` 识别「合成订单→火爆连连消」及安全游戏任务（全屏游戏页 OCR 常只剩几个字，用排除法：页面没有待点的 `BTN_OK` 中间按钮、也不是淘宝主页/搜索/清单/商品/已完成页）；停留约 5s（先等「正在加载/加载中/游戏资源」消失，最多 12s）后 `am start` 拉回淘宝主页，不点游戏里的任何弹窗。注意小游戏奖励常延迟到账（实测「修仙」「三国」当次读数常为 0，下一次读余额才 +30）。
- **其他 App 跳转**：点任务后跳到非淘宝 App（闲鱼/一淘/点淘/百度/天猫等）不登录不操作，尽快回淘宝，1 次 0 增量即硬拉黑当日任务。

## 免责声明

仅供学习与个人自动化研究使用。请遵守目标应用的条款与当地法律法规；因使用本脚本导致的账号风险由使用者自行承担。
