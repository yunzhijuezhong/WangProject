#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
冲上云霄 (vpnpn.com / my.vpnpn.com) 每日自动签到 —— WangProject 独立工作流版

原理:
  Playwright 无头 Chromium 打开控制台 -> 账号密码登录 -> 点击「每日签到」
  -> ddddocr 识别图形验证码 -> 提交 -> 解析结果。

基于 jasonzeong/vpnpn-auto-checkin-v2 改写，额外做了:
  - 复用仓库已有的 BOT_TOKEN / CHAT_ID 推送 Telegram 通知(可选)
  - 日志和结果文件里的账号做脱敏处理(仓库是公开的)
  - 可用 VPNPN_BASE 环境变量切换站点域名(默认 https://my.vpnpn.com)

环境变量:
  VPNPN_USERNAME  登录用户名(必填, 放在 GitHub Secrets)
  VPNPN_PASSWORD  登录密码(必填, 放在 GitHub Secrets)
  VPNPN_BASE      站点地址(可选, 默认 https://my.vpnpn.com)
  BOT_TOKEN / CHAT_ID  Telegram 推送(可选)
"""
import os
import sys
import json
import logging
import argparse
from pathlib import Path
from datetime import datetime

import requests
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("vpnpn-checkin")

BASE_URL = os.getenv("VPNPN_BASE", "https://my.vpnpn.com").rstrip("/")
LOGIN_URL = BASE_URL + "/login"
DASHBOARD_URL = BASE_URL + "/dashboard"

RESULT_OK = "ok"
RESULT_ALREADY = "already_signed"
RESULT_CAPTCHA_FAILED = "captcha_failed"
RESULT_ERROR = "error"
MAX_CAPTCHA_RETRIES = 3


def mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 4:
        return value[0] + "***"
    return value[:3] + "****" + value[-3:]


def load_credentials():
    load_dotenv()
    username = os.getenv("VPNPN_USERNAME")
    password = os.getenv("VPNPN_PASSWORD")
    if not username or not password:
        logger.error("缺少登录凭据: 请设置仓库 Secrets VPNPN_USERNAME / VPNPN_PASSWORD")
        sys.exit(1)
    return username.strip(), password


def safe_click(page, locator, timeout: int = 8000) -> bool:
    try:
        locator.wait_for(state="visible", timeout=timeout)
        locator.click()
        page.wait_for_timeout(500)
        return True
    except Exception as e:
        logger.warning("点击元素失败 (timeout=%sms): %s", timeout, e)
        return False


def save_debug_screenshot(page, step_name: str):
    try:
        path = "debug-screenshot-" + step_name + ".png"
        page.screenshot(path=path, full_page=True)
        logger.info("调试截图已保存: %s", path)
    except Exception as e:
        logger.warning("保存调试截图失败: %s", e)


def solve_captcha(page):
    ocr = None
    try:
        import ddddocr

        ocr = ddddocr.DdddOcr()
        captcha_img = page.locator('img[alt="captcha"]')
        captcha_img.wait_for(state="visible", timeout=10000)
        page.wait_for_timeout(500)
        screenshot_bytes = captcha_img.screenshot()
        result = ocr.classification(screenshot_bytes)
        if not result or not str(result).strip():
            logger.warning("OCR 未能识别出验证码")
            return None
        logger.info("验证码识别结果: '%s'", str(result).strip())
        return str(result).strip()
    except ImportError:
        logger.error("ddddocr 未安装，请运行: pip install -r requirements-vpnpn.txt")
        return None
    except Exception as e:
        logger.error("验证码识别异常: %s", e)
        return None
    finally:
        if ocr is not None:
            try:
                del ocr
            except Exception:
                pass


def login(page) -> bool:
    username, password = load_credentials()
    logger.info("登录账号: %s", mask(username))

    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_load_state("load", timeout=15000)
    logger.info("当前页面 URL: %s", page.url)

    try:
        page.get_by_placeholder("Username").fill(username)
    except Exception as e:
        logger.warning("get_by_placeholder 填写用户名失败: %s，尝试备用定位", e)
        page.fill('input[placeholder*="Username"], input[name*="user"], input[type="text"]', username)

    try:
        page.get_by_placeholder("Password").fill(password)
    except Exception as e:
        logger.warning("get_by_placeholder 填写密码失败: %s，尝试备用定位", e)
        page.fill('input[placeholder*="Password"], input[name*="pass"], input[type="password"]', password)

    try:
        page.get_by_role("button", name="登录").click(timeout=10000)
    except Exception as e:
        logger.warning("get_by_role 定位登录按钮失败: %s", e)
        try:
            page.locator("button:has-text('登录')").click(timeout=10000)
        except Exception as e2:
            logger.warning("CSS 定位也失败: %s", e2)
            page.evaluate("document.querySelector('button[type=\"submit\"], button:not([disabled])').click()")

    try:
        page.wait_for_url("**/dashboard**", timeout=15000)
    except Exception:
        page.wait_for_timeout(3000)

    if "/dashboard" in page.url:
        logger.info("登录成功")
        return True

    logger.error("登录失败，当前页面: %s", page.url)
    save_debug_screenshot(page, "error-login-failed")
    return False


def perform_checkin(page) -> str:
    logger.info("===== 开始签到流程 =====")

    page.goto(DASHBOARD_URL, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_load_state("load", timeout=15000)
    logger.info("当前页面 URL: %s", page.url)

    if "/login" in page.url:
        logger.info("检测到未登录，执行登录...")
        save_debug_screenshot(page, "before-login")
        if not login(page):
            save_debug_screenshot(page, "login-failed")
            return RESULT_ERROR
        save_debug_screenshot(page, "after-login")
    else:
        logger.info("已登录状态，继续...")

    dialog_btn = page.get_by_role("button", name="我知道了")
    if safe_click(page, dialog_btn, timeout=3000):
        logger.info("已关闭通知弹窗")
        page.wait_for_timeout(1000)

    pro_mode = page.locator("text=进入专业模式").first
    if safe_click(page, pro_mode, timeout=3000):
        logger.info("已选择专业模式")
        page.wait_for_timeout(1500)

    try:
        dialog_btn = page.get_by_role("button", name="我知道了")
        if dialog_btn.is_visible(timeout=1000):
            dialog_btn.click(force=True, timeout=2000)
            logger.info("已关闭第二个通知弹窗")
            page.wait_for_timeout(1000)
    except Exception:
        pass

    logger.info("寻找签到入口...")
    checkin_entry = page.locator("text=每日签到").first
    if not safe_click(page, checkin_entry, timeout=5000):
        logger.error("找不到签到入口元素")
        save_debug_screenshot(page, "error-no-checkin-entry")
        return RESULT_ERROR
    logger.info("已点击每日签到，等待签到弹窗...")
    page.wait_for_timeout(1500)

    logger.info("识别验证码...")
    captcha_text = None
    for attempt in range(MAX_CAPTCHA_RETRIES):
        captcha_text = solve_captcha(page)
        if captcha_text:
            break
        logger.warning("验证码第 %s 次识别失败，刷新验证码后重试...", attempt + 1)
        captcha_img = page.locator('img[alt="captcha"]')
        if captcha_img.is_visible():
            captcha_img.click()
            page.wait_for_timeout(1500)

    if not captcha_text:
        logger.error("验证码识别失败(已重试 %s 次)", MAX_CAPTCHA_RETRIES)
        save_debug_screenshot(page, "error-captcha-failed")
        return RESULT_CAPTCHA_FAILED

    logger.info("输入验证码: %s", captcha_text)
    captcha_input = page.locator('input[placeholder="请输入验证码"]')
    if captcha_input.is_visible():
        captcha_input.fill("")
        captcha_input.fill(captcha_text)
    else:
        logger.error("找不到验证码输入框")
        save_debug_screenshot(page, "error-no-captcha-input")
        return RESULT_CAPTCHA_FAILED

    page.wait_for_timeout(300)

    logger.info("点击签到按钮...")
    submit_btn = page.get_by_role("button", name="签到")
    if not safe_click(page, submit_btn, timeout=5000):
        logger.error("找不到签到提交按钮")
        save_debug_screenshot(page, "error-no-submit-btn")
        return RESULT_ERROR

    page.wait_for_timeout(3000)
    page_content = page.content()

    if "签到成功" in page_content:
        logger.info("签到成功！")
        return RESULT_OK
    if "已签到" in page_content or "今日已签到" in page_content:
        logger.info("今日已签到，无需重复签到")
        return RESULT_ALREADY
    if "验证码错误" in page_content or "验证码不正确" in page_content:
        logger.warning("验证码错误")
        save_debug_screenshot(page, "error-captcha-wrong")
        return RESULT_CAPTCHA_FAILED

    page_text = page.evaluate("document.body.innerText")
    logger.info("签到后页面文本: %s", page_text[:500])
    logger.info("签到操作已完成")
    return RESULT_OK


def send_telegram(text: str):
    token = os.getenv("BOT_TOKEN", "").strip()
    chat_id = os.getenv("CHAT_ID", "").strip()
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


def main():
    parser = argparse.ArgumentParser(description="冲上云霄每日自动签到")
    parser.add_argument("--headless", action="store_true", help="无头模式运行")
    parser.add_argument("--browser-channel", type=str, default="msedge",
                        help='浏览器通道，Actions 上用 "chromium"')
    parser.add_argument("--result-file", type=str, help="签到结果写入的 JSON 文件")
    args = parser.parse_args()

    result = {
        "status": RESULT_ERROR,
        "message": "",
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "account": "",
    }

    username, _ = load_credentials()
    result["account"] = mask(username)

    try:
        with sync_playwright() as p:
            browser_args = {
                "headless": args.headless,
                "args": [
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--disable-extensions",
                    "--disable-setuid-sandbox",
                ],
            }
            if args.browser_channel and args.browser_channel != "chromium":
                browser_args["channel"] = args.browser_channel

            browser = p.chromium.launch(**browser_args)
            context = browser.new_context(
                viewport={"width": 1280, "height": 800},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
            )
            page = context.new_page()
            try:
                status = perform_checkin(page)
                result["status"] = status
                if status == RESULT_OK:
                    result["message"] = "签到成功"
                elif status == RESULT_ALREADY:
                    result["message"] = "今日已签到"
                elif status == RESULT_CAPTCHA_FAILED:
                    result["message"] = "验证码识别失败"
                else:
                    result["message"] = "签到执行异常，请检查调试截图"
            except Exception as e:
                logger.exception("签到过程异常: %s", e)
                result["status"] = RESULT_ERROR
                result["message"] = "签到过程异常: " + str(e)
                save_debug_screenshot(page, "debug")
            finally:
                browser.close()
    except Exception as e:
        logger.exception("浏览器启动失败: %s", e)
        result["status"] = RESULT_ERROR
        result["message"] = "浏览器启动失败: " + str(e)

    logger.info("===== 签到结果: %s =====", result["message"])

    if args.result_file:
        result_path = Path(args.result_file)
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    send_telegram("冲上云霄签到 [" + result["account"] + "]: " + result["message"] + " (" + result["status"] + ") " + result["timestamp"])

    if result["status"] in (RESULT_ERROR, RESULT_CAPTCHA_FAILED):
        sys.exit(1)


if __name__ == "__main__":
    main()
