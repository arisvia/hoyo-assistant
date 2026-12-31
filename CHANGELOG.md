# Changelog

所有显著变更记录于此。格式基于 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本遵循[语义化版本](https://semver.org/lang/zh-CN/)。

## [1.1.0] - 2026-12-31

### Added
- **新游戏支持「星布谷地」（国服 `planet`）**：内置官方 Luna 签到接口（`act_id` / `hyg` 请求头 / 中文名称与称呼本地化），可直接在 `games` 列表中加入 `planet`。
- **交互式浏览器极验滑块（`captcha_solver`）**：新增 `captcha_solver.mode: browser`（默认 `skip`）。在交互终端遇到米游社或游戏 `1034` 风控时，通过 `createVerification` / `verifyVerification` 流程自动唤起本地浏览器极验窗口，人工滑块后携带 `x-rpc-challenge` 自动重试完成签到，无需第三方打码平台。
- **只读状态预检 `status`**：新增 `hoyo-assistant status`（支持 `-a` 过滤），仅查询社区米游币、各游戏今日签到状态、累计签到天数及当月漏签天数，不触发任何签到动作。
- **内置定时守护 `daemon`**：新增 `hoyo-assistant daemon`（支持 `--interval` 秒级间隔与 `--cron` 五段表达式、`-a` 账号过滤、`--no-run-now`），每轮自动热加载配置并带小幅随机错峰，适用于 NAS / 常驻主机。
- **全网自动兑换码速报**：零配置自动聚合国服（米游社官方前瞻直播 `event/miyolive` + BetterGI 国服库，过滤国际服与过期条目）与国际服（已验证 `status=OK` 的 `hoyo-codes.seria.moe`）有效兑换码；通过 `logs/redeem_state.json` 分区持久化去重，仅向推送目标发送对应区服的新码速报（冷启动对 48 小时短效前瞻码仍会即时提醒）。
- **凭据失效独立告警推送**：当账号因 `stoken` / `cookie` 鉴权失效（结构化 `auth_error` 标记）导致任务失败时，除常规执行报告外额外发送一条高优先级告警推送。
- **扫码登录二维码推送至 Telegram**：非交互终端或开启推送触发扫码登录时，自动生成 PNG 二维码并通过 Telegram `sendPhoto` 发送，支持手机直接扫码。

### Changed
- **米游社社区签到单次全局打卡**：按米游社当前账号全局打卡机制只向主版块发送一次签到请求，不再循环多个版块重复请求；任务状态查询与游戏 Luna 请求改用最小化 `cookie_token_v2` 三件套。
- **请求画像与签名对齐**：米游社版本更新至 `2.121.0`，App 网络请求 UA 改为标准移动端 UA，`x-rpc-sys_version` 根据设备 UA 中的 Android 版本动态映射（如 Android 15 → 35）；国服游戏签到统一使用官方 `/event/luna/<game>/` 路径与 X6 DS2 带 body 签名。
- **补签支持（`resign`）**：国服账号可配置 `resign: true`（默认 `false`），按当月剩余免费补签次数尝试补签漏签天数。
- **依赖与 CI 更新**：升级 `uv.lock` 中 20+ 依赖包；GitHub Actions 全面使用最新版本（`actions/cache@v6` 等）并在 `test_run.yml` 中通过 `actions/cache` 跨 Runner 持久化兑换码去重状态。

### Fixed
- **长期 `stoken` 误删保护**：换票或任务查询遇到临时错误（如 `-500`）时不再清空长期 `stoken`；修正仅在明确鉴权失效时清理凭据的逻辑；修正「已有旧 V1 `cookie_token` 跳过补票」导致 `cookie_token_v2` 无法补全的问题；补充 5 分钟换票冷却与异步锁避免重复刷 Passport 接口。
- **配置原子写入与环境变量安全**：配置保存改为临时文件 + `os.replace` 原子替换；重新加载失败时保留环境变量覆盖记录，防止环境变量密钥落盘或覆盖错误文件。
- **游戏签到状态与风控判定准确性**：`retcode=1034` 统一识别为验证码状态（`had_captcha`），不再误报普通失败或盲目重试 3 次；游戏级异常隔离避免单个游戏报错丢失整账号结果；修正日志中将角色昵称/玩家称号混入游戏名与 UID 的排版错位。
- **HTTP Cookie Jar 污染与跨循环复用**：显式指定 `Cookie` 请求头时不再被 session 自动累积的 `Set-Cookie` 污染（解决重复 `ltoken_v2` 导致 `-500001` 的问题）；修复跨事件循环复用 HTTP session 时旧 TLS transport 报错；凭证与 URL 查询参数日志脱敏防泄露。

## [1.0.0] - 2026-11-25

### Breaking
- **统一 v3 配置模型（无历史兼容包袱）**：废弃旧版双配置文件与顶层键（`cn`、`os`、`client`、`mihoyobbs`、`account`、`games`），若检测到旧版顶层键将直接拒绝加载并提示迁移；单份 `config.yaml` / `config.yml` 内仅保留顶层 `enable`、`push` 与平级 `accounts` 列表（`region: cn | os`），每个账号仅需单一 `cookie` 字段。
- **配置格式自动初始化与零模板化**：移除静态配置模板与 `template` 子命令、移除旧 `--multi` 运行参数；首次运行 `hoyo-assistant` 或 `hoyo-assistant login` 时自动生成极简 `config.yaml`。
- **推送模型收敛**：`push.targets` 采用按 `type` 区分的 21 种强类型通道与命名引用调度（`push.default` + 账号级 `push`），移除多余的 `WinToastPushTarget.enable` 开关与 `setting.config_raw` / `setting.path` 冗余全局状态。

### Added
- **终端扫码登录与无感续期（国服 & 云原神）**：新增 `hoyo-assistant login` 子命令及交互终端 10 秒自动扫码兜底（支持 `--scope all|bbs|cloud`、`--account`、`--name`、`--timeout` 及 `--no-qr`），支持按扫码 UID 自动覆盖更新同一账号凭据并杜绝重复条目；非交互环境（CI / Docker / `server` 调度）自动跳过扫码弹窗。
- **账号概览命令 `list`**：新增 `hoyo-cli list`（支持 `-c/--config`），安全展示全部账号的 `region#idx`、名称、启用状态、启用任务、脱敏凭据状态及解析后的推送目标。
- **新游戏与版块扩展**：米游社社区支持从在线游戏列表接口自动同步未知 `bbs.forums` 版块 ID；新增国服/国际服自定义活动扩展能力（`custom_games`）与国服/国际服云绝区零签到支持。
- **CLI 与服务端能力增强**：新增 `-V/--version`、共享日志参数（`--log-level`、`--log-dir`、`--no-log`）、`server` 调度参数（`-c/--config`、`--interval`、`--daemon` 守护模式），以及配置校验非致命警告检查（`check` / `collect_config_warnings`）和非零退出码约定。

### Changed
- **统一单账号与多账号执行引擎**：将原有分散执行入口收口为 `runner.executor`（`run_accounts` / `run_account`），统一账号隔离生命周期、公共 HTTP GET 缓存复用（`clear_cache(include_public=False)`）及状态汇总。
- **米游社验证码早期熔断**：当某轮论坛签到全部触发验证码（`1034`）且 0 成功、无非验证码错误时，立即跳过第 2 轮重试与多余任务查询及等待。
- **CLI 与缓存加载收敛**：根命令及所有子命令的 `-c/--config` 统一收敛至 `args.config`，子命令前后传参行为一致；`login` 新建配置及 `run_accounts` 同路径复用时跳过重复读取 YAML，`server` 周期调度通过 `force_reload=True` 支持配置热更新。
- **公共常量与工具函数收口**：将布尔环境变量解析、TTY/Rich 检测、Cookie 解析与标准化排版、`User-Agent` 规范化、Cookie 字段表及推送默认地址集中收敛至 `core/constants.py` 与 `core/tools.py`。

### Fixed
- **凭据与环境变量隔离**：修复 `use_env=True` 时可能绕过严格顶层 Schema 校验的问题；保存配置时自动还原 `HOYO_ASSISTANT_*` 环境变量与运行时覆盖，防止环境变量被误写回 `config.yaml`。
- **Cookie 误清与任务异常判定**：修复米游社任务列表接口 `-100` 时误删完整 Cookie 导致游戏签到连带失效的问题（改为仅清理 `stoken`）；引入结构化 `TaskReport`，修正云游戏与国际服签到失败被吞为成功、以及部分非验证码错误被误判为触发验证码的问题；修复账号列表接口 `-100` 无穷递归风险。
- **HTTP 客户端、终端输出与推送稳定性**：修复 429 最终重试返回空响应、缓存 `MockResponse` 异步上下文退出、`default_qr_printer`/`cli_print` 中 ANSI 二维码渲染与 Rich 方括号转义、以及推送信道 HTTP `>= 400` 漏判、Telegram API 前缀、钉钉签名分隔符和 SMTP 资源释放问题；修复文件日志在仅导入模块时过早创建的问题。

### Removed
- **废弃模板与旧 runner 目录**：移除 `config/config.yaml.template`、`core/captcha.py`、`runner/single_account.py` 与 `runner/multi_account.py`。
