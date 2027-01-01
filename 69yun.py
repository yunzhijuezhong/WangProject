import os
import sys
import json
import requests
import time
from bs4 import BeautifulSoup
import re
from datetime import datetime, timedelta, timezone

# 请求超时（秒）与瞬时错误重试次数（借鉴 Maritnbk/69yun-Auto-Checkin 的 CF-Workers 版）
TIMEOUT = 20
RETRIES = 2
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}

# 配置文件路径
config_file_path = "config.json"
签到结果 = ""


def request_with_retry(method, url, **kwargs):
    """带超时 + 瞬时错误重试（网络异常 / 408 / 425 / 429 / 5xx）。"""
    kwargs.setdefault("timeout", TIMEOUT)
    last_err = None
    for attempt in range(RETRIES + 1):
        try:
            resp = requests.request(method, url, **kwargs)
        except requests.RequestException as e:
            last_err = e
        else:
            if resp.status_code not in RETRYABLE_STATUS:
                return resp
            last_err = RuntimeError(f"HTTP {resp.status_code}")
        if attempt < RETRIES:
            time.sleep(2 * (attempt + 1))
    raise last_err


# 获取html中的用户信息
def fetch_and_extract_info(domain, headers):
    url = f"{domain}/user"

    # 发起 GET 请求
    try:
        response = request_with_retry("GET", url, headers=headers)
    except Exception as e:
        print("用户信息获取失败:", e)
        return None

    if response.status_code != 200:
        print("用户信息获取失败，页面打开异常.")
        return None

    # 解析网页内容
    soup = BeautifulSoup(response.text, 'html.parser')

    # 找到所有 script 标签
    script_tags = soup.find_all('script')

    # 提取 ChatraIntegration 的 script 内容
    chatra_script = None
    for script in script_tags:
        if 'window.ChatraIntegration' in str(script):
            chatra_script = script.string
            break

    if not chatra_script:
        print("未识别到用户信息")
        return None

    # 使用正则表达式提取需要的信息
    # 提取用户名、邮箱、到期时间和剩余流量
    user_info = {}
    user_info['到期时间'] = re.search(r"'Class_Expire': '(.*?)'", chatra_script).group(1) if re.search(r"'Class_Expire': '(.*?)'", chatra_script) else None
    user_info['剩余流量'] = re.search(r"'Unused_Traffic': '(.*?)'", chatra_script).group(1) if re.search(r"'Unused_Traffic': '(.*?)'", chatra_script) else None

    # 输出用户信息
    用户信息 = f"到期时间: {user_info['到期时间']}\n剩余流量: {user_info['剩余流量']}\n"

    # 提取 Clash 订阅链接
    for script in script_tags:
        if 'index.oneclickImport' in str(script) and 'clash' in str(script):
            link = re.search(r"'https://checkhere.top/link/(.*?)\?sub=1'", str(script))
            if link:
                用户信息 += f"Clash 订阅链接: https://checkhere.top/link/{link.group(1)}?clash=1\nv2ray 订阅链接: https://checkhere.top/link/{link.group(1)}?sub=3\n\n"
                break
    return 用户信息


def generate_config():
    # 获取环境变量
    domain = os.getenv('DOMAIN', 'https://69yun69.com')  # 默认值，如果未设置环境变量；可用英文逗号分隔多个备用域名
    bot_token = os.getenv('BOT_TOKEN')
    chat_id = os.getenv('CHAT_ID')

    # 获取用户和密码的环境变量
    accounts = []
    index = 1

    while True:
        user = os.getenv(f'USER{index}')
        password = os.getenv(f'PASS{index}')

        if not user or not password:
            break  # 如果没有找到更多的用户信息，则退出循环

        accounts.append({
            'user': user,
            'pass': password
        })
        index += 1

    # 构造配置数据
    config = {
        'domain': domain,
        'BotToken': bot_token,
        'ChatID': chat_id,
        'accounts': accounts
    }
    # 打印配置时脱敏（原来的 print(config) 会把密码明文打进日志）
    masked = dict(config)
    masked['BotToken'] = '***' if bot_token else ''
    masked['ChatID'] = '***' if chat_id else ''
    masked['accounts'] = [
        {'user': a['user'][:1] + '****' + a['user'][-5:], 'pass': '***'} for a in accounts
    ]
    print(masked)
    return config


# 发送消息到 Telegram Bot 的函数
def send_message(msg="", BotToken="", ChatID=""):
    # 获取当前 UTC 时间，并转换为北京时间（+8小时）
    now = datetime.now(timezone.utc)
    beijing_time = now + timedelta(hours=8)
    formatted_time = beijing_time.strftime("%Y-%m-%d %H:%M:%S")

    # 如果 Telegram Bot Token 和 Chat ID 都配置了，则发送消息
    if BotToken != '' and ChatID != '':
        # 构建消息内容
        message_text = f"执行时间: {formatted_time}\n{msg}"

        url = f"https://api.telegram.org/bot{BotToken}/sendMessage"
        payload = {
            "chat_id": ChatID,
            "text": message_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        }

        try:
            response = requests.post(url, data=payload, timeout=TIMEOUT)
            return response
        except Exception as e:
            print(f"发送电报消息时发生错误: {str(e)}")
            return None


# 签到：按顺序尝试 DOMAIN 里的域名（英文逗号分隔），某个域名登录/请求失败就换下一个
def checkin(account, domains, BotToken, ChatID):
    domain_list = [d.strip().rstrip('/') for d in str(domains).split(',') if d.strip()] or ['https://69yun69.com']
    last_error = None
    for idx, domain in enumerate(domain_list):
        try:
            return checkin_on_domain(account, domain, BotToken, ChatID)
        except Exception as error:
            last_error = error
            print(f'{account["user"]} 在 {domain} 签到异常:', error)
            if idx < len(domain_list) - 1:
                print('尝试下一个域名...')
                time.sleep(2)
    text = f"签到过程发生错误: {last_error}"
    send_message(f"账号: {account['user']}\n{text}", BotToken, ChatID)
    return False, text


# 在单个域名上登录并签到
def checkin_on_domain(account, domain, BotToken, ChatID):
    user = account['user']
    pass_ = account['pass']

    签到结果 = f"地址: {domain[:9]}****{domain[-5:]}\n账号: {user[:1]}****{user[-5:]}\n\n"

    # 检查必要的配置参数是否存在
    if not domain or not user or not pass_:
        raise ValueError('必需的配置参数缺失')

    # 登录请求的 URL
    login_url = f"{domain}/auth/login"

    # 登录请求的 Payload（请求体）
    login_data = {
        'email': user,
        'passwd': pass_,
        'remember_me': 'on',
        'code': "",
    }

    # 设置请求头
    login_headers = {
        'Content-Type': 'application/json',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36',
        'Accept': 'application/json, text/plain, */*',
        'Origin': domain,
        'Referer': f"{domain}/auth/login",
    }

    # 发送登录请求
    login_response = request_with_retry("POST", login_url, json=login_data, headers=login_headers)

    print(f'{user}账号登录状态:', login_response.status_code)

    # 如果响应状态不是200，表示登录失败
    if login_response.status_code != 200:
        raise ValueError(f"登录请求失败: {login_response.text}")

    # 解析登录响应的 JSON 数据
    login_json = login_response.json()

    # 检查登录是否成功
    if login_json.get("ret") != 1:
        raise ValueError(f"登录失败: {login_json.get('msg', '未知错误')}")

    # 获取登录成功后的 Cookie
    cookies = login_response.cookies
    if not cookies:
        raise ValueError('登录成功但未收到Cookie')

    # 等待确保登录状态生效
    time.sleep(1)

    # 签到请求的 URL
    checkin_url = f"{domain}/user/checkin"

    # 签到请求的 Headers
    checkin_headers = {
        'Cookie': '; '.join([f"{key}={value}" for key, value in cookies.items()]),
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36',
        'Accept': 'application/json, text/plain, */*',
        'Content-Type': 'application/json',
        'Origin': domain,
        'Referer': f"{domain}/user/panel",
        'X-Requested-With': 'XMLHttpRequest'
    }

    # 发送签到请求
    checkin_response = request_with_retry("POST", checkin_url, headers=checkin_headers)

    print(f'{user}账号签到状态:', checkin_response.status_code)

    # 获取签到请求的响应内容
    response_text = checkin_response.text

    try:
        # 尝试解析签到的 JSON 响应
        checkin_result = checkin_response.json()
        账号信息 = f"地址: {domain}\n账号: {user}\n"

        用户信息 = fetch_and_extract_info(domain, checkin_headers)

        # 根据返回的结果更新签到信息
        ret = checkin_result.get('ret')
        if ret in (0, 1):
            ok = True
            签到结果 = f"🎉 签到结果 🎉\n {checkin_result.get('msg', '签到成功' if ret == 1 else '今日已签到')}"
        else:
            ok = False
            签到结果 = f"🎉 签到结果 🎉\n {checkin_result.get('msg', '签到结果未知')}"
    except Exception as e:
        # 如果出现解析错误，检查是否由于登录失效
        if "登录" in response_text:
            raise ValueError('登录状态无效，请检查Cookie处理')
        raise ValueError(f"解析签到响应失败: {str(e)}\n\n原始响应: {response_text}")

    # 发送签到结果到 Telegram
    send_message(账号信息 + 用户信息 + 签到结果, BotToken, ChatID)
    return ok, 签到结果


# 主程序执行逻辑
if __name__ == "__main__":

    # 读取配置
    config = generate_config()

    # 读取全局配置
    domain = config['domain']
    BotToken = config['BotToken']
    ChatID = config['ChatID']

    if not config.get("accounts"):
        print("未配置任何账号：请设置 USER1 / PASS1（可选 USER2 / PASS2 ...）")
        sys.exit(1)

    # 循环执行每个账号的签到任务
    results = []
    for account in config.get("accounts", []):
        print("----------------------------------签到信息----------------------------------")
        ok, text = checkin(account, domain, BotToken, ChatID)
        print(text)
        print("---------------------------------------------------------------------------")
        results.append(ok)

    # 有账号失败时让工作流显示失败（与 vpnpn / lingxi 脚本一致）
    if not all(results):
        sys.exit(1)
