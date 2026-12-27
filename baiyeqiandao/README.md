# 白夜电竞 · 每日自动抽奖

[![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows-0078D4?logo=windows&logoColor=white)](https://www.microsoft.com/)
[![Schedule](https://img.shields.io/badge/Schedule-Daily%2012:00-brightgreen)](./README.md)

一个运行在 Windows 上的每日自动抽奖脚本：每天中午定时调用抽奖接口，自动完成抽奖并将结果结构化记录到日志。全程无需手机在线、无需打开微信，开机联网即可。

> **免责声明**：本项目仅用于本人账号按活动规则每日一次正常抽奖。抽奖结果完全由服务端决定，本脚本只负责按时调用与如实记录，不涉及、也不支持任何篡改中奖结果或绕过活动规则的行为。

---

## 目录

- [特性](#特性)
- [工作原理](#工作原理)
- [项目结构](#项目结构)
- [部署状态](#部署状态)
- [使用说明](#使用说明)
- [日志输出](#日志输出)
- [故障排查](#故障排查)
- [活动规则](#活动规则)

---

## 特性

- **定时精确触发**：每天 `12:00:01` 执行主抽奖，失败时 `12:00:03` 兜底重试一次
- **幂等与终态识别**：识别「今日次数已用完」「非抽奖时间」等业务终态，不重复请求
- **Token 自动保活**：微信授权 token 每 2 小时过期，由后台任务定期 `refresh-token` 续期，并支持开机自动续期
- **结构化日志**：日期、时间、状态、奖品名称写入 `logs/history.csv`，详细请求记录写入按日分割的日志
- **奖品名自动解析**：优先使用接口返回的 `prizeName`，否则按 `prizeType` / `prizeId` 从活动奖品表匹配
- **低侵入**：基于 Windows 任务计划程序，无常驻进程，仅在触发时短暂运行数秒

---

## 工作原理

```text
┌─────────────────────────────────────────────────────────────┐
│ Windows 任务计划程序                                         │
│                                                             │
│  BaiyeTokenKeepalive         BaiyeDailyDraw                 │
│  开机时 + 每 20 分钟          每天 12:00:00                  │
│          │                           │                      │
│          ▼                           ▼                      │
│   refresh-token              等待至 12:00:01                 │
│   续期 auth.json                     │                      │
│                                      ▼                      │
│                              抽奖前先续期 token              │
│                                      │                      │
│                                      ▼                      │
│                    POST /lottery/draw/<活动ID>              │
│                      ├─ 成功 ──▶ 解析奖品名 ──▶ 写 history.csv │
│                      └─ 失败 ──▶ 12:00:03 兜底一次           │
└─────────────────────────────────────────────────────────────┘
```

鉴权方式：使用本人微信授权后签发的 Bearer JWT（`auth.json`），配合 `X-Reuqest-platformId`、`X-Request-Shopid`、`X-Request-Product` 等请求头调用 `api.wxdesk.com`。token 仅代表本人已授权的会话，不涉及绕过登录。

---

## 项目结构

```text
baiyeqiandao/
├── auto_draw.py          # 主程序：抽奖、续期、抓包、自测
├── install_task.ps1      # 注册每日抽奖计划任务（备用）
├── auth.json             # 微信授权凭据（含 token，请勿外传）
├── logs/
│   ├── history.csv       # 结构化抽奖历史（Excel 可直接打开）
│   └── draw_YYYY-MM-DD.log  # 按日分割的详细请求日志
└── README.md
```

---

## 部署状态

已完成一次性授权与计划任务注册，当前处于**全自动运行**状态。

| 计划任务 | 作用 | 触发方式 | 登录类型 |
| --- | --- | --- | --- |
| `BaiyeDailyDraw` | 每天 12:00:01 抽奖，失败 12:00:03 兜底 | 每天 `12:00:00`，错过可补跑 | 无论是否登录桌面 |
| `BaiyeTokenKeepalive` | 续期 token，保持授权有效 | 开机时 + 每 20 分钟，失败重试 8 次 | 无论是否登录桌面 |

查看任务状态与下次运行时间：

```powershell
Get-ScheduledTask BaiyeDailyDraw, BaiyeTokenKeepalive
Get-ScheduledTaskInfo BaiyeDailyDraw
```

**日常使用**：只需保持电脑开机并联网（插电不睡眠）。显示器熄灭不影响任务执行。

### 开机后开启 token（如关机过夜）

微信授权 token 每 2 小时过期，且过期后无法靠 `refresh-token` 自动续回。如果电脑曾关机超过 2 小时，开机后需手动开启一次 token：

- 双击桌面上的「**开启抽奖token.bat**」（或本目录的 `开启token.bat`）
- 保持电脑版微信已登录，等它自动开启抓包后，在微信里点开「文件传输助手」里的抽奖链接（或扫海报码）一次
- 脚本会自动抓取新 token、验证有效、关闭抓包与代理，看到「授权已开启」即可关闭窗口

> 若当天电脑一直不关机，保活任务会持续续期，无需执行此步骤。

---

## 使用说明

### 命令一览

```powershell
cd E:\MyCode\baiyeqiandao

python auto_draw.py check        # 检查授权与活动状态
python auto_draw.py keepalive    # 立即续期 token
python auto_draw.py refresh      # 一键开启 token（自动抓包+验证+收工，对应桌面 bat）
python auto_draw.py draw --now   # 立即执行一次真实抽奖（调试用）
python auto_draw.py selftest     # 端到端模拟自测（不碰真实接口、不写正式日志）
python auto_draw.py capture      # 抓包重新获取授权凭据
python auto_draw.py schedule     # 常驻定时调度（备用，一般不用）
```

### 重新授权

正常情况下无需手动授权。若日志出现「连续续期失败」（例如长时间关机导致 token 过期且无法自动续回），按以下步骤重新抓包：

1. 确认 mitmproxy 根证书已安装到 Windows 受信任根证书：
   `%USERPROFILE%\.mitmproxy\mitmproxy-ca-cert.cer`
2. 将系统代理设为 `127.0.0.1:8080`，启动抓包：
   ```powershell
   python auto_draw.py capture
   ```
3. 在**电脑版微信**的「文件传输助手」中打开海报二维码链接，进入抽奖页点一次「开始」
4. 出现「已保存授权凭据」后，关闭系统代理并结束抓包
5. 验证：`python auto_draw.py check`

> **为何使用电脑版微信**：Android 7+ 不信任用户手动安装的 CA 证书给微信使用，手机抓包会一直报证书错误；Windows 可将证书装入系统级受信任根证书，微信电脑版信任该证书。
> `auth.json` 需包含 `X-Reuqest-platformId`、`X-Request-Shopid`、`X-Request-Product` 等请求头，具体值由抓包自动保存。

---

## 日志输出

`logs/history.csv` 字段说明：

| 字段 | 说明 |
| --- | --- |
| 日期 | `YYYY-MM-DD` |
| 时间 | `HH:MM:SS` |
| 状态 | `成功` / `成功(兜底)` / `未抽奖` / `失败` |
| 抽到的奖品 | 中奖奖品名称，「谢谢参与」或未中奖时为空 |
| 说明 | 接口原始摘要或失败原因 |

示例：

```csv
日期,时间,状态,抽到的奖品,说明
2026-12-27,12:00:01,成功,10网费,"{'code': 0, 'prizeType': 1, 'prizeId': 79399, ...}"
```

`logs/draw_YYYY-MM-DD.log` 记录每次 token 续期、接口请求与返回、兜底判定的完整明细，便于排查。

---

## 故障排查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 日志「当前非抽奖时间」 | 在 12:00–19:00 之外执行 | 正常现象，不消耗次数，到点会自动抽 |
| 日志「连续续期失败」 | 长时间关机导致 token 过期无法自动续回 | 按[重新授权](#重新授权)抓包一次 |
| 日志「获取会员信息失败」(code 600) | 缺少 `platformId` / `shopid` 请求头 | 检查 `auth.json` 是否含完整请求头 |
| 计划任务未执行 | 电脑处于睡眠/关机，或任务被禁用 | 确认插电不睡眠、`Get-ScheduledTask` 状态为 `Ready` |

---

## 活动规则

数据来自服务端活动接口（「幸运大转盘」，有效期至 `2026-12-31`）：

- **抽奖时段**：12:00–19:00
- **抽奖次数**：每天 1 次
- **参与条件**：本店会员、关注公众号
- **奖品发放**：中奖后立即到账（早市卷 24 小时内有效，饮料食品满减卷 7 天，陪玩满减卷 10 天，过期作废）

活动到期或规则调整后，以服务端返回为准。

---

## 许可证

仅供个人学习与本人账号日常使用。使用本项目即表示遵守活动主办方的规则与条款。
