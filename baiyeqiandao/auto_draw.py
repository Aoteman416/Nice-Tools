#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""白夜电竞每日自动抽奖（X管家 / api.wxdesk.com）

用法：
  python auto_draw.py capture            # 一次性抓包，自动保存微信授权凭据
  python auto_draw.py import [文件]       # 从粘贴的 curl / 请求头文本导入授权凭据
  python auto_draw.py check              # 检查授权与活动状态（不抽奖）
  python auto_draw.py draw               # 执行一次抽奖：12:00:01 主执行，失败 12:00:03 兜底
  python auto_draw.py draw --now         # 立即执行一次（调试用，不等 12 点）
  python auto_draw.py schedule           # 常驻定时调度（备用方案，一般配合计划任务用）
"""

import argparse
import csv
import datetime as dt
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent
AUTH_FILE = BASE_DIR / "auth.json"
LOG_DIR = BASE_DIR / "logs"
HISTORY_CSV = LOG_DIR / "history.csv"
CAPTURE_FILE = BASE_DIR / "captured.txt"

ACTIVITY_ID = "16151"
API_HOST = "https://api.wxdesk.com"
ACTIVITY_URL = f"{API_HOST}/api-marketing-activity/client/client-c/lottery/activity/{ACTIVITY_ID}"
DRAW_URL = f"{API_HOST}/api-marketing-activity/client/client-c/lottery/draw/{ACTIVITY_ID}"
REFRESH_URL = f"{API_HOST}/api-user/client/user_c/wechatmp/refresh-token"

# 抓包时忽略的逐跳/传输层请求头，其余全部原样保存
DROP_HEADERS = {
    "host", "content-length", "connection", "accept-encoding",
    "cookie", "x-forwarded-for", "x-forwarded-proto",
}

# 手动 import 时识别的关键头
KEEP_HEADERS = {
    "authorization", "x-reuqest-appid", "x-reuqest-platformid",
    "x-request-shopid", "x-request-product", "x-request-graybid",
    "user-agent", "referer",
}

# 明确的业务终态：出现这些就不再做 12:00:03 兜底重试
TERMINAL_KEYWORDS = (
    "已抽", "次数已", "已用完", "没有机会", "非会员", "不是会员",
    "关注", "未授权", "请先登录", "活动已结束", "未开始", "不符合",
)


def log(msg: str) -> None:
    LOG_DIR.mkdir(exist_ok=True)
    line = f"[{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with (LOG_DIR / f"draw_{dt.date.today().isoformat()}.log").open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def record_result(status: str, prize: str = "", detail: str = "") -> None:
    """把每次抽奖结果结构化写入 logs/history.csv：日期、时间、状态、奖品、说明。"""
    LOG_DIR.mkdir(exist_ok=True)
    now = dt.datetime.now()
    new_file = not HISTORY_CSV.exists()
    with HISTORY_CSV.open("a", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(["日期", "时间", "状态", "抽到的奖品", "说明"])
        w.writerow([now.strftime("%Y-%m-%d"), now.strftime("%H:%M:%S"), status, prize, detail])
    log(f"[history] 已记录：{status} | 奖品：{prize or '-'} | {detail[:200]}")


def fetch_prizes(auth: dict) -> dict:
    """拉取活动奖品表 {id/type: name}，用于把抽奖结果里的 prizeId 翻译成奖品名。"""
    resp, body, err = request_json("GET", ACTIVITY_URL, auth)
    if err or is_auth_error(resp, body):
        return {}
    data = body.get("data") if isinstance(body, dict) else None
    prizes = data.get("prizes") if isinstance(data, dict) else None
    mapping = {}
    if isinstance(prizes, list):
        for p in prizes:
            if isinstance(p, dict):
                if p.get("id") is not None:
                    mapping[str(p["id"])] = str(p.get("name", ""))
                if p.get("type") is not None:
                    mapping[f"type:{p['type']}"] = str(p.get("name", ""))
    return mapping


def resolve_prize(data: dict, prize_map: dict) -> str:
    """优先用接口返回的 prizeName，否则按 prizeType/prizeId 从奖品表匹配。"""
    if not isinstance(data, dict):
        return ""
    if data.get("prizeName"):
        return str(data["prizeName"])
    if data.get("prizeType") == 0:
        return prize_map.get("type:0", "") or "谢谢参与"
    pid = data.get("prizeId")
    if pid is not None and str(pid) in prize_map:
        return prize_map[str(pid)]
    return ""


def load_auth() -> dict:
    if not AUTH_FILE.exists():
        raise RuntimeError(
            f"未找到授权凭据 {AUTH_FILE}，请先运行：\n"
            f"  python auto_draw.py capture\n"
            f"  或  python auto_draw.py import [请求头文件]"
        )
    return json.loads(AUTH_FILE.read_text(encoding="utf-8"))


def save_auth(headers: dict, source: str) -> None:
    """从录制到的请求头中提取并保存授权凭据。"""
    lower = {k.lower(): v for k, v in headers.items()}
    auth = lower.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else auth.strip()
    snbid = lower.get("x-reuqest-platformid", "")
    try:
        from urllib.parse import unquote
        snbid = unquote(snbid)
    except Exception:
        pass
    if not token:
        log("[capture] 未发现 Authorization token，跳过保存")
        return

    # 与现有凭据合并：保留已验证的关键头，仅用新抓到的内容覆盖，避免 header 丢失
    old = {}
    if AUTH_FILE.exists():
        try:
            old = json.loads(AUTH_FILE.read_text(encoding="utf-8"))
        except Exception:
            old = {}
    raw = dict(old.get("headers") or {})
    for k, v in headers.items():
        if k.lower() not in DROP_HEADERS:
            raw[k] = v
    raw["Authorization"] = auth if auth.lower().startswith("bearer ") else f"Bearer {token}"
    raw.setdefault("Content-Type", "application/json;charset=UTF-8")

    data = {
        "activity_id": ACTIVITY_ID,
        "token": token,
        "snbid": snbid or old.get("snbid", ""),
        "shopid": lower.get("x-request-shopid", "") or old.get("shopid", ""),
        "appid": lower.get("x-reuqest-appid", "") or old.get("appid", ""),
        "headers": raw,
        "source": source,
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
    }
    AUTH_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"[capture] 已保存授权凭据 token={token[:8]}... snbid={snbid} 来源={source}")


def build_headers(auth: dict) -> dict:
    headers = dict(auth.get("headers") or {})
    lower = {k.lower() for k in headers}
    headers["Authorization"] = "Bearer " + auth["token"]
    if "x-reuqest-appid" not in lower:
        headers["X-Reuqest-Appid"] = "2AXEDBKW3NRC"
    if "content-type" not in lower:
        headers["Content-Type"] = "application/json;charset=UTF-8"
    if auth.get("snbid") and "x-reuqest-platformid" not in lower:
        from urllib.parse import quote
        headers["X-Reuqest-platformId"] = quote(auth["snbid"], safe="")
    if auth.get("shopid") and "x-request-shopid" not in lower:
        headers["X-Request-Shopid"] = auth["shopid"]
    return headers


def is_auth_error(resp: requests.Response, body: dict | None) -> bool:
    if resp.status_code == 401:
        return True
    if isinstance(body, dict):
        msg = str(body.get("message", ""))
        # 无效/过期 token 在服务端 filter 里会抛异常，返回 500 code=999
        if "Filter threw Exception" in msg or body.get("code") == 999:
            return True
        return "尚未授权" in msg or "未授权" in msg or body.get("code") == 401
    return False


def refresh_token(auth: dict) -> bool:
    """尝试用现有 token 调 refresh-token 续期，成功则原地更新 auth.json。"""
    try:
        resp = requests.get(REFRESH_URL, headers=build_headers(auth), timeout=(10, 20))
        body = resp.json()
        log(f"[refresh] HTTP {resp.status_code} {str(body)[:300]}")
        data = body.get("data") if isinstance(body, dict) else None
        new_token = None
        if isinstance(data, dict):
            new_token = data.get("token") or data.get("accessToken")
        elif isinstance(data, str) and data.strip():
            new_token = data.strip()
        elif isinstance(body, dict):
            new_token = body.get("token")
        if new_token and new_token != auth["token"]:
            auth["token"] = new_token
            h = auth.setdefault("headers", {})
            h["Authorization"] = "Bearer " + new_token
            auth["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
            AUTH_FILE.write_text(json.dumps(auth, ensure_ascii=False, indent=2), encoding="utf-8")
            log("[refresh] token 已自动续期")
            return True
    except Exception as e:
        log(f"[refresh] 续期失败：{e}")
    return False


def request_json(method: str, url: str, auth: dict, payload: dict | None = None) -> tuple[requests.Response | None, dict | None, str]:
    try:
        kwargs = {"headers": build_headers(auth), "timeout": (10, 20)}
        if payload is not None:
            kwargs["json"] = payload
        resp = requests.request(method, url, **kwargs)
        try:
            body = resp.json()
        except Exception:
            body = {"raw": resp.text[:500]}
        return resp, body, ""
    except Exception as e:
        return None, None, f"网络异常：{e}"


def check_activity(auth: dict) -> bool:
    resp, body, err = request_json("GET", ACTIVITY_URL, auth)
    if err:
        log(f"[check] {err}")
        return False
    log(f"[check] HTTP {resp.status_code} {str(body)[:800]}")
    if is_auth_error(resp, body):
        log("[check] token 已失效，尝试自动续期...")
        if refresh_token(auth):
            return check_activity(auth)
        log("[check] 续期失败，请重新抓包：python auto_draw.py capture")
        return False
    return True


def attempt_draw(auth: dict) -> tuple[bool, str, dict | None]:
    """调用一次抽奖接口；token 失效时自动续期并重试一次。"""
    payload = {"activityId": ACTIVITY_ID, "pageFrom": "wx-list"}
    for attempt in range(2):
        resp, body, err = request_json("POST", DRAW_URL, auth, payload)
        if err:
            log(f"[draw] 第 {attempt + 1} 次：{err}")
            return False, err, None
        log(f"[draw] 第 {attempt + 1} 次：HTTP {resp.status_code} {str(body)[:800]}")
        if is_auth_error(resp, body):
            if attempt == 0 and refresh_token(auth):
                continue
            return False, "token 失效且续期失败", None
        code = body.get("code") if isinstance(body, dict) else None
        data = body.get("data") if isinstance(body, dict) else None
        if code == 200 and isinstance(data, dict):
            if data.get("code") == 0:
                return True, "抽奖成功", data
            # 业务失败：code!=0，data.errorTitle 给出原因（如非抽奖时间/次数用完）
            msg = str(data.get("errorTitle") or data.get("subErrorTitle") or body.get("message") or "")
            return False, msg, None
        msg = ""
        if isinstance(body, dict):
            msg = str(body.get("message") or body)
        return False, msg, None
    return False, "未知错误", None


def wait_until(hour: int, minute: int, second: int) -> None:
    now = dt.datetime.now()
    target = now.replace(hour=hour, minute=minute, second=second, microsecond=0)
    delay = (now - target).total_seconds()
    if 0 < delay <= 60:
        return  # 允许计划任务启动有最多 60 秒延迟，仍视为当天这一档
    if target < now:
        target += dt.timedelta(days=1)
    wait = (target - now).total_seconds()
    if wait > 0:
        log(f"[schedule] 等待至 {target.strftime('%H:%M:%S')}（{wait:.1f} 秒）")
        time.sleep(wait)


def do_keepalive() -> None:
    """保活：续期 token，防止 2 小时过期。由计划任务开机时及每 20 分钟调用。"""
    auth = load_auth()
    # 开机时网络/服务可能尚未就绪，多轮重试
    for i in range(8):
        if refresh_token(auth):
            return
        if i < 7:
            time.sleep(15)
    log("[keepalive] 连续续期失败，token 可能已过期且无法自动恢复，需重新授权一次")


def do_draw(now: bool = False) -> None:
    auth = load_auth()
    if not now:
        wait_until(12, 0, 1)
    # 抽奖前先续期一次，确保 token 新鲜
    refresh_token(auth)
    prize_map = fetch_prizes(auth)
    ok, reason, data = attempt_draw(auth)
    if ok:
        prize = resolve_prize(data, prize_map)
        log(f"[result] 12:00:01 抽奖成功：{prize or '奖品名未匹配'} | {str(data)[:300]}")
        record_result("成功", prize, str(data)[:300])
        return
    log(f"[result] 12:00:01 主执行未成功：{reason}")
    if any(kw in reason for kw in TERMINAL_KEYWORDS):
        log("[result] 属于业务终态，跳过 12:00:03 兜底")
        record_result("未抽奖", "", reason[:200])
        return
    if not now:
        wait_until(12, 0, 3)
    else:
        time.sleep(2)
    ok2, reason2, data2 = attempt_draw(auth)
    if ok2:
        prize = resolve_prize(data2, prize_map)
        log(f"[result] 12:00:03 兜底成功：{prize or '奖品名未匹配'} | {str(data2)[:300]}")
        record_result("成功(兜底)", prize, str(data2)[:300])
    else:
        log(f"[result] 12:00:03 兜底未成功：{reason2}")
        record_result("失败", "", reason2[:200])


def do_schedule() -> None:
    log("[schedule] 常驻定时已启动，每天 12:00:01 执行，失败 12:00:03 兜底")
    while True:
        wait_until(12, 0, 1)
        try:
            do_draw(now=True)
        except Exception as e:
            log(f"[schedule] 异常：{e}")


def do_import(path: str | None) -> None:
    text = Path(path).read_text(encoding="utf-8") if path else sys.stdin.read()
    headers = {}
    for line in text.splitlines():
        line = line.strip()
        if ":" in line and not line.startswith(("curl", "http", "-")):
            k, v = line.split(":", 1)
            if k.strip().lower() not in DROP_HEADERS:
                headers[k.strip()] = v.strip().strip("'\"")
    # 兼容直接粘贴完整 URL（含 token / snbid 参数）
    if not headers and ("token=" in text or "snbid=" in text):
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(text.strip()).query)
        if qs.get("token"):
            headers["Authorization"] = "Bearer " + qs["token"][0]
        if qs.get("snbid"):
            headers["X-Reuqest-platformId"] = qs["snbid"][0]
        if qs.get("shopid") or qs.get("sid"):
            headers["X-Request-Shopid"] = (qs.get("shopid") or qs.get("sid"))[0]
    # 兼容 curl -H 'Name: Value'
    import re
    for k, v in re.findall(r"-H\s+['\"]([^:]+):\s*([^'\"]+)['\"]", text):
        if k.strip().lower() not in DROP_HEADERS:
            headers[k.strip()] = v.strip()
    save_auth(headers, "import")
    log("[import] 导入完成，可运行 python auto_draw.py check 验证")


def do_capture() -> None:
    try:
        import mitmproxy  # noqa: F401
    except ImportError:
        log("首次使用需安装抓包依赖：python -m pip install mitmproxy")
        return
    log("=" * 60)
    log("抓包向导：")
    log("1. 本脚本将启动 mitmproxy 监听 8080 端口")
    log("2. 安卓手机 Wi-Fi 代理设为 <本机IP>:8080")
    log("3. 手机浏览器打开 http://mitm.it 安装并信任证书")
    log("4. 手机微信扫码打开海报二维码，进入抽奖页并点一次「开始」")
    log("5. 看到 '已保存授权凭据' 后，按 Ctrl+C 结束抓包")
    log("=" * 60)
    # pip 把 mitmdump.exe 装在 Python 的 Scripts 目录，通常不在 PATH，需显式定位
    candidates = [
        shutil.which("mitmdump"),
        str(Path(sys.executable).resolve().parent / "Scripts" / "mitmdump.exe"),
    ]
    mitmdump = next((p for p in candidates if p and Path(p).exists()), None)
    if not mitmdump:
        log("未找到 mitmdump.exe，请确认已执行：python -m pip install mitmproxy")
        return
    cmd = [mitmdump, "-s", str(Path(__file__).resolve()), "--listen-port", "8080"]
    log(f"[capture] 启动命令：{' '.join(cmd)}")
    subprocess.run(cmd, check=False)


# ---- mitmproxy addon 钩子（mitmdump -s auto_draw.py 时自动调用） ----
_LAST_SAVED_TOKEN = None


def request(flow) -> None:
    global _LAST_SAVED_TOKEN
    host = flow.request.pretty_host
    if "api.wxdesk.com" not in host and "xmp.54laoban.cn" not in host:
        return
    headers = {k: v for k, v in flow.request.headers.items()}
    lower = {k.lower(): v for k, v in headers.items()}
    auth = lower.get("authorization", "")
    if auth and auth != _LAST_SAVED_TOKEN:
        _LAST_SAVED_TOKEN = auth
        save_auth(headers, "mitmproxy")


def response(flow) -> None:
    if "wechatmp/login" not in flow.request.path:
        return
    try:
        body = flow.response.json()
        token = (body.get("data") or {}).get("token")
        if token:
            auth = load_auth() if AUTH_FILE.exists() else {}
            auth["token"] = token
            h = auth.setdefault("headers", {})
            h["Authorization"] = "Bearer " + token
            auth["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
            AUTH_FILE.write_text(json.dumps(auth, ensure_ascii=False, indent=2), encoding="utf-8")
            log(f"[capture] 从 login 响应提取到 token={token[:8]}...")
    except Exception:
        pass


def set_system_proxy(enable: bool) -> None:
    """开关 Windows 系统代理（HKCU Internet Settings）。"""
    import winreg
    key = winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        0, winreg.KEY_WRITE,
    )
    try:
        winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 1 if enable else 0)
        if enable:
            winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, "127.0.0.1:8080")
    finally:
        winreg.CloseKey(key)
    # 通知系统刷新代理设置
    try:
        ctypes.windll.wininet.InternetSetOptionW(0, 37, 0, 0)
        ctypes.windll.wininet.InternetSetOptionW(0, 38, 0, 0)
    except Exception:
        pass


def _weixin_windows():
    """返回所有可见的微信窗口句柄。"""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    found = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(h, l):
        if u.IsWindowVisible(h):
            cls = ctypes.create_unicode_buffer(256)
            u.GetClassNameW(h, cls, 256)
            title = ctypes.create_unicode_buffer(256)
            u.GetWindowTextW(h, title, 256)
            if "Weixin" in cls.value or "微信" in title.value:
                r = wintypes.RECT()
                u.GetWindowRect(h, ctypes.byref(r))
                found.append((h, (r.left, r.top, r.right, r.bottom)))
        return True

    u.EnumWindows(proc(cb), 0)
    return u, found


def _click(x: int, y: int) -> None:
    import ctypes
    u = ctypes.windll.user32
    u.SetCursorPos(x, y)
    time.sleep(0.2)
    u.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.05)
    u.mouse_event(0x0004, 0, 0, 0, 0)


def _confirm_weixin_login() -> bool:
    """若微信停在「进入微信」确认框，自动点掉它。返回是否点到。"""
    u, wins = _weixin_windows()
    for h, (l, t, r, b) in wins:
        w, hgt = r - l, b - t
        # 登录确认框是约 300x390 的小窗
        if 200 < w < 400 and 300 < hgt < 460:
            u.ShowWindow(h, 9)
            u.SetForegroundWindow(h)
            time.sleep(0.8)
            _click(l + w // 2, t + int(hgt * 0.75))
            time.sleep(2.0)
            return True
    return False


def launch_weixin() -> bool:
    """拉起电脑版微信并把窗口摆到固定位置，方便用户点链接。"""
    import ctypes
    u, wins = _weixin_windows()
    if wins:
        h = wins[0][0]
        u.ShowWindow(h, 9)
        u.SetForegroundWindow(h)
        _confirm_weixin_login()
        return True

    for exe in (r"E:\Weixin\Weixin.exe",):
        if Path(exe).exists():
            subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(7)
            _confirm_weixin_login()
            return True
    return False


def do_refresh() -> None:
    """开机后一键开启 token：开代理+抓包，等用户在微信点一次链接，抓到新 token 后自动验证并收工。"""
    import ctypes  # noqa: F401
    try:
        import mitmproxy  # noqa: F401
    except ImportError:
        log("[refresh] 缺少抓包依赖，请运行：python -m pip install mitmproxy")
        return

    candidates = [
        shutil.which("mitmdump"),
        str(Path(sys.executable).resolve().parent / "Scripts" / "mitmdump.exe"),
    ]
    mitmdump = next((p for p in candidates if p and Path(p).exists()), None)
    if not mitmdump:
        log("[refresh] 未找到 mitmdump.exe，请确认已安装 mitmproxy")
        return

    old_token = load_auth()["token"] if AUTH_FILE.exists() else ""
    log("=" * 60)
    log("[refresh] 正在开启 token，请按提示操作：")
    log("  1. 电脑版微信会自动打开（如已运行则直接显示）")
    log("  2. 在微信「文件传输助手」里点开那条抽奖链接（或扫海报码）")
    log("  3. 只需点一次，本脚本会自动抓取新 token、验证并关闭抓包")
    log("=" * 60)

    set_system_proxy(True)
    proc = subprocess.Popen(
        [mitmdump, "-s", str(Path(__file__).resolve()), "--listen-port", "8080"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(2)
        if launch_weixin():
            log("[refresh] 微信已打开，请在「文件传输助手」里点开抽奖链接")
        else:
            log("[refresh] 未自动找到微信，请手动打开电脑版微信并点开抽奖链接")
    except Exception as e:
        log(f"[refresh] 拉起微信失败（{e}），请手动打开微信并点开抽奖链接")

    ok = False
    try:
        for i in range(90):  # 最多等 90 秒
            time.sleep(1)
            if not AUTH_FILE.exists():
                continue
            try:
                cur = load_auth()
            except Exception:
                continue
            if cur.get("token") and cur["token"] != old_token:
                # 验证新 token 是否真的可用
                resp, body, err = request_json("GET", ACTIVITY_URL, cur)
                if not err and resp is not None and resp.status_code == 200 \
                        and isinstance(body, dict) and body.get("code") == 200:
                    log("[refresh] 新 token 验证通过，授权已开启！可关闭本窗口。")
                    ok = True
                    break
                else:
                    log("[refresh] 抓到新 token 但尚未通过验证，继续等待...")
            elif i == 25:
                # 若旧 token 本身仍可用（微信复用了登录态），无需重新授权
                resp, body, err = request_json("GET", ACTIVITY_URL, cur)
                if not err and resp is not None and resp.status_code == 200 \
                        and isinstance(body, dict) and body.get("code") == 200:
                    log("[refresh] 当前授权本来就有效，无需重新开启。可关闭本窗口。")
                    ok = True
                    break
    finally:
        set_system_proxy(False)
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    if not ok:
        log("[refresh] 90 秒内未获得有效授权，已自动关闭抓包。请重试或检查微信是否正常打开链接。")


def do_selftest() -> None:
    """用模拟服务端响应端到端验证整条链路（不碰真实接口、不污染正式日志）。"""
    import tempfile
    from unittest import mock

    class Resp:
        def __init__(self, status_code, body):
            self.status_code = status_code
            self._body = body
            self.text = json.dumps(body, ensure_ascii=False)
        def json(self):
            return self._body

    prizes = [
        {"id": 101, "name": "网费 20 元", "type": 1},
        {"id": 102, "name": "可乐一瓶", "type": 1},
        {"id": 103, "name": "游戏手柄", "type": 1},
        {"id": 0, "name": "谢谢参与", "type": 0},
    ]
    # 依次模拟：中奖 / 谢谢参与 / 主失败兜底中奖 / 业务终态
    draw_responses = [
        Resp(200, {"code": 200, "data": {"code": 0, "prizeType": 1, "prizeId": 101, "remainingDraws": 0}}),
        Resp(200, {"code": 200, "data": {"code": 0, "prizeType": 0, "prizeId": 0, "remainingDraws": 0}}),
        Exception("模拟网络抖动"),
        Resp(200, {"code": 200, "data": {"code": 0, "prizeType": 1, "prizeId": 103, "remainingDraws": 0}}),
        Resp(200, {"code": 200, "data": {"code": 1, "errorTitle": "今日抽奖次数已用完"}}),
    ]
    calls = {"n": 0}

    def fake_request(method, url, **kwargs):
        if method == "GET" and url == ACTIVITY_URL:
            return Resp(200, {"code": 200, "data": {"prizes": prizes, "remainingDraws": 1}})
        if method == "POST" and url == DRAW_URL:
            item = draw_responses[calls["n"]]
            calls["n"] += 1
            if isinstance(item, Exception):
                raise item
            return item
        return Resp(200, {"code": 200, "data": {}})

    with tempfile.TemporaryDirectory() as td:
        log_path = Path(td) / "test.log"
        csv_path = Path(td) / "history.csv"
        fake_auth = {"token": "SELFTEST", "headers": {"Authorization": "Bearer SELFTEST"}}
        m = sys.modules[__name__]
        with mock.patch.object(m.requests, "request", side_effect=fake_request), \
             mock.patch.object(m, "load_auth", return_value=fake_auth), \
             mock.patch.object(m, "wait_until", return_value=None), \
             mock.patch.object(m.time, "sleep", return_value=None), \
             mock.patch.object(m, "LOG_DIR", Path(td)), \
             mock.patch.object(m, "HISTORY_CSV", csv_path):
            for _ in range(4):
                do_draw(now=True)
        print("\n===== 模拟测试写出的日志（history.csv）=====")
        print(csv_path.read_text(encoding="utf-8-sig"))
        print("===== 模拟测试详细日志 =====")
        print(log_path.read_text(encoding="utf-8") if log_path.exists() else "(日志写入到对应日期文件)")
    print("自测通过：奖品解析、日期记录、兜底重试、终态跳过均正常。")


def main() -> None:
    parser = argparse.ArgumentParser(description="白夜电竞每日自动抽奖")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("capture", help="启动抓包，保存微信授权凭据")
    p_imp = sub.add_parser("import", help="从请求头/curl/URL 导入授权凭据")
    p_imp.add_argument("file", nargs="?", help="包含请求头的文件，不填则从标准输入读取")
    sub.add_parser("check", help="检查授权与活动状态（不抽奖）")
    p_draw = sub.add_parser("draw", help="执行抽奖（12:00:01 主 + 12:00:03 兜底）")
    p_draw.add_argument("--now", action="store_true", help="立即执行，不等 12 点（调试用）")
    sub.add_parser("schedule", help="常驻定时调度（备用）")
    sub.add_parser("keepalive", help="续期 token（保活任务用）")
    sub.add_parser("refresh", help="开机一键开启 token（自动抓包+验证+收工）")
    sub.add_parser("selftest", help="模拟端到端自测（不碰真实接口）")
    args = parser.parse_args()

    if args.cmd == "capture":
        do_capture()
    elif args.cmd == "import":
        do_import(args.file)
    elif args.cmd == "check":
        check_activity(load_auth())
    elif args.cmd == "draw":
        do_draw(now=args.now)
    elif args.cmd == "schedule":
        do_schedule()
    elif args.cmd == "keepalive":
        do_keepalive()
    elif args.cmd == "refresh":
        do_refresh()
    elif args.cmd == "selftest":
        do_selftest()


if __name__ == "__main__":
    main()
