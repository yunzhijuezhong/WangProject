# 项目配置教程

## 1. 点击 Star 和 Fork 这个项目

视频教程：https://youtu.be/HjECaEIH4_s

### 1.1 点击 Star

点个Star支持一下，非常感谢！

### 1.2 Fork 项目

- **步骤**：
    1. 打开该项目的 GitHub 页面。
    2. 在页面右上角，点击 **Fork** 按钮。
    3. 选择你要 Fork 到的 GitHub 账户或组织。

---

## 2. 配置环境变量

### 2.1 在 GitHub 中设置 Secrets（环境变量）

为了让 CI/CD 流程使用敏感信息（如 `BOT_TOKEN`, `CHAT_ID`, `USER1`, `PASS1` 等），我们使用 GitHub 的 **Secrets** 功能存储环境变量，这样可以安全地管理配置。

- **步骤**：
    1. 打开你的 GitHub 仓库页面。
    2. 点击页面右上角的 **Settings** 按钮。
    3. 在左侧菜单栏找到 **Secrets and variables**，点击 **Actions**。
    4. 点击 **New repository secret** 按钮，添加以下 Secrets：
        - `BOT_TOKEN`：你的 Bot Token。
        - `CHAT_ID`：你的 Chat ID。
        - `USER1`, `USER2`, `USER3`（根据需要添加）：第一个、第二个、第三个用户的用户名（如邮件地址）。
        - `PASS1`, `PASS2`, `PASS3`（根据需要添加）：与上述用户对应的密码。

> **注意**：Secrets 一旦设置好后，GitHub Actions 会自动读取它们，无需手动在每次提交时修改代码，但是在工作流中只配置了2个账户，所以需要添加更多账户的话，请手动修改yaml文件。

### 2.2 在 GitHub Actions 中引用环境变量

GitHub Actions 会自动加载你设置在 **Secrets** 中的环境变量，你可以在 `.yaml` 文件中通过 `${{ secrets.<secret_name> }}` 的方式引用这些环境变量。

#### 如果需要添加更多账户请手动修改.github/workflows/69yuncheckin.yaml文件的如下内容

```yaml
jobs:
  yun69:
    runs-on: ubuntu-latest
    env:
      BOT_TOKEN: ${{ secrets.BOT_TOKEN }}
      CHAT_ID: ${{ secrets.CHAT_ID }}        # 这里设置可以用于多个账户
      USER1: ${{ secrets.USER1 }}            # 用户1
      PASS1: ${{ secrets.PASS1 }}            # 密码1
      USER2: ${{ secrets.USER2 }}            # 用户2
      PASS2: ${{ secrets.PASS2 }}            # 密码2
      # 可以继续扩展更多用户和密码，例如
      USER3: ${{ secrets.USER3 }}            # 用户3
      PASS3: ${{ secrets.PASS3 }}            # 密码3
      USER4: ${{ secrets.USER4 }}            # 用户4
      PASS4: ${{ secrets.PASS4 }}            # 密码4
```

### 2.3 手动运行工作流，后续每天都会自动运行

---

## 3. 冲上云霄（vpnpn.com）每日自动签到

与 69云、灵犀合并在同一个工作流 `.github/workflows/69yuncheckin.yaml` 里，作为独立 job `vpnpn` 与 69云 job `yun69`、灵犀 job `lingxi` **并行运行**；脚本与依赖仍然各自独立，互不影响。

### 涉及文件

| 文件 | 作用 |
|---|---|
| `vpnpn_checkin.py` | 签到脚本：纯 HTTP 接口登录 → 拉验证码 → OCR 识别 → 提交签到。已不需要 Playwright 浏览器 |
| `requirements-vpnpn.txt` | 该脚本单独使用的依赖（requests / ddddocr / pillow / python-dotenv），不污染 69云的 `requirements.txt` |
| `.github/workflows/69yuncheckin.yaml` | 合并后的工作流：`yun69`（69云）+ `vpnpn`（冲上云霄）+ `lingxi`（灵犀智点）三个 job；每天 UTC 0:01（北京 8:01）触发，其中冲上云霄 job 带 0~60 分钟随机延迟、灵犀 job 带 0~15 分钟随机延迟（仅定时触发时生效） |

> 原来的独立工作流 `.github/workflows/vpnpn-checkin.yml` 已并入 `69yuncheckin.yaml` 并删除。

### 签到原理（接口从站点前端 JS 逆向核对）

1. `POST /api/user/login` 登录拿 token；
2. `GET /captcha` 拉验证码（透明背景 PNG，脚本会先压白再交给 ddddocr 识别）；
3. `GET /api/user/sign?v=<验证码>` 提交签到，返回获得的流量字节数。

验证码用 ddddocr 的默认模型 + beta 模型各识别一次，两个结果一致才提交，
不一致就换一张重抽（最多 30 轮 / 提交 6 次 / 150 秒内），抽不到一致结果时
用默认模型的结果兜底提交。实测识别可用，失败时会自动重试。

### 需要新增的 Secrets

在 Settings → Secrets and variables → Actions 中新增：

| Secret | 说明 |
|---|---|
| `VPNPN_USERNAME` | 冲上云霄登录用户名 |
| `VPNPN_PASSWORD` | 冲上云霄登录密码 |

可选复用已有的 `BOT_TOKEN`、`CHAT_ID` 接收 Telegram 签到结果通知；没有则只写 Actions Summary 和 Artifact。

### 运行与查看结果

1. 进入 Actions → 「每日签到（69云 + 冲上云霄 + 灵犀智点）」→ Run workflow 手动触发一次，`yun69`、`vpnpn`、`lingxi` 三个 job 会同时开始。
2. 看运行日志里的「签到结果: ...」与 Summary 表格；Artifact `vpnpn-checkin-result` 里有 `result.json`。
3. `status` 取值：`ok` 成功 / `already_signed` 今日已签 / `captcha_failed` 验证码识别失败（次日自动重跑即可，连续失败看日志）/ `error` 登录或接口异常。

### 可调项

- 站点地址默认 `https://my.vpnpn.com`；如在 workflow 的 `env` 中加 `VPNPN_BASE: https://vpnpn.com` 可切换。
- 重抽轮数 / 提交次数 / 时间预算在 `vpnpn_checkin.py` 顶部的 `MAX_ROUNDS`、`MAX_SUBMIT`、`TIME_BUDGET`。
- 运行时间：`.github/workflows/69yuncheckin.yaml` 的 cron（UTC `1 0` = 北京时间 8:01）加脚本前 0~60 分钟随机延迟（仅 schedule 触发时延迟，手动触发立即执行）。

---

## 4. WPS 灵犀（灵犀智点）每日自动签到

脚本：`lingxi_checkin.py`；依赖：`requirements-lingxi.txt`（requests / python-dotenv）；工作流：`.github/workflows/69yuncheckin.yaml` 里的 job `lingxi`。

> ⚠️ **风险提示**：这个脚本是复用你灵犀网页版的登录 Cookie 去调私有接口（和社区 DSH 插件 `mzhz666/dsh-plugin-lingxi` 同一条路线），
> WPS 有风控封号的可能（插件作者本人账号曾被封过）。Cookie 等同于账号密码，只放在 GitHub Secrets 里，不要外传。

### 签到原理

灵犀 2.0 起签到改为「成长计划 · 每日登录奖励」：

1. `GET https://lingxi.wps.cn/api/public/v1/growth_plan` → 找 `login_reward[]` 里 `task_key == "daily_check_in"` 的条目（`status`：`claimable` / `claimed` / `limit_reached`）；
2. 可领时 `POST /api/public/v1/growth_plan/tasks/daily_check_in/claim`；
3. 再用 `GET /api/public/v1/credits/balance` 读一下余额写进日志和通知。

账号如果还在旧版任务中心，脚本会自动兜底走 `/api/public/v1/tasks?date=...` 和 `/api/public/v1/tasks/daily_check_in/claim?date=...`。

### 容错设计（借鉴 3 个 dsh-connect-lingxi 项目）

- **只依赖 wps_sid**：优先带 `kso_sid + wps_sid + uid` 完整 Cookie；如果 401（比如 kso_sid 过期）自动降级成只带 `wps_sid` 重试。
- **双域名兜底**：`lingxi.wps.cn` 网络失败 / 5xx / 429 时自动换 `lingxi.kdocs.cn`，并在本次运行内记住可用域名。
- **瞬时错误重试**：网络异常 / 5xx / 429 最多重试 2 轮（退避 1.5s、3s）。
- **幂等**：先读状态，只有 `claimable` 才发领取 POST；POST 失败会回查一次状态，若其实已到账就按成功或已签处理。
- **旧接口日期**：旧版任务中心的 `?date=` 优先用上游返回的当天日期，而不是本地日期。

体验版每天 100 智点、每月上限 1500，订阅用户每天 200 无月度上限，领取后 31 天有效（以官方为准）。

### 需要新增的 Secrets

**方式 A（推荐）**：在 DSH 插件「账号」页点「导出账号」，得到一段 JSON（`[{"uid":"...","kso_sid":"...","wps_sid":"...", ...}]`），整段填进：

> 实际只需要每项带 **`wps_sid`** 就行（`kso_sid` / `uid` / `nickname` 可选；实测只带 `wps_sid` 即可调通 `growth_plan`）。手写更短的版本也可以：
> ```json
> [{"wps_sid":"第一个号的wps_sid","nickname":"主号"},{"wps_sid":"第二个号的wps_sid","nickname":"任诺恬"}]
> ```

| Secret | 说明 |
|---|---|
| `LINGXI_ACCOUNT` | 插件导出的账号 JSON（单个对象或数组，支持多账号） |

**方式 B**：分别填三个：

| Secret | 说明 |
|---|---|
| `LINGXI_WPS_SID` | Cookie `wps_sid` 的值（必需） |
| `LINGXI_UID` | 灵犀账号的 uid（可选） |
| `LINGXI_KSO_SID` | Cookie `kso_sid` 的值（可选） |

`BOT_TOKEN` / `CHAT_ID` 复用已有即可；`LINGXI_ACCOUNT` 和方式 B 同时存在时以 `LINGXI_ACCOUNT` 为准。

Cookie 是从浏览器（已登录灵犀网页版）或本机灵犀客户端导出的；过期后日志会显示 `auth_expired`，重新登录再更新 Secrets 即可。

### 结果状态

| status | 含义 |
|---|---|
| `ok` | 签到成功（日志里有 +智点 数、余额、有效期） |
| `already_signed` | 今日已签到 |
| `limit_reached` | 本月体验版签到额度已领满（1500 智点） |
| `auth_expired` | Cookie 失效 / 无权限，需要重新登录更新 Secrets |
| `error` | 其他错误（看日志） |

### 运行

- 每天 UTC 0:01（北京 8:01）随主工作流一起跑；`lingxi` job 在定时触发时会先随机延迟 0~15 分钟。
- 手动：Actions → 「每日签到（69云 + 冲上云霄 + 灵犀智点）」→ Run workflow。
- 想换时间：改 `.github/workflows/69yuncheckin.yaml` 的 cron（注意 GitHub 用 UTC）。
