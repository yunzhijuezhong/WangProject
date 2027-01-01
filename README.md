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
  build:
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

与 69云互不影响，独立脚本、独立依赖、独立工作流。

### 涉及文件

| 文件 | 作用 |
|---|---|
| `vpnpn_checkin.py` | 签到脚本：Playwright 无头 Chromium 登录控制台 → 点「每日签到」→ ddddocr 识别图形验证码 → 提交 |
| `requirements-vpnpn.txt` | 该脚本单独使用的依赖（playwright / ddddocr / python-dotenv / requests），不污染 69云的 `requirements.txt` |
| `vpnpn-checkin.workflow.yml` | 工作流模板。**需复制到 `.github/workflows/vpnpn-checkin.yml` 才会生效**（本仓库的自动提交权限改不了 workflows 目录，请用网页手动创建） |

### 一次性配置步骤

1. **添加 Secrets**：Settings → Secrets and variables → Actions → New repository secret，新增两个：
   - `VPNPN_USERNAME`：冲上云霄登录用户名
   - `VPNPN_PASSWORD`：冲上云霄登录密码

   `BOT_TOKEN`、`CHAT_ID` 复用 69云那套即可，用于接收 Telegram 签到通知；不设也能跑。
2. **创建工作流文件**：仓库网页 → Add file → Create new file → 文件名填 `.github/workflows/vpnpn-checkin.yml` → 把根目录 `vpnpn-checkin.workflow.yml` 的内容整段粘贴进去 → Commit。
3. **手动跑一次**：Actions → 「冲上云霄每日签到」→ Run workflow。
4. 查看运行日志中的「签到结果: ...」和 Summary 表格；Artifact `vpnpn-checkin-result` 里有 `result.json` 和失败时的 `debug-screenshot-*.png`。

### 结果状态

| status | 含义 | 处理 |
|---|---|---|
| `ok` | 签到成功 | 无 |
| `already_signed` | 今日已签到 | 无 |
| `captcha_failed` | 验证码识别失败或验证码错误 | 重跑；连续失败看 `debug-screenshot-error-captcha-*.png` |
| `error` | 登录失败或页面元素对不上 | 看 `debug-screenshot-*.png`，可能站点改版需要更新选择器 |

### 可调项

- 站点地址默认 `https://my.vpnpn.com`（`vpnpn.com` 与 `my.vpnpn.com` 目前返回同一面板）；如在 workflow 的 `env` 中加 `VPNPN_BASE: https://vpnpn.com` 可切换。
- 验证码重试次数：`vpnpn_checkin.py` 中的 `MAX_CAPTCHA_RETRIES`（默认 3）。
- 运行时间：`.github/workflows/vpnpn-checkin.yml` 的 cron（UTC `0 0` = 北京时间 8:00）加脚本前 0~60 分钟随机延迟。
