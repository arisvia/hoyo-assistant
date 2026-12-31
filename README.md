# HoyoAssistant

HoYoLAB/MiYoUShe 每日任务自动化助手。

## 功能

- **零模板初始化与终端扫码登录**: 首次运行无需任何模板即可自动初始化 `config.yaml`；支持 `hoyo-assistant login` 终端扫码一码同步获取国服米游社 Cookie 与云原神 Token，同 UID 自动覆盖更新不重复，交互终端失败自动 10 秒扫码续期、非交互环境立即跳过
- **平级多账号架构**: 单份根目录 `config.yaml` 内平级管理任意数量的国服（`region: cn`）与国际服（`region: os`）账号，均仅需单个 `cookie` 字段，凭据与任务互不干扰
- **账号概览**: 支持 `hoyo-assistant list` 安全展示全部账号的启用状态、启用任务、脱敏凭据状态与推送目标
- **社区任务**: 米游社社区讨论区签到（支持从米游社接口自动同步新上线游戏版块 ID）
- **游戏签到**: 国服/国际服游戏每日签到，支持通过 `custom_games` 零改代码扩展新游戏
- **云游戏签到**: 原神、绝区零云游戏签到（国服/国际服）
- **命名多级推送**: 全局 `push.targets` 集中定义推送鉴权（支持 21 种强类型渠道、同渠道多实例），支持默认汇总推送、单账号指定独立目标或静默
- **国际化**: 支持中文和英文界面
- **开箱即用**: 独立打包为单文件可执行程序时，自动读取程序同级或当前目录的 `config.yaml`/`.yml`，日志默认输出至同级 `logs/`；也支持通过 `-c/--config` 显式指定路径

## 安装

### 使用 uv（推荐）

```bash
# 从 PyPI 安装（发布后）
uv pip install hoyo-assistant

# 或从源码安装
git clone https://github.com/arisvia/hoyo-assistant.git
cd hoyo-assistant
uv sync
```

### 使用 pip

```bash
pip install hoyo-assistant

# 或从源码安装
git clone https://github.com/arisvia/hoyo-assistant.git
cd hoyo-assistant
pip install -e .
```

## 快速开始

安装包后同时提供 `hoyo-assistant` 与 `hoyo-cli` 两个命令行入口。

### 终端扫码登录（国服 & 云原神）

```bash
# 扫码新增国服账号；若扫描已存在的同 UID 账号则直接覆盖其凭据，不产生重复条目
hoyo-assistant login

# 指定仅更新某账号的云原神 Token（默认 --scope all 同时更新社区 Cookie 与云原神）
hoyo-assistant login -a 国服-2 --scope cloud
```

> 提示：正常执行 `hoyo-assistant` 时，若在**交互式终端（TTY）**遇到凭据缺失/失效或全新初始化无账号，会自动弹出 10 秒倒计时二维码（无人扫码即跳过）；在 **CI / 计划任务 / `server` 后台调度**等非交互环境下会**立即跳过**，不阻塞运行。可通过 `--no-qr` 显式关闭自动弹窗。

### 执行任务

```bash
# 首次无配置会自动初始化 config.yaml；默认读取可执行文件同级或当前目录的 config.yaml（.yml）
hoyo-assistant

# 指定配置文件（也适用于 list / login / check / format / server 任意子命令）
hoyo-assistant -c path/to/config.yaml

# 仅执行指定账号（按名称、自动标签如 cn#1，或 1-based 序号过滤）
hoyo-assistant -a 国服大号 国际服

# 查看版本 / 查看脱敏后的账号列表概览
hoyo-assistant -V
hoyo-assistant list

# 日志控制（全局及所有子命令均支持）
hoyo-assistant -d --log-dir ./my_logs
hoyo-assistant --no-log
```

### 服务器模式

```bash
# 交互式调度控制台
hoyo-assistant server

# 无交互守护模式（Docker / systemd）并每 360 分钟运行一次
hoyo-assistant server -c path/to/config.yaml --interval 360 --daemon
```

### 配置校验与格式化

```bash
# 按严格 v3 模型校验配置并提示非致命警告（校验失败时以退出码 1 退出）
hoyo-assistant check
hoyo-assistant check -c path/to/config.yaml --effective
hoyo-assistant format --no-backup
```

### 退出码（Exit Codes）

| 退出码 | 含义 |
|--------|------|
| `0` | 全部启用账号执行成功（或仅触发需要人工干预的验证码） |
| `1` | 全部账号执行失败、配置校验失败、或运行时出错 |
| `2` | 部分账号执行成功、部分账号失败 |

## 配置（v3 统一规范）

无需维护额外配置模板文件：直接运行 `hoyo-assistant` 或 `hoyo-assistant login` 即可自动创建最小可用的 `config.yaml`。顶层划分为全局开关（`enable`）、命名推送层（`push`）与平级账号列表（`accounts`）。v3 为严格校验模式，若检测到已废弃的顶层键（如 `cn`、`os`、`client`、`mihoyobbs`、`account`、`games`）或未知字段将直接报错提示迁移。

### 基础配置示例

```yaml
enable: true

push:
  enable: false
  error_only: false
  merge: true                     # true=同目标合并为 1 条汇总报告；false=逐账号分条发送
  block_keys: []
  default: [tg_main]              # 账号未单独配置 `push` 时继承此默认目标
  targets:                        # 同一种渠道可配置多套命名目标
    tg_main:
      type: telegram
      bot_token: "YOUR_BOT_TOKEN"
      chat_id: "YOUR_CHAT_ID"
    tg_friend:
      type: telegram
      bot_token: "OTHER_BOT_TOKEN"
      chat_id: "FRIEND_CHAT_ID"

accounts:
  - name: "国服大号"
    region: cn
    # push: 省略则继承 push.default（合入 tg_main 汇总）
    # 完整 Cookie 字符串（包含 stuid / stoken / mid 等；仅填 stuid=...;stoken=v2_...;mid=...; 也会自动换票补齐 Web Token）
    cookie: "your_full_cn_cookie"
    bbs:
      enable: true
      forums: [2, 5]              # 新游戏版块 ID（如 9=因缘精灵、10=星布谷地）自动同步
    games: [genshin, honkai_sr, zzz, planet]   # 可选: genshin / honkai_sr / zzz / honkai3rd / tears_of_themis / honkai2 / planet(星布谷地)
    cloud:
      genshin: ""
      zzz: ""

  - name: "国服小号"
    region: cn
    push: tg_friend               # 单独走 tg_friend 独立推送
    cookie: "your_full_cn_cookie_2"
    games: [genshin]

  - name: "国际服"
    region: os
    push: false                   # 显式静默，不推送
    cookie: "your_os_cookie"
    lang: "zh-cn"
    games: [honkai_sr, zzz]
```

### 国服 (`cn`) 与国际服 (`os`) 字段对比

| 类别 | 共用字段 | 仅 `region: cn` | 仅 `region: os` |
|------|----------|------------------|------------------|
| 基础与推送 | `name`、`enable`、`push`、`cookie`、`user_agent`、`cloud` | `device` | `lang` |
| 社区与游戏 | `games`、`custom_games` | `bbs`、`black_list` | — |

### 风控验证码滑块、补签与状态预检（可选）

- **交互式极验滑块**（`captcha_solver`）：默认 `mode: skip`（遇到 1034 风控立即熔断跳过，适合定时任务/服务器）。在本机交互终端运行若想自动解社区/游戏 1034，可在 `config.yaml` 顶层加：
  ```yaml
  captcha_solver:
    mode: browser    # 触发风控时自动打开浏览器弹极验滑块，手动滑一下即带 x-rpc-challenge 继续签到
    timeout: 180     # 等待滑块的秒数上限
  ```
  （仅建议本机交互式运行开启；CI/服务器建议保持 `skip` 或依赖失败推送人工介入。）
- **游戏补签**（`resign`）：国服账号下可设 `resign: true`（默认 `false`），在每日签到后会使用米游社当月免费补签次数尝试补签漏签天数。
- **只读状态预检**：运行 `hoyo-assistant status`（可加 `-a 国服-1` 过滤账号），只查询各游戏今日签到状态、累计天数、本月漏签天数与社区米游币状态，**不会触发任何签到动作**。
- **凭据失效告警**：当账号因 `stoken` / `cookie` 失效导致任务失败时，除常规执行报告外会额外单独发送一条高优先级告警推送。

### 兑换码、远程二维码推送与内置定时守护

- **全网自动兑换码发现与速报（零配置，区分国服/国际服）**
  - **国服专属源**：BetterGI 国服兑换码库（过滤 `[国际服]` 标题与已过期 `valid` 条目，支持中文码）+ 米游社官方前瞻直播接口（`event/miyolive` 自动发现当期官方直播间，拉取官方国服直播码与中文奖励文案）。
  - **国际服专属源**：`hoyo-codes.seria.moe`（服务端已验证 `status=OK` 的国际服有效码，覆盖原神/崩铁/绝区零/星布谷地）+ 备用源 `db.hashblen.com`。
  - **严格区服隔离与去重**：根据你配置里的账号区服（`cn`/`os`）分别拉取对应服务器的码——绝不会把国际服英文码推给国服。本地状态库 `logs/redeem_state.json` 分 `cn`/`os` 独立记录：**首次运行仅建立基线不刷屏**，之后只有新出现的码才推送一条标注【国服】或【国际服】的速报。
  - **冷启动不丢前瞻码**：首次建基线时，只有几十天有效期的普通常驻通用码（如 `STARRAILGIFT` 等）会静默入库不刷屏；而有效期仅 24~72 小时的**前瞻直播码/限时码会立刻推送**（避免过期浪费）。GitHub Actions 下已在 `test_run.yml` 中通过 `actions/cache` 自动持久化 `logs/redeem_state.json`，跨 Runner 重启依然能精准去重。无需手动填写兑换码。
- **扫码登录二维码推送到 Telegram**：执行 `hoyo-assistant login` 或自动触发扫码登录时，如果配置了 Telegram 推送目标，除了终端显示 ASCII 二维码外，还会**自动向 Telegram 发送一张清晰的二维码 PNG 图片**（走 `sendPhoto`），手机上直接用米游社 App 扫一扫即可登录。
- **内置定时守护 `daemon`**（适合 NAS、长期开机的小主机/VPS，无需配置系统 crontab）：
  ```bash
  # 默认每 24 小时执行一轮（启动时立即先跑一轮）
  hoyo-assistant daemon -c config.yaml

  # 固定间隔（秒）或 5 段 cron 表达式
  hoyo-assistant daemon -c config.yaml --interval 43200
  hoyo-assistant daemon -c config.yaml --cron "30 8 * * *"

  # 只定时跑指定账号，且启动时不立即执行首轮
  hoyo-assistant daemon -c config.yaml --cron "30 8 * * *" -a 国服-1 --no-run-now
  ```
  支持 Ctrl+C 优雅退出；定时任务每轮会自动重读配置文件，因此守护进程运行期间修改 `config.yaml` 下一轮即可生效。

### 环境变量

顶层开关与推送总配置支持环境变量覆盖：

```bash
export HOYO_ASSISTANT_ENABLE="true"
export HOYO_ASSISTANT_PUSH__ENABLE="true"
export HOYO_ASSISTANT_PUSH__ERROR_ONLY="false"
export HOYO_ASSISTANT_PUSH__MERGE="true"
```

## 运行时环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `HOYO_ASSISTANT_LOG_DIR` | `logs` | 日志输出目录 |
| `HOYO_ASSISTANT_LOG_ROTATION` | `10 MB` | 日志轮转大小 |
| `HOYO_ASSISTANT_LOG_RETENTION` | `1 week` | 日志保留时间 |
| `HOYO_ASSISTANT_CLI_OUTPUT` | `auto` | 输出模式 (rich/plain/auto) |
| `HOYO_ASSISTANT_LANGUAGE` | - | 强制界面语言 (zh_CN/en_US) |

## 开发

### 安装开发依赖

```bash
uv sync --extra dev
# 或 pip install -e ".[dev]"
```

### 运行测试

```bash
uv run pytest
```

### 代码检查

```bash
uv run ruff check .
uv run mypy src/
```

## 许可证

MIT License
