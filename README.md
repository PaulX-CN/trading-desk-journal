# Trading Desk Journal

本地运行的期货交易台和中文交易日记。交易台记录从计划、入场到离场的过程，复盘页把成交、截图和当时的判断放在同一天。

| 页面 | 功能 |
| --- | --- |
| 交易台 | TopstepX 行情和账户、K 线、计划截图、按风险预算计算手数、止盈止损、加减仓、成交明细 |
| 交易复盘 | 月度日历、收益曲线、交易列表与评级、每日总结、CSV 导入、成交关联、最大浮盈、PDF 导出、可选 AI 教练 |

## 界面预览

以下截图来自独立的演示环境。账户、行情、成交和日记均为虚构数据。默认离线启动时，交易台不加载示例行情。

### 交易台

![交易台的两分钟 K 线、入场标记、止盈止损、风险预算和交易记录](docs/screenshots/desk.png)

### 月度复盘

![按 R 统计的月度收益曲线、交易日历和每周汇总](docs/screenshots/calendar.png)

### 每日交易日记

![盘前状态、按评级排列的三笔示例交易、盘后总结与教训](docs/screenshots/journal.png)

## 本地启动

推荐使用 macOS 或 Linux、Python 3.11 及以上版本。前端静态资源随仓库提供，无需 Node.js 构建。

```sh
git clone https://github.com/PaulX-CN/trading-desk-journal.git
cd trading-desk-journal
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python web/server.py
```

打开 [交易复盘](http://127.0.0.1:8766/review-calendar) 或 [交易台](http://127.0.0.1:8766/trading-desk)。如需更换端口，运行 `JOURNAL_PORT=8877 python web/server.py`。

首次启动使用空数据库。默认离线，可直接写日记、导入 CSV 和查看统计。交易台此时没有行情，不能下单。服务仅监听本机回环地址，按单人使用设计，请勿转发到公网。

## 从第一笔复盘开始

1. 在日历选择日期，填写盘前状态。点「记录一笔交易」添加时间、品种、评级、截图和说明。
2. 有成交文件时，点「导入成交」预览并确认。支持 TopstepX Trades、MotiveWave Executions、Tradovate Orders 及特定的 12 列账户成交表。同一账户的重复成交会按导入标识跳过。没有账户字段且历史归属不明确时，需要提供包含重叠成交的导出文件。
3. 在当天核对成交关联和初始止损。美元统计来自已平仓的券商成交，R 统计来自日记中的已执行交易。只靠成交文件无法还原完整的持仓期间行情，缺少行情时可手动记录最大浮盈。
4. 写下当日总结与教训，切到展示模式回看。可导出单笔或整日 PDF。分享版排除盘前状态、情绪、信心和深刻教训。请自行检查正文和截图里的隐私信息。

系统快捷截图使用 macOS 的交互式截图工具。其他系统可上传图片。导出中文 PDF 需要支持中文的 TrueType 字体，macOS 会尝试 Arial Unicode，也可在启动前设置 `JOURNAL_FONT` 为本机字体文件的绝对路径。

## 可选的 TopstepX 连接

**启用后可以向选中的账户发送真实委托。** 先使用模拟账户验证。检查账户、合约、费用、止盈止损及风控设置。预算按报价和预估费用计算，实际成交可能存在滑点。部分限价减仓依赖已有的独立保护单组。请求超时或数量异常时，请到券商端核对持仓和委托，避免重复提交。

在仓库根目录运行以下命令，本地输入用户名和 API key。脚本仅创建新文件，已有配置不会被覆盖。

```sh
python - <<'PY'
import getpass, json, os
from pathlib import Path
os.umask(0o077)
folder = Path('.secrets')
folder.mkdir(mode=0o700, exist_ok=True)
username = getpass.getpass('TopstepX username: ')
key = getpass.getpass('TopstepX API key: ')
with (folder / 'topstepx.json').open('x') as f:
    json.dump(dict(userName=username, apiKey=key), f)
PY
```

先在 TopstepX 核实 Auto OCO Brackets 已启用。停止离线服务后，按下列方式启动。两个开关只表达本次启动的授权，程序不会替你修改券商设置。不要同时运行多个连接同一账户的交易台实例。

```sh
ENABLE_TRADING=1 AUTO_OCO_CONFIRMED=1 python web/server.py
```

## 可选的日记教练

同时配置环境变量 `JOURNAL_COACH_KEY` 和 `JOURNAL_COACH_MODEL` 后重启。模型需支持 OpenAI Responses API 的结构化输出。手动确认生成时会发送当天和近期日记中的文字、盘前状态、情绪、图片说明和成交摘要，可能产生 API 费用。图片原文件不会发送。未配置时不调用模型。

## 数据与开发

- `data/app/` 存放 SQLite 日记、教练记录与图片，`data/imports/` 存放导入文件及成交数据库，`data/desk/` 存放交易台记录。备份时先停止服务并完整复制 `data/`。
- `data/`、`.secrets/` 和本地环境文件已由 Git 忽略。请勿在 Issue、截图、日志或示例中发布账户信息、密钥和个人成交记录。
- `web/` 包含本机 HTTP 服务和前端，`realtime/` 包含交易台与日记逻辑，`imports/` 包含成交解析与去重。

测试使用虚构数据和模拟券商。前端测试需要 Node.js 18 或以上版本。

```sh
PYTHONPATH=.:realtime python -m unittest discover -s realtime
for test in web/test_*.cjs; do node "$test" || exit 1; done
```

## 许可

项目代码采用 [MIT](LICENSE) 许可证。内置的 [TradingView Lightweight Charts™](https://www.tradingview.com/) 5.2.1 保留其 [Apache-2.0 许可证](web/vendor/lightweight-charts/LICENSE) 和 [版权声明](web/vendor/lightweight-charts/NOTICE)。本项目独立开发，与券商及图表供应商无隶属关系。
