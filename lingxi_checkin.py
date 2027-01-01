#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WPS 灵犀（Lingxi）每日签到领智点 —— WangProject 版

接口与做法参考了 4 个 DSH 插件：
  mzhz666/dsh-plugin-lingxi（成长计划新接口）、hjf2687 / xinstart-1 / lenlanF 的 dsh-connect-lingxi
  （只发 wps_sid、旧版任务中心、双域名、幂等重查、错误分类）。

主路径（灵犀 2.0「成长计划 · 每日登录奖励」）：
  GET  /api/public/v1/growth_plan
  POST /api/public/v1/growth_plan/tasks/daily_check_in/claim
兜底（旧版任务中心）：
  GET  /api/public/v1/tasks?date=YYYY-MM-DD
  POST /api/public/v1/tasks/daily_check_in/claim?date=YYYY-MM-DD
余额：GET /api/public/v1/credits/balance

实测（2027-01）：
  * 只带 Cookie: wps_sid=... 就能调通 growth_plan / tasks / balance（kso_sid / uid 不是必需）；
  * lingxi.wps.cn 和 lingxi.kdocs.cn 两个域名都能用。
因此本脚本：
  * 凭据只要求 wps_sid（旧格式里的 kso_sid / uid / nickname 仍兼容）；
  * 优先用完整 Cookie（kso_sid + wps_sid + uid），遇到 401 自动降级为只带 wps_sid 再试；
  * 一个域名网络失败 / 5xx / 429 时换另一个域名重试；
  * 先查状态，只有 claimable 才发 POST；POST 失败再回查一次，确认已领到就按成功算。

环境变量:
  LINGXI_ACCOUNT        推荐：DSH 插件导出的 JSON（对象或数组，可多账号；每项只需 wps_sid）
  LINGXI_WPS_SID（必需）/ LINGXI_KSO_SID（可选）/ LINGXI_UID（可选）  单账号写法
  BOT_TOKEN / CHAT_ID   可选，复用 Telegram 通知
⚠️ 复用个人 Cookie 调私有接口有被 WPS 风控的可能（插件作者本人被封过），自行判断。
"""
import os
import sys
import json
import time
import logging
import argparse
from pathlib import Path
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests
from dotenv import load_dotenv

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("lingxi-checkin")

HOSTS = ("https://lingxi.wps.cn", "https://lingxi.kdocs.cn")
TZ_CN = timezone(timedelta(hours=8))
TIMEOUT = 20
RETRIES = 2          # 网络失败 / 5xx / 429 的额外重试轮数
DAILY_KEY = "daily_check_in"

RESULT_OK = "ok"
RESULT_ALREADY = "already_signed"
RESULT_LIMIT = "limit_reached"
RESULT_AUTH = "auth_expired"
RESULT_ERROR = "error"


class ApiError(Exception):
    pass


class AuthExpired(Exception):
    pass


def mask_uid(uid) -> str:
    s = str(uid or "")
    if not s:
        return ""
    if len(s) <= 4:
        return s[0] + "***"
    return s[:3] + "****" + s[-2:]


def cn_today() -> str:
    return datetime.now(TZ_CN).strftime("%Y-%m-%d")


def load_accounts():
    """读取凭据。每项只需要 wps_sid；kso_sid / uid / nickname 可选。"""
    load_dotenv()
    raw_items = []

    raw = (os.getenv("LINGXI_ACCOUNT") or "").strip()
    if raw:
        try:
            data = json.loads(raw)
        except ValueError as e:
            logger.error("LINGXI_ACCOUNT 不是合法 JSON: %s", e)
            sys.exit(1)
        if isinstance(data, dict):
            data = data.get("accounts") if isinstance(data.get("accounts"), list) else [data]
        if isinstance(data, list):
            raw_items.extend(data)

    if not raw_items:
        sid = (os.getenv("LINGXI_WPS_SID") or "").strip()
        if sid:
            raw_items.append({
                "wps_sid": sid,
                "kso_sid": (os.getenv("LINGXI_KSO_SID") or "").strip(),
                "uid": (os.getenv("LINGXI_UID") or "").strip(),
            })

    accounts = []
    for x in raw_items:
        if isinstance(x, str):
            x = {"wps_sid": x}
        if not isinstance(x, dict):
            continue
        wps = str(x.get("wps_sid") or x.get("sid") or "").strip()
        if not wps:
            continue
        accounts.append({
            "wps_sid": wps,
            "kso_sid": str(x.get("kso_sid") or "").strip(),
            "uid": str(x.get("uid") or "").strip(),
            "nickname": str(x.get("nickname") or x.get("note") or "").strip(),
        })

    if not accounts:
        logger.error(
            "缺少凭据：在仓库 Secrets 里设置 LINGXI_ACCOUNT（DSH 插件导出的 JSON 数组，每项至少要 wps_sid），"
            "或设置 LINGXI_WPS_SID。"
        )
        sys.exit(1)
    return accounts


def _json(resp):
    try:
        return resp.json()
    except ValueError:
        return None


def _is_unauthorized(resp, data) -> bool:
    return resp.status_code == 401 or (isinstance(data, dict) and data.get("result") == "UserUnauthorized")


def _err_msg(resp, data) -> str:
    if isinstance(data, dict):
        msg = data.get("hint") or data.get("msg")
        if msg:
            return str(msg)
    return "HTTP %s" % resp.status_code


def cookie_value(acct, full: bool) -> str:
    parts = []
    if full and acct.get("kso_sid"):
        parts.append("kso_sid=" + acct["kso_sid"])
    parts.append("wps_sid=" + acct["wps_sid"])
    if full and acct.get("uid"):
        parts.append("uid=" + acct["uid"])
    return "; ".join(parts)


def make_headers(acct, base: str, full: bool):
    return {
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "X-Client-Type": "wps-pc",
        "X-Client-Channel": "lingxiapp",
        "X-Biz-Type": "lingxi",
        "X-Client-Product": "lingxi",
        "X-Client-Language": "zh-CN",
        "User-Agent": "Lingxi/1.3.41",
        "Origin": base,
        "Referer": base + "/",
        "Cookie": cookie_value(acct, full),
    }


class LingxiClient:
    """一个账号一个实例：记住当前可用域名 & Cookie 形态。"""

    def __init__(self, acct, session=None):
        self.acct = acct
        self.session = session or requests.Session()
        self.host_idx = 0
        # 有 kso_sid 或 uid 才用“完整 Cookie”，否则一开始就只用 wps_sid
        self.full_cookie = bool(acct.get("kso_sid") or acct.get("uid"))

    def _once(self, method, base, path, params, body, full):
        return self.session.request(
            method, base + path,
            headers=make_headers(self.acct, base, full),
            params=params, json=body, timeout=TIMEOUT,
        )

    def call(self, method, path, params=None, body=None):
        """返回 (resp, data)。处理：双域名兜底 / 5xx/429 重试 / 401 降级到仅 wps_sid。"""
        last_err = None
        for attempt in range(RETRIES + 1):
            for hop in range(len(HOSTS)):
                idx = (self.host_idx + hop) % len(HOSTS)
                base = HOSTS[idx]
                try:
                    resp = self._once(method, base, path, params, body, self.full_cookie)
                except requests.RequestException as e:
                    last_err = e
                    continue
                data = _json(resp)
                if _is_unauthorized(resp, data):
                    if self.full_cookie and self.acct.get("kso_sid"):
                        # 降级：只带 wps_sid 再试一次
                        try:
                            resp = self._once(method, base, path, params, body, False)
                        except requests.RequestException as e:
                            last_err = e
                            continue
                        data = _json(resp)
                        if _is_unauthorized(resp, data):
                            raise AuthExpired("登录态已过期或无效（%s），请重新登录灵犀并更新 Secrets" % _err_msg(resp, data))
                        self.full_cookie = False
                    else:
                        raise AuthExpired("登录态已过期或无效（%s），请重新登录灵犀并更新 Secrets" % _err_msg(resp, data))
                if resp.status_code >= 500 or resp.status_code == 429 or (resp.status_code == 200 and data is None):
                    last_err = ApiError("HTTP %s: %s" % (resp.status_code, _err_msg(resp, data)))
                    continue
                self.host_idx = idx
                return resp, data
            if attempt < RETRIES:
                time.sleep(1.5 * (attempt + 1))
        if isinstance(last_err, AuthExpired):
            raise last_err
        if last_err:
            raise last_err
        raise ApiError("请求失败：没有可用域名")


def fetch_balance(client):
    try:
        resp, data = client.call("GET", "/api/public/v1/credits/balance")
        data = data if isinstance(data, dict) else {}
        if data.get("result") == "ok":
            return (data.get("data") or {}).get("total_balance")
    except Exception:  # noqa: BLE001 - 余额只是附带信息
        pass
    return None


def fetch_growth_plan(client):
    """返回 (plan_data | None, raw)。401 抛 AuthExpired。"""
    resp, data = client.call("GET", "/api/public/v1/growth_plan")
    if not isinstance(data, dict) or data.get("result") != "ok":
        return None, data
    if data.get("v7code") not in (0, None):
        return None, data
    d = data.get("data")
    if not isinstance(d, dict):
        return None, data
    if not all(isinstance(d.get(k), list) for k in ("login_reward", "tasks", "milestones")):
        return None, data
    return d, data


def claim_growth(client, task_key):
    resp, data = client.call("POST", "/api/public/v1/growth_plan/tasks/%s/claim" % quote(task_key, safe=""))
    data = data if isinstance(data, dict) else {}
    if resp.status_code >= 400 or data.get("result") not in (None, "", "ok"):
        raise ApiError("领取失败: %s" % _err_msg(resp, data))
    return data.get("data") or {}


def fetch_legacy_tasks(client, day):
    resp, data = client.call("GET", "/api/public/v1/tasks", params={"date": day})
    data = data if isinstance(data, dict) else {}
    if resp.status_code >= 400:
        raise ApiError("获取任务失败: %s" % _err_msg(resp, data))
    return data


def claim_legacy(client, task_key, day):
    resp, data = client.call(
        "POST",
        "/api/public/v1/tasks/%s/claim" % quote(task_key, safe=""),
        params={"date": day},
    )
    data = data if isinstance(data, dict) else {}
    if resp.status_code >= 400 or data.get("result") != "ok":
        raise ApiError("领取失败: %s" % _err_msg(resp, data))
    return data.get("data") or {}


def _fmt_expire(ts):
    try:
        n = int(float(ts))
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    if n > 10 ** 12:
        n //= 1000
    try:
        return datetime.fromtimestamp(n, TZ_CN).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return ""


def _with_balance(msg, balance):
    if balance is None:
        return msg
    return "%s（当前余额 %s 智点）" % (msg, balance)


def _find_login_item(plan):
    login = plan.get("login_reward") or []
    item = next((x for x in login if isinstance(x, dict) and x.get("task_key") == DAILY_KEY), None)
    if item is None:
        item = next((x for x in login if isinstance(x, dict) and x.get("status") == "claimable"), None)
    if item is None and login and isinstance(login[0], dict):
        item = login[0]
    return item


def _claimed_message(item):
    extra = ""
    reward = item.get("reward_amount")
    if reward not in (None, ""):
        extra = "，今日奖励 %s 智点" % reward
    exp = _fmt_expire(item.get("expires_at"))
    if exp:
        extra += "，到期 %s" % exp
    return "今日已签到" + extra


def checkin_one(client):
    """返回 (status, message)。"""
    plan, _raw = fetch_growth_plan(client)
    if plan is not None:
        item = _find_login_item(plan)
        if item is None:
            raise ApiError("成长计划里没有每日登录奖励条目")

        task_key = str(item.get("task_key") or DAILY_KEY)
        status = str(item.get("status") or "")
        reward = item.get("reward_amount")

        if status == "claimed":
            return RESULT_ALREADY, _with_balance(_claimed_message(item), fetch_balance(client))

        if status == "limit_reached":
            limit = item.get("free_monthly_reward_limit")
            msg = "本月签到额度已领满"
            if limit not in (None, ""):
                msg += "（体验版每月上限 %s 智点）" % limit
            return RESULT_LIMIT, _with_balance(msg, fetch_balance(client))

        if status == "claimable":
            try:
                data = claim_growth(client, task_key)
            except (ApiError, requests.RequestException) as e:
                # 幂等兜底：POST 可能已被上游处理（超时等），回查一次状态
                try:
                    plan2, _ = fetch_growth_plan(client)
                    item2 = _find_login_item(plan2) if plan2 else None
                    if item2 and str(item2.get("status") or "") == "claimed":
                        return RESULT_ALREADY, _with_balance(_claimed_message(item2), fetch_balance(client))
                except Exception:  # noqa: BLE001
                    pass
                raise e
            got = data.get("reward_amount", reward)
            msg = "签到成功"
            if got not in (None, ""):
                msg += "，+%s 智点" % got
            exp = _fmt_expire(data.get("expires_at") or item.get("expires_at"))
            if exp:
                msg += "（有效期至 %s）" % exp
            return RESULT_OK, _with_balance(msg, fetch_balance(client))

        raise ApiError("未知的签到状态: %s" % (status or "空"))

    # ── 旧版任务中心兜底 ──────────────────────────────────────────
    day = cn_today()
    data = fetch_legacy_tasks(client, day)
    d = data.get("data") or {}
    tasks = d.get("tasks") if isinstance(d.get("tasks"), list) else []
    task = next((x for x in tasks if isinstance(x, dict) and x.get("task_key") == DAILY_KEY), None)
    if task is None:
        raise ApiError("未找到每日签到任务（成长计划与旧版任务列表都不可用）")

    extra = task.get("extra") or {}
    days = extra.get("check_in_days") if isinstance(extra.get("check_in_days"), list) else []
    today_day = extra.get("today_day")
    entry = next((x for x in days if isinstance(x, dict) and str(x.get("day")) == str(today_day)), None)
    st = str((entry or {}).get("status") or "")

    if st == "claimed":
        return RESULT_ALREADY, _with_balance("今日已签到（旧版任务中心）", fetch_balance(client))

    if st in ("available", "") and task.get("status") != "claimed":
        # 优先用上游返回的当天日期（lenlanF 的做法），没有再用北京时间今天
        up_date = str((entry or {}).get("date") or "")
        if len(up_date) != 10 or up_date[4] != "-" or up_date[7] != "-":
            up_date = day
        try:
            got = claim_legacy(client, DAILY_KEY, up_date)
        except (ApiError, requests.RequestException) as e:
            # 幂等兜底：回查
            try:
                data2 = fetch_legacy_tasks(client, day)
                tasks2 = (data2.get("data") or {}).get("tasks") or []
                task2 = next((x for x in tasks2 if isinstance(x, dict) and x.get("task_key") == DAILY_KEY), None)
                if task2 and task2.get("status") == "claimed":
                    return RESULT_ALREADY, _with_balance("今日已签到（旧版任务中心）", fetch_balance(client))
            except Exception:  # noqa: BLE001
                pass
            raise e
        reward = got.get("reward_amount")
        msg = "签到成功"
        if reward not in (None, ""):
            msg += "，+%s 智点" % reward
        return RESULT_OK, _with_balance(msg + "（旧版任务中心）", fetch_balance(client))

    raise ApiError("今日签到不可用（任务状态: %s）" % (st or "未知"))


def send_telegram(text: str):
    token = (os.getenv("BOT_TOKEN") or "").strip()
    chat_id = (os.getenv("CHAT_ID") or "").strip()
    if not token or not chat_id:
        return
    try:
        requests.post(
            "https://api.telegram.org/bot" + token + "/sendMessage",
            data={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
            timeout=20,
        )
    except Exception as e:
        logger.warning("Telegram 推送失败: %s", e)


def build_parser():
    p = argparse.ArgumentParser(description="WPS 灵犀每日签到（智点）")
    p.add_argument("--result-file", type=str, help="签到结果写入的 JSON 文件")
    return p


def main():
    args = build_parser().parse_args()
    accounts = load_accounts()

    session = requests.Session()
    session.headers.update({"Accept-Encoding": "gzip, deflate"})

    rows = []
    for i, acct in enumerate(accounts, 1):
        label = acct["nickname"] or ("账号%s" % i)
        uid_s = mask_uid(acct["uid"])
        if uid_s:
            label += " " + uid_s
        logger.info("----- 账号 %s -----", label)
        client = LingxiClient(acct, session=session)
        try:
            status, message = checkin_one(client)
        except AuthExpired as e:
            status, message = RESULT_AUTH, str(e)
        except requests.RequestException as e:
            status, message = RESULT_ERROR, "网络请求异常: %s" % e
        except ApiError as e:
            status, message = RESULT_ERROR, str(e)
        except Exception as e:  # noqa: BLE001
            logger.exception("签到过程异常: %s", e)
            status, message = RESULT_ERROR, "签到过程异常: %s" % e

        logger.info("结果: %s (%s)", message, status)
        rows.append({"account": label, "status": status, "message": message})

    statuses = [r["status"] for r in rows]
    if RESULT_ERROR in statuses or RESULT_AUTH in statuses:
        overall = RESULT_AUTH if RESULT_AUTH in statuses else RESULT_ERROR
    elif RESULT_OK in statuses:
        overall = RESULT_OK
    elif RESULT_ALREADY in statuses:
        overall = RESULT_ALREADY
    elif RESULT_LIMIT in statuses:
        overall = RESULT_LIMIT
    else:
        overall = RESULT_ERROR

    summary = "；".join("%s: %s" % (r["account"], r["message"]) for r in rows)
    result = {
        "status": overall,
        "message": summary,
        "accounts": rows,
        "timestamp": datetime.now(TZ_CN).isoformat(timespec="seconds"),
    }

    logger.info("===== 签到结果 [%s]: %s =====", overall, summary)

    if args.result_file:
        p = Path(args.result_file)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    send_telegram("灵犀智点签到: %s (%s) %s" % (summary, overall, result["timestamp"]))

    if overall in (RESULT_ERROR, RESULT_AUTH):
        sys.exit(1)


if __name__ == "__main__":
    main()
