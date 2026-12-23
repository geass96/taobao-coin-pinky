# taobao-coin-pinky

用 Pinky（本地便携版）的 stdio MCP（`Pinky.exe mcp`）驱动 Android 手机完成淘宝「淘金币」每日任务的 Python 脚本。

> **只做浏览 / 访问 / 跳转类任务；绝不执行下单、购买、付款、充值类任务**（脚本内置禁词过滤，命中即跳过）。
> 遇到滑块 / 验证码一律退出、不自动破解，交由用户手动处理。

## 组成

| 文件 | 作用 |
|---|---|
| `work/pinky_mcp.py` | Pinky stdio JSON-RPC 客户端（`Pinky` 类 + CLI） |
| `work/pinky_coin.py` | `Coin` 会话封装、元素树解析 `parse` |
| `work/ocr_rows.py` | OCR 行解析与余额解析（多种界面格式） |
| `work/runner.py` | 应用白名单 `APPS`、屏幕行/落地页辅助 |
| `work/fast_run.py` | **主力 runner**：单进程批跑（树+OCR+卡片行解析、批首深扫枚举、按 ref 点击、轮询到账、金币/秒排序、0 增量拉黑、拟人化反风控层） |
| `work/one.py` | 交互助手（`open / scroll / tap / back / shot`） |

## 环境

- Windows + 本地 Pinky（默认 `D:\Pinky\Pinky.exe`，可用 `PINKY_EXE` 覆盖）
- Python 3.10+
- Android 手机经 USB 连接，Pinky 已授权

环境变量：

| 变量 | 说明 |
|---|---|
| `PINKY_EXE` | Pinky 可执行文件路径（默认 `D:\Pinky\Pinky.exe`） |
| `PINKY_DEVICE` | 设备 id（`Pinky.exe devices` 里的 ID）；留空则让 Pinky 选唯一在线设备 |
| `PINKY_SHOTS` | 截图保存目录（默认 `work/shots`） |

## 用法

```bash
cd work
export PYTHONIOENCODING=utf-8

python pinky_mcp.py list                    # 列出 Pinky MCP 工具
python fast_run.py --dry                    # 只读：看任务清单 + 金币/秒评分 + 禁词标注
python fast_run.py --max=30 --minutes=16 --log=fast_run_results.jsonl   # 主力批跑
python fast_run.py --deep-scan --minutes=10 # 强制批首深扫：枚举折叠线以下任务，优先滚到高收益任务
python fast_run.py --risk=slow --minutes=20 # 更保守节奏
python fast_run.py --games                  # 额外放开游戏类（默认跳过）
python fast_run.py --cooldown=0             # 清除风控冷却
python fast_run.py --search-dwell=25        # 搜一搜停留秒数（实测 <25s 不到账，仅实验）
python one.py open                          # 交互助手
```

### 常用参数

- `--dry` 只读清单；`--max=N` 最多尝试 N 个；`--minutes=N` 时间上限
- `--risk=fast|normal|slow` 任务间节奏档位
- `--only=substr` 只跑标题含关键字的任务
- `--games` 放开游戏类任务；`--manual` 放开人工类（语音/试穿/课堂，仅调试）
- `--allow-cautious` 放开谨慎类（如「合成订单」）
- `--reset-blacklist` 清空当天黑名单；`--cooldown=SEC` / `--cooldown=0`
- `--deep-scan` 强制批首深扫枚举（默认首屏≥6行自动开）；`--no-deep-scan` 关闭
- `--search-dwell=SEC` 搜一搜浏览停留秒数（仅实验；实测 16.6s 不到账、25s 为平台硬计时）
- `--log=file.jsonl` 逐任务追加 JSONL 结果

## 设计要点

- **元素树优先**：任务卡片是 button（label 含 `标题(x/y), 副标题, +奖励`），右侧动作按钮同 y 带 `ref` → 按 ref 点击（列表每次打开会重排，按坐标会点错行）；OCR 仅兜底。
- **落地页轮询**：轮询「任务已完成 / 领取成功」而非固定 sleep；按「奖励 / 预计秒数」排序。
- **持久黑名单**：按天写入 `fast_run_blacklist.json`，连续 2 次 0 增量拉黑（其他 App 类 1 次即拉黑）。
- **拟人化反风控层**：点击前重尾随机停顿、落点抖动、贝塞尔曲线滑动（`phone_drag` + 2 个 via 点，Pinky 每个 via 点有 0.6~1.2s 传输开销，5 点会让一次滑动要 7~9s）、时长随距离变化、节奏全随机化。
- **省时但不降拟人化**：展开任务面板后若元素树已能读出行就不再补滑；搜索页商品卡轮询 0.5s；搜一搜的 25s 浏览停留是平台硬计时（实测 16.6s 不到账），不做压缩。
- **深扫枚举（v7）**：批首逐屏下滑枚举任务面板折叠线以下的任务（按标题去重），若视野外任务「金币/秒」显著高于视野内（>1.25×）则先滚过去做；面板重排找不到则优雅跳过。行解析归一化竖线变体（`| ｜ 丨`）避免同一任务重复计数；顶部遮挡带（y<560）行点击失败时先短下拉移入可点区再重刷坐标重试。
- **搜一搜估算修正**：真实耗时 ≈ 25s 硬计时 + 导航，`estimate_secs` 按 `SEARCH_DWELL+13` 估算，避免排序误偏爱搜一搜。
- **卡片式布局（v8）**：傍晚奖励将尽时任务面板会塌缩为「今日速赚」紧凑卡——任务卡是 OCR 图卡、元素树里没有 button，只有右侧 `+NN` 奖励徽标。`card_rows()` 按 OCR 标题识别已知浏览类卡、解析进度/「浏览X秒」/奖励，按卡片中心 `(x=500, y=标题y+15)` 点击；`read_rows()` 将树行、OCR 行、卡片行三路合并去重。`ocr_rows.balance()` 增加「宝币」锚定正则，支持紧凑布局顶部余额（x≈527、带「。」噪声）解析。
- **风控信号**：滑块/验证码关键词检测（命中即退出、不破解，连续 2 次停批并写 `fast_run_cooldown.json` 跨进程冷却）；登录页检测（停批提示用户重登）。
- **包名精确匹配**：只认 `com.taobao.taobao`（「淘宝特价版」也含「淘宝」字样，不能误判）。
- **禁词**：`下单/购买/买限时/充值/充话费/支付订单/去支付/确认支付/付款/领券购买/立即购买/立即抢购/抢购/去结算/结算/免单购买`（`_mask` 先把「支付宝」换成 ALIPAY，避免误伤「支付宝系」任务）。

## 免责声明

仅供学习与个人自动化研究使用。请遵守目标应用的条款与当地法律法规；因使用本脚本导致的账号风险由使用者自行承担。
