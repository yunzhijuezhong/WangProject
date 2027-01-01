#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
冲上云霄 (vpnpn.com / my.vpnpn.com) 每日自动签到 —— 纯 HTTP 接口版

签到流程（接口从站点前端 JS 逆向核对）:

  1. POST /api/user/login   {"username": "...", "password": "..."}
        -> {"status": 1, "data": "<token>"}     token 以 Authorization: Bearer 方式携带
  2. GET  /captcha?_=<毫秒时间戳>
        -> {"img": "data:image/png;base64,..."}   同时下发会话 Cookie（验证码与该 Cookie 绑定）
  3. GET  /api/user/sign?v=<验证码>   Authorization: Bearer <token>   带第 2 步的同一个 Session
        -> {"status": 1, "data": <获得的流量字节数>}
           或 {"status": 0, "message": "已签到..." / "验证码错误..."}

验证码识别要点（实测）:
  * 验证码图片是 RGBA 透明背景，直接喂给 OCR 会先被当成黑底，识别率极差；
    必须先在白底上合成（alpha_composite）再识别。
  * ddddocr 的默认模型与 beta 模型对这种 4 位小写字母+数字验证码单独识别都不稳，
    但「两个模型结果一致」时正确率明显更高。
    因此：不一致就换一张验证码重抽（不提交，避免连续报「验证码错误」）；
    抽不到一致结果时再用默认模型的结果兜底提交。

环境变量（GitHub Secrets）:
  VPNPN_USERNAME      登录用户名（必填）
  VPNPN_PASSWORD      登录密码（必填）
  VPNPN_BASE          站点地址（可选，默认 https://my.vpnpn.com）
  BOT_TOKEN / CHAT_ID Telegram 推送（可选）
"""
import os
import re
import sys
import json
import time
import base64
import logging
import argparse
import io
from pathlib import Path
from datetime import datetime

import requests
from dotenv import load_dotenv
from PIL import Image

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("vpnpn-checkin")

DEFAULT_BASE = "https://my.vpnpn.com"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

RESULT_OK = "ok"
RESULT_ALREADY = "already_signed"
RESULT_CAPTCHA_FAILED = "captcha_failed"
RESULT_ERROR = "error"

MAX_ROUNDS = 30        # 验证码最多重抽次数（不提交的刷新不计入"错误尝试"）
MAX_SUBMIT = 6         # 最多真正提交几次（防止连续报验证码错误触发风控）
TIME_BUDGET = 150      # 整个签到流程的时间上限（秒）
VALID_CODE = re.compile(r"^[a-z0-9]{3,6}$")  # 验证码答案实测为 4 位小写字母/数字


class ApiError(Exception):
    pass


def mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 4:
        return value[0] + "***"
    return value[:3] + "****" + value[-3:]


def human_size(value) -> str:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return str(value)
    if n >= 1024 ** 3:
        return "%.2f GB" % (n / 1024 ** 3)
    if n >= 1024 ** 2:
        return "%.1f MB" % (n / 1024 ** 2)
    if n >= 1024:
        return "%.1f KB" % (n / 1024)
    return "%d B" % n


def load_credentials():
    load_dotenv()
    username = os.getenv("VPNPN_USERNAME", "").strip()
    password = os.getenv("VPNPN_PASSWORD", "")
    if not username or not password:
        logger.error("缺少登录凭据: 请在仓库 Secrets 中设置 VPNPN_USERNAME / VPNPN_PASSWORD")
        sys.exit(1)
    return username, password


def flatten_on_white(img_bytes: bytes) -> bytes:
    """把 RGBA 透明背景的验证码合成到白底，转成 PNG 字节。

    站点验证码是透明底 PNG，OCR 前必须压白，否则识别率极低。
    """
    try:
        im = Image.open(io.BytesIO(img_bytes))
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
            im = Image.alpha_composite(bg, im)
        im = im.convert("RGB")
        out = io.BytesIO()
        im.save(out, format="PNG")
        return out.getvalue()
    except Exception as e:
        logger.warning("图片预处理失败，使用原图: %s", e)
        return img_bytes


class VpnpnClient:
    def __init__(self, base: str, timeout: float = 20.0):
        self.base = (base or DEFAULT_BASE).rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Origin": self.base,
            "Referer": self.base + "/login",
        })
        self.token = ""

    def _url(self, path: str) -> str:
        return self.base + path

    @staticmethod
    def _parse_json(resp: requests.Response):
        try:
            return resp.json()
        except ValueError:
            raise ApiError("服务器返回非 JSON (HTTP %s): %s" % (resp.status_code, resp.text[:200]))

    def login(self, username: str, password: str):
        resp = self.session.post(
            self._url("/api/user/login"),
            json={"username": username, "password": password},
            timeout=self.timeout,
        )
        data = self._parse_json(resp)
        if not data.get("status") or not data.get("data"):
            raise ApiError("登录失败: %s" % (data.get("message") or ("HTTP %s" % resp.status_code)))
        self.token = str(data["data"])
        logger.info("登录成功（账号 %s）", mask(username))
        return self.token

    def fetch_captcha(self) -> bytes:
        resp = self.session.get(
            self._url("/captcha"),
            params={"_": int(time.time() * 1000)},
            timeout=self.timeout,
        )
        data = self._parse_json(resp)
        img = data.get("img") or (data.get("data") or {}).get("img")
        if not img:
            raise ApiError("获取验证码失败: %s" % json.dumps(data, ensure_ascii=False)[:200])
        b64 = str(img).split(",", 1)[-1] if "," in str(img) else str(img)
        try:
            return base64.b64decode(b64)
        except Exception as e:
            raise ApiError("验证码图片解码失败: %s" % e)

    def sign(self, code: str):
        resp = self.session.get(
            self._url("/api/user/sign"),
            params={"v": code},
            headers={"Authorization": "Bearer " + self.token},
            timeout=self.timeout,
        )
        return self._parse_json(resp), resp.status_code


def make_ocrs():
    try:
        import ddddocr
    except ImportError:
        logger.error("ddddocr 未安装，请运行: pip install -r requirements-vpnpn.txt")
        return None, None

    def _new(**kw):
        for extra in ({"show_ad": False}, {}):
            try:
                return ddddocr.DdddOcr(**dict(extra, **kw))
            except TypeError:
                continue
            except Exception as e:
                logger.warning("初始化 ddddocr(%s) 失败: %s", kw, e)
                break
        return None

    return _new(), _new(beta=True)


def ocr_text(ocr, data: bytes) -> str:
    if ocr is None:
        return ""
    try:
        return str(ocr.classification(data) or "").strip()
    except Exception as e:
        logger.warning("OCR 识别异常: %s", e)
        return ""


def submit(client: VpnpnClient, username: str, password: str, code: str):
    """提交一次签到。返回 (status, message)。"""
    try:
        data, http_status = client.sign(code)
    except ApiError as e:
        return RESULT_ERROR, str(e)

    msg = str(data.get("message") or "")
    if data.get("status"):
        got = data.get("data")
        desc = human_size(got) if got not in (None, "") else "未知"
        logger.info("签到成功！获得流量: %s (%s 字节)", desc, got)
        return RESULT_OK, "签到成功，获得 %s 流量" % desc
    if "已签到" in msg or "已簽到" in msg or "already" in msg.lower():
        logger.info("今日已签到，无需重复签到")
        return RESULT_ALREADY, msg or "今日已签到"
    if msg in ("401", "401 ") or "登录已过期" in msg or "登入已過期" in msg:
        logger.warning("token 失效，重新登录...")
        try:
            client.login(username, password)
        except ApiError as e:
            logger.error("重新登录失败: %s", e)
    logger.warning("签到提交被拒绝: %s", msg or data)
    return RESULT_CAPTCHA_FAILED, msg or ("HTTP %s" % http_status)


def perform_checkin(client: VpnpnClient, username: str, password: str):
    ocr_a, ocr_b = make_ocrs()
    if ocr_a is None and ocr_b is None:
        return RESULT_ERROR, "ddddocr 不可用"

    client.login(username, password)

    start = time.time()
    submits = 0
    rounds = 0
    fallback = ""          # 一直没抽到一致结果时的兜底答案
    last_msg = ""

    while rounds < MAX_ROUNDS and submits < MAX_SUBMIT and time.time() - start < TIME_BUDGET:
        rounds += 1
        logger.info("----- 第 %s/%s 轮：获取验证码 -----", rounds, MAX_ROUNDS)

        try:
            raw = client.fetch_captcha()
        except ApiError as e:
            last_msg = str(e)
            logger.warning("获取验证码失败: %s", e)
            time.sleep(1.5)
            continue

        data = flatten_on_white(raw)
        a = ocr_text(ocr_a, data)
        b = ocr_text(ocr_b, data)
        logger.info("识别结果: 默认='%s' beta='%s'", a, b)

        # 1) 两个模型结果一致且是合法答案格式 -> 直接提交
        if a and a == b and VALID_CODE.match(a.lower()):
            code = a.lower()
            submits += 1
            status, msg = submit(client, username, password, code)
            last_msg = msg
            if status in (RESULT_OK, RESULT_ALREADY):
                return status, msg
            continue

        # 2) 不一致 -> 不提交，直接换一张（避免连续"验证码错误"）
        if a and VALID_CODE.match(a.lower()) and not fallback:
            fallback = a.lower()

        time.sleep(0.35)

    # 3) 一直没抽到一致结果：用默认模型的结果兜底提交
    if submits < MAX_SUBMIT and fallback:
        submits += 1
        logger.info("多轮未出现一致结果，使用兜底答案提交: %s", fallback)
        status, msg = submit(client, username, password, fallback)
        last_msg = msg
        if status in (RESULT_OK, RESULT_ALREADY):
            return status, msg

    logger.error("签到未成功（共提交 %s 次，重抽 %s 轮）", submits, rounds)
    return RESULT_CAPTCHA_FAILED, last_msg or "验证码识别多次失败"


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


def build_parser():
    parser = argparse.ArgumentParser(description="冲上云霄每日自动签到（纯 HTTP 版）")
    # 保留参数以兼容仓库里已有的工作流命令行（已不再需要浏览器）
    parser.add_argument("--headless", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--browser-channel", type=str, default="", help=argparse.SUPPRESS)
    parser.add_argument("--result-file", type=str, help="签到结果写入的 JSON 文件")
    return parser


def main():
    args = build_parser().parse_args()

    username, password = load_credentials()
    base = os.getenv("VPNPN_BASE", DEFAULT_BASE)

    result = {
        "status": RESULT_ERROR,
        "message": "",
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "account": mask(username),
    }

    try:
        client = VpnpnClient(base)
        status, message = perform_checkin(client, username, password)
        result["status"] = status
        result["message"] = message
    except requests.RequestException as e:
        logger.exception("网络请求异常: %s", e)
        result["status"] = RESULT_ERROR
        result["message"] = "网络请求异常: %s" % e
    except ApiError as e:
        logger.error("接口错误: %s", e)
        result["status"] = RESULT_ERROR
        result["message"] = str(e)
    except Exception as e:
        logger.exception("签到过程异常: %s", e)
        result["status"] = RESULT_ERROR
        result["message"] = "签到过程异常: %s" % e

    logger.info("===== 签到结果: %s (%s) =====", result["message"], result["status"])

    if args.result_file:
        result_path = Path(args.result_file)
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    send_telegram(
        "冲上云霄签到 [%s]: %s (%s) %s"
        % (result["account"], result["message"], result["status"], result["timestamp"])
    )

    if result["status"] in (RESULT_ERROR, RESULT_CAPTCHA_FAILED):
        sys.exit(1)


if __name__ == "__main__":
    main()
