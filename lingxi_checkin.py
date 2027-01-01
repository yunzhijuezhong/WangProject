#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WPS 灵犀（Lingxi）每日签到领智点 —— WangProject 版

接口来自 DSH 插件 mzhz666/dsh-plugin-lingxi（lib/growth-plan.js、lib/index.js）：
灵犀 2.0 起签到改成「成长计划 · 每日登录奖励」：

  1. GET  https://lingxi.wps.cn/api/public/v1/growth_plan
        -> data.login_reward[] 里 task_key == "daily_check_in" 的条目
           status: claimable（可领）/ claimed（今日已签）/ limit_reached（本月额度已满）
  2. POST https://lingxi.wps.cn/api/public/v1/growth_plan/tasks/daily_check_in/claim
        -> data.reward_amount 本次智点、data.total_claimed_credits 累计、data.expires_at 过期时间
  余额：GET https://lingxi.wps.cn/api/public/v1/credits/balance -> data.total_balance

旧版任务中心兜底（账号还在老接口时）：
  GET  /api/public/v1/tasks?date=YYYY-MM-DD
  POST /api/public/v1/tasks/daily_check_in/claim?date=YYYY-MM-DD

凭据是灵犀网页版登录后的 Cookie：uid / kso_sid / wps_sid。
推荐直接用 DSH 插件「账号 → 导出账号」得到的 JSON，整段放进 GitHub Secret LINGXI_ACCOUNT；
也可以分别设置 LINGXI_UID / LINGXI_KSO_SID / LINGXI_WPS_SID。

⚠️ 这是复用个人 Cookie 调私有接口（与第三方插件同一路线），WPS 有风控封号的可能
   （该插件的作者本人账号曾被封过），能否接受风险请自行判断。

环境变量:
  LINGXI_ACCOUNT        推荐：插件导出的 JSON（单个对象或数组，可多账号）
  LINGXI_UID / LINGXI_KSO_SID / LINGXI_WPS_SID   单账号时也可用这三个
  BOT_TOKEN / CHAT_ID   可选，复用 Telegram 通知
"""
import os
import sys
import json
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

BASE = "https://lingxi.wps.cn"
TZ_CN = timezone(timedelta(hours=8))
TIMEOUT = 20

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
    """读取凭据。LINGXI_ACCOUNT 优先（可多账号），否则用 LINGXI_UID/... 单账号。"""
    load_dotenv()
    accounts = []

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
            for x in data:
                if isinstance(x, dict):
                    accounts.append(x)

    if not accounts:
        uid = (os.getenv("LINGXI_UID") or "").strip()
        kso = (os.getenv("LINGXI_KSO_SID") or "").strip()
        wps = (os.getenv("LINGXI_WPS_SID") or "").strip()
        if uid and kso and wps:
            accounts.append({"uid": uid, "kso_sid": kso, "wps_sid": wps})

    cleaned = []
    for x in accounts:
        uid = str(x.get("uid") or "").strip()
        kso = str(x.get("kso_sid") or "").strip()
        wps = str(x.get("wps_sid") or "").strip()
        if not (uid and kso and wps):
            continue
        cleaned.append({
            "uid": uid,
            "kso_sid": kso,
            "wps_sid": wps,
            "nickname": str(x.get("nickname") or x.get("note") or "").strip(),
        })

    if not cleaned:
        logger.error(
            "缺少凭据：在仓库 Secrets 里设置 LINGXI_ACCOUNT（DSH 插件导出的 JSON），"
            "或分别设置 LINGXI_UID / LINGXI_KSO_SID / LINGXI_WPS_SID。"
        )
        sys.exit(1)
    return cleaned


def make_headers(acct):
    h = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "X-Client-Type": "wps-pc",
        "X-Client-Channel": "lingxiapp",
        "X-Biz-Type": "lingxi",
        "X-Client-Product": "lingxi",
        "X-Client-Language": "zh-CN",
        "User-Agent": "Lingxi/1.3.41",
    }
    h["Cookie"] = "kso_sid=%s; wps_sid=%s; uid=%s" % (
        acct["kso_sid"], acct["wps_sid"], acct["uid"],
    )
    return h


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


def fetch_growth_plan(session, headers):
    """返回 (plan_data | None, raw_json | None)。401 抛 AuthExpired。"""
    resp = session.get(BASE + "/api/public/v1/growth_plan", headers=headers, timeout=TIMEOUT)
    data = _json(resp)
    if _is_unauthorized(resp, data):
        raise AuthExpired("登录态已过期或无效（%s），请重新登录灵犀并更新 Secrets" % _err_msg(resp, data))
    if resp.status_code >= 400 or not isinstance(data, dict) or data.get("result") != "ok":
        return None, data
    if data.get("v7code") not in (0, None):
        return None, data
    d = data.get("data")
    if not isinstance(d, dict):
        return None, data
    if not all(isinstance(d.get(k), list) for k in ("login_reward", "tasks", "milestones")):
        return None, data
    return d, data


def claim_growth(session, headers, task_key):
    url = BASE + "/api/public/v1/growth_plan/tasks/%s/claim" % quote(task_key, safe="")
    resp = session.post(url, headers=headers, timeout=TIMEOUT)
    data = _json(resp) or {}
    if _is_unauthorized(resp, data):
        raise AuthExpired("登录态已过期或无效（%s），请重新登录灵犀并更新 Secrets" % _err_msg(resp, data))
    result = data.get("result")
    if resp.status_code >= 400 or (result not in (None, "", "ok")):
        raise ApiError("领取失败: %s" % _err_msg(resp, data))
    return data.get("data") or {}


def fetch_legacy_tasks(session, headers, day):
    resp = session.get(BASE + "/api/public/v1/tasks", headers=headers, params={"date": day}, timeout=TIMEOUT)
    data = _json(resp) or {}
    if _is_unauthorized(resp, data):
        raise AuthExpired("登录态已过期或无效（%s），请重新登录灵犀并更新 Secrets" % _err_msg(resp, data))
    if resp.status_code >= 400:
        raise ApiError("获取任务失败: %s" % _err_msg(resp, data))
    return data


def claim_legacy(session, headers, task_key, day):
    url = BASE + "/api/public/v1/tasks/%s/claim" % quote(task_key, safe="")
    resp = session.post(url, headers=headers, params={"date": day}, timeout=TIMEOUT)
    data = _json(resp) or {}
    if _is_unauthorized(resp, data):
        raise AuthExpired("登录态已过期或无效（%s），请重新登录灵犀并更新 Secrets" % _err_msg(resp, data))
    if resp.status_code >= 400 or data.get("result") != "ok":
        raise ApiError("领取失败: %s" % _err_msg(resp, data))
    return data.get("data") or {}


def fetch_balance(session, headers):
    try:
        resp = session.get(BASE + "/api/public/v1/credits/balance", headers=headers, timeout=10)
        data = _json(resp) or {}
        if data.get("result") == "ok":
            return (data.get("data") or {}).get("total_balance")
    except requests.RequestException:
        pass
    return None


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


def checkin_one(session, acct):
    """返回 (status, message)。"""
    headers = make_headers(acct)

    plan, _raw = fetch_growth_plan(session, headers)
    if plan is not None:
        login = plan.get("login_reward") or []
        item = next((x for x in login if isinstance(x, dict) and x.get("task_key") == "daily_check_in"), None)
        if item is None:
            item = next((x for x in login if isinstance(x, dict) and x.get("status") == "claimable"), None)
        if item is None and login and isinstance(login[0], dict):
            item = login[0]
        if item is None:
            raise ApiError("成长计划里没有每日登录奖励条目")

        task_key = str(item.get("task_key") or "daily_check_in")
        status = str(item.get("status") or "")
        reward = item.get("reward_amount")

        if status == "claimed":
            extra = ""
            if reward not in (None, ""):
                extra = "，今日奖励 %s 智点" % reward
            exp = _fmt_expire(item.get("expires_at"))
            if exp:
                extra += "，到期 %s" % exp
            return RESULT_ALREADY, _with_balance("今日已签到" + extra, fetch_balance(session, headers))

        if status == "limit_reached":
            limit = item.get("free_monthly_reward_limit")
            msg = "本月签到额度已领满"
            if limit not in (None, ""):
                msg += "（体验版每月上限 %s 智点）" % limit
            return RESULT_LIMIT, _with_balance(msg, fetch_balance(session, headers))

        if status == "claimable":
            data = claim_growth(session, headers, task_key)
            got = data.get("reward_amount", reward)
            msg = "签到成功"
            if got not in (None, ""):
                msg += "，+%s 智点" % got
            exp = _fmt_expire(data.get("expires_at") or item.get("expires_at"))
            if exp:
                msg += "（有效期至 %s）" % exp
            return RESULT_OK, _with_balance(msg, fetch_balance(session, headers))

        raise ApiError("未知的签到状态: %s" % (status or "空"))

    # ── 旧版任务中心兜底 ──────────────────────────────────────────
    day = cn_today()
    data = fetch_legacy_tasks(session, headers, day)
    d = data.get("data") or {}
    tasks = d.get("tasks") if isinstance(d.get("tasks"), list) else []
    task = next((x for x in tasks if isinstance(x, dict) and x.get("task_key") == "daily_check_in"), None)
    if task is None:
        raise ApiError("未找到每日签到任务（成长计划与旧版任务列表都不可用）")

    extra = task.get("extra") or {}
    days = extra.get("check_in_days") if isinstance(extra.get("check_in_days"), list) else []
    today_day = extra.get("today_day")
    entry = next((x for x in days if isinstance(x, dict) and str(x.get("day")) == str(today_day)), None)
    st = str((entry or {}).get("status") or "")

    if st == "claimed":
        return RESULT_ALREADY, _with_balance("今日已签到（旧版任务中心）", fetch_balance(session, headers))
    if st in ("available", "") and task.get("status") != "claimed":
        got = claim_legacy(session, headers, "daily_check_in", day)
        reward = got.get("reward_amount")
        msg = "签到成功"
        if reward not in (None, ""):
            msg += "，+%s 智点" % reward
        return RESULT_OK, _with_balance(msg + "（旧版任务中心）", fetch_balance(session, headers))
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
    for acct in accounts:
        label = (acct["nickname"] + " " if acct["nickname"] else "") + mask_uid(acct["uid"])
        logger.info("----- 账号 %s -----", label)
        try:
            status, message = checkin_one(session, acct)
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
