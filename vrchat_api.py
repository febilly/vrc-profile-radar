"""VRChat API 客户端：用 auth / twoFactorAuth cookie 直接调用，带限流与重试。

接口基址 https://api.vrchat.cloud/api/1
  GET /config               公开配置（含 constants.LANGUAGE.SPOKEN_LANGUAGE_OPTIONS 语言列表，无需 Cookie）
  GET /auth/user            验证 cookie，返回自己的用户对象（含 id、status、statusDescription 等）
  PUT /users/{userId}       修改当前用户的 status 与 statusDescription
  GET /profile/{userId}     返回完整资料（bio、bioLinks、头像缩略图等；/users/{id} 已只给精简对象）
  GET /users?search=        按名字搜索玩家（返回精简对象：id、名字、tags、头像等）
  GET /auth/user/friends    好友列表（offset 分页）
  GET /users/{id}/mutuals   与某玩家的共同好友/群组计数（隐藏的共同好友也计入 friendCount）
VRChat 要求自定义 User-Agent（带联系方式），并明确要求控制请求频率，这里默认 8 req/s，
收到 429 时按 Retry-After 退避并自动降低速率。
"""
import os
import sys
import threading
import time
import urllib.parse
from datetime import datetime

import requests

import i18n
from i18n import t

BASE_URL = "https://api.vrchat.cloud/api/1"
DEFAULT_UA = "profile-check/1.0 (personal VRChat profile matcher; contact: local-user)"
VALID_STATUSES = ("join me", "active", "ask me", "busy")
STATUS_DESCRIPTION_MAX_LEN = 32


def truncate_status_description(text, max_len=STATUS_DESCRIPTION_MAX_LEN):
    """VRChat statusDescription 最长 32 个字符，超出截断。"""
    return str(text or "")[:max_len]


def _init_vt_mode():
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            try:
                os.system("")
            except Exception:
                pass


_init_vt_mode()


def _log_api(method, path, status_code=None, status_text=None, duration_ms=None,
             attempt=0, detail=None, is_error=False):
    """在控制台输出带时间戳和 ANSI 彩色的 VRChat API 请求日志。"""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    time_str = f"\033[90m[{ts}]\033[0m"
    tag_str = "\033[1;96m[VRChat API]\033[0m"
    attempt_str = f" \033[33m({t('api.log.retry_tag', attempt=attempt)})\033[0m" if attempt > 0 else ""
    method_str = f"\033[1;37m{method}\033[0m"
    path_str = f"\033[97m{path}\033[0m"

    if status_code == 200:
        status_fmt = f"\033[1;92m{status_text or '200 OK'}\033[0m"
    elif status_code == 429:
        status_fmt = f"\033[1;93m{status_text or '429 Too Many Requests'}\033[0m"
    elif status_code == 401:
        status_fmt = f"\033[1;91m{status_text or '401 Unauthorized'}\033[0m"
    elif status_code == 404:
        status_fmt = f"\033[33m{status_text or '404 Not Found'}\033[0m"
    elif status_code and status_code >= 500:
        status_fmt = f"\033[1;91m{status_text or f'HTTP {status_code}'}\033[0m"
    elif status_code:
        status_fmt = f"\033[1;93m{status_text or f'HTTP {status_code}'}\033[0m"
    elif status_text:
        status_fmt = f"\033[1;91m{status_text}\033[0m"
    else:
        status_fmt = "\033[90m---\033[0m"

    dur_str = ""
    if duration_ms is not None:
        if duration_ms < 500:
            dur_str = f" \033[90m({duration_ms:.0f}ms)\033[0m"
        elif duration_ms < 2000:
            dur_str = f" \033[33m({duration_ms:.0f}ms)\033[0m"
        else:
            dur_str = f" \033[91m({duration_ms:.0f}ms)\033[0m"

    detail_str = ""
    if detail:
        if status_code == 429 or "429" in (status_text or ""):
            detail_str = f" \033[33m[{detail}]\033[0m"
        elif is_error or status_code == 401 or "401" in (status_text or ""):
            detail_str = f" \033[91m[{detail}]\033[0m"
        else:
            detail_str = f" \033[90m[{detail}]\033[0m"

    print(f"{time_str} {tag_str}{attempt_str} {method_str} {path_str} \033[90m->\033[0m {status_fmt}{dur_str}{detail_str}", flush=True)


class VRChatAPIError(Exception):
    def __init__(self, message, status=None, i18n_spec=None):
        super().__init__(message)
        self.status = status
        self.i18n_spec = i18n_spec


class VRChatAPI:
    def __init__(self, auth_cookie="", two_factor_cookie="", requests_per_second=8.0,
                 user_agent=None, timeout=20, burst=2.0):
        self.auth_cookie = (auth_cookie or "").strip()
        self.two_factor_cookie = (two_factor_cookie or "").strip()
        self.base_requests_per_second = max(0.2, float(requests_per_second))
        self.requests_per_second = self.base_requests_per_second
        self.burst = max(1.0, float(burst))
        self.timeout = timeout
        self._headers = {
            "User-Agent": user_agent or DEFAULT_UA,
            "Accept": "application/json",
        }
        self._lock = threading.Lock()
        self._throttle_lock = threading.Lock()
        self._local = threading.local()

        # 令牌桶（Token Bucket）限流状态
        self._tokens = self.burst
        self._last_token_time = time.monotonic()
        self._blocked_until = 0.0
        self._consecutive_successes = 0

    def set_cookies(self, auth_cookie, two_factor_cookie=""):
        self.auth_cookie = (auth_cookie or "").strip()
        self.two_factor_cookie = (two_factor_cookie or "").strip()

    @property
    def configured(self):
        return bool(self.auth_cookie)

    def _cookie_header(self):
        if not self.auth_cookie:
            return ""
        pairs = ["auth=" + self.auth_cookie]
        if self.two_factor_cookie:
            pairs.append("twoFactorAuth=" + self.two_factor_cookie)
        return "; ".join(pairs)

    def wait_for_slot(self, stop_event=None):
        """串行获取 1 个限流令牌（支持 stop_event 提前中止）。

        供扫描调度线程按优先级顺序预占令牌，随后把网络 I/O 交给工作线程并发执行，
        既保持管线吞吐，又确保请求严格按优先级顺序发出。
        """
        with self._throttle_lock:
            while True:
                if stop_event is not None and stop_event.is_set():
                    return False
                with self._lock:
                    now = time.monotonic()

                    # 429 全局冷却保护
                    if now < self._blocked_until:
                        sleep_time = self._blocked_until - now
                    else:
                        # 补充令牌
                        elapsed = now - self._last_token_time
                        self._last_token_time = now
                        self._tokens = min(self.burst, self._tokens + elapsed * self.requests_per_second)

                        # 尝试消费 1 个令牌
                        if self._tokens >= 1.0:
                            self._tokens -= 1.0
                            return True
                        # 令牌不足，计算补齐 1 个令牌所需时间
                        sleep_time = (1.0 - self._tokens) / self.requests_per_second

                if sleep_time > 0:
                    if stop_event is not None:
                        if stop_event.wait(min(sleep_time, 0.2)):
                            return False
                    else:
                        time.sleep(sleep_time)

    def _throttle(self):
        """标准令牌桶限流算法：
        1. 允许适度突发请求（默认 burst=2.0），空闲后查完资料紧接着查共同好友时可零等待立即发送。
        2. 突发耗尽后平滑受控于 requests_per_second（默认 8 req/s）。
        3. 若触发 429，设置全局 _blocked_until 冷却锁定，避免多线程在此期间再次向 API 施压。
        """
        self.wait_for_slot()

    def _request(self, path, method="GET", json_body=None):
        method = (method or "GET").upper()
        url = BASE_URL + path
        last_error = None
        for attempt in range(3):
            if attempt == 0 and getattr(self._local, "skip_next_throttle", False):
                self._local.skip_next_throttle = False
            else:
                self._throttle()
            t0 = time.perf_counter()
            try:
                headers = dict(self._headers)
                cookie_hdr = self._cookie_header()
                if cookie_hdr:
                    headers["Cookie"] = cookie_hdr
                on_dispatch = getattr(self._local, "on_dispatch", None)
                if on_dispatch is not None:
                    self._local.on_dispatch = None
                    try:
                        on_dispatch()
                    except Exception:
                        pass
                if method == "GET":
                    resp = requests.get(url, headers=headers, timeout=self.timeout)
                else:
                    resp = requests.request(
                        method,
                        url,
                        headers=headers,
                        json=json_body,
                        timeout=self.timeout,
                    )
                duration_ms = (time.perf_counter() - t0) * 1000
            except requests.RequestException as exc:
                duration_ms = (time.perf_counter() - t0) * 1000
                err_spec = i18n.spec("api.err.network", err=str(exc))
                last_error = VRChatAPIError(i18n.render_spec(err_spec), i18n_spec=err_spec)
                retry_delay = 1.5 * (attempt + 1)
                retry_info = (
                    t("api.log.retry_in", delay=retry_delay, attempt=attempt + 1)
                    if attempt < 2 else t("api.log.retry_exhausted")
                )
                _log_api(method, path, status_text=t("api.err.network_generic"), duration_ms=duration_ms,
                         attempt=attempt, detail=f"{exc}{retry_info}", is_error=True)
                time.sleep(retry_delay)
                continue

            if resp.status_code == 200:
                try:
                    data = resp.json()
                    _log_api(method, path, status_code=200, duration_ms=duration_ms, attempt=attempt)
                    with self._lock:
                        self._consecutive_successes += 1
                        # 连续成功 10 次且速率被降速过时，逐步恢复速率（每次 +0.2 req/s）
                        if self._consecutive_successes >= 10 and self.requests_per_second < self.base_requests_per_second:
                            self.requests_per_second = min(
                                self.base_requests_per_second,
                                self.requests_per_second + 0.2
                            )
                            self._consecutive_successes = 0
                    return data
                except ValueError:
                    err_spec = i18n.spec("api.err.non_json")
                    last_error = VRChatAPIError(i18n.render_spec(err_spec), i18n_spec=err_spec)
                    retry_delay = 1.5 * (attempt + 1)
                    retry_info = (
                        t("api.log.retry_in", delay=retry_delay, attempt=attempt + 1)
                        if attempt < 2 else t("api.log.retry_exhausted")
                    )
                    _log_api(method, path, status_code=200, status_text=t("api.log.non_json_status"),
                             duration_ms=duration_ms, attempt=attempt,
                             detail=f"{t('api.log.non_json_detail')}{retry_info}")
                    time.sleep(retry_delay)
                    continue

            if resp.status_code == 429:
                retry_after = 5.0
                try:
                    retry_after = max(1.0, float(resp.headers.get("Retry-After", "5")))
                except (TypeError, ValueError):
                    pass
                with self._lock:
                    self.requests_per_second = max(0.5, self.requests_per_second * 0.7)
                    self._consecutive_successes = 0
                    self._tokens = 0.0
                    now = time.monotonic()
                    self._blocked_until = now + retry_after
                    self._last_token_time = self._blocked_until
                retry_info = (
                    t("api.log.rate_limit_retry", delay=retry_after, attempt=attempt + 1)
                    if attempt < 2 else t("api.log.rate_limit_exhausted")
                )
                _log_api(method, path, status_code=429, duration_ms=duration_ms, attempt=attempt, detail=retry_info)
                time.sleep(retry_after)
                err_spec = i18n.spec("api.err.rate_limited")
                last_error = VRChatAPIError(i18n.render_spec(err_spec), status=429, i18n_spec=err_spec)
                continue

            if resp.status_code == 401:
                err_spec = i18n.spec("api.err.unauthorized")
                msg = i18n.render_spec(err_spec)
                _log_api(method, path, status_code=401, duration_ms=duration_ms, attempt=attempt, detail=msg)
                raise VRChatAPIError(msg, status=401, i18n_spec=err_spec)

            if resp.status_code == 404:
                err_spec = i18n.spec("api.err.not_found")
                msg = i18n.render_spec(err_spec)
                _log_api(method, path, status_code=404, duration_ms=duration_ms, attempt=attempt, detail=msg)
                raise VRChatAPIError(msg, status=404, i18n_spec=err_spec)

            retry_delay = 1.5 * (attempt + 1)
            retry_info = (
                t("api.log.retry_in", delay=retry_delay, attempt=attempt + 1)
                if attempt < 2 else t("api.log.retry_exhausted")
            )
            _log_api(method, path, status_code=resp.status_code, duration_ms=duration_ms, attempt=attempt,
                     detail=f"{t('api.log.http_error')}{retry_info}")
            last_error = VRChatAPIError("HTTP %s" % resp.status_code, status=resp.status_code)
            time.sleep(retry_delay)

        err_spec = i18n.spec("api.err.request_failed")
        raise last_error or VRChatAPIError(i18n.render_spec(err_spec), i18n_spec=err_spec)

    def get_config(self):
        """获取 VRChat 公开客户端配置（无需 Cookie，含 constants.LANGUAGE.SPOKEN_LANGUAGE_OPTIONS）。"""
        return self._request("/config")

    def get_spoken_languages(self):
        """从公开接口 /config 获取所有个人资料可选语言字典 {code: display_name}。"""
        from languages import extract_spoken_languages_from_config
        return extract_spoken_languages_from_config(self.get_config())

    def get_me(self):
        """验证 cookie；成功返回自己的用户资料 dict（含 id、status、statusDescription）。"""
        return self._request("/auth/user")

    def update_status(self, user_id, status=None, status_description=None):
        """更新自己的 VRChat 在线状态与状态描述（statusDescription 最长 32 字符）。"""
        if not user_id:
            raise ValueError(t("api.err.empty_user_id"))
        payload = {}
        if status is not None:
            if status not in VALID_STATUSES:
                raise ValueError(t("api.err.invalid_status", status=repr(status)))
            payload["status"] = status
        if status_description is not None:
            payload["statusDescription"] = truncate_status_description(status_description)
        if not payload:
            return None
        return self._request(
            "/users/" + urllib.parse.quote(str(user_id), safe=""),
            method="PUT",
            json_body=payload,
        )

    def get_user(self, user_id):
        """旧接口：返回精简用户对象（已不含 bio/bioLinks，保留用于身份/状态等字段）。"""
        return self._request("/users/" + user_id)

    def get_profile(self, user_id):
        """新接口：/profile/{userId} 是当前唯一还返回 bio/bioLinks/头像的端点
        （2025-09 API 变更后，/users/{id} 与搜索都只返回精简对象）。"""
        return self._request("/profile/" + user_id)

    def search_users(self, name, n=20):
        """按名字搜索玩家，返回精简用户对象列表（id、displayName、tags、头像等）。"""
        return self._request("/users?search=%s&n=%d" % (urllib.parse.quote(name), int(n)))

    def get_friends(self):
        """当前 Cookie 账号的全部好友（精简对象），自动翻页。"""
        out = []
        offset = 0
        page = 50
        while offset <= 4000:  # 上限保护，防接口异常时死循环
            batch = self._request("/auth/user/friends?offset=%d&n=%d" % (offset, page))
            if not isinstance(batch, list):
                break
            out.extend(batch)
            if len(batch) < page:
                break
            offset += page
        return out

    def get_mutual_counts(self, user_id):
        """与某玩家的共同项计数：{"friendCount": N, "groupCount": M}（隐藏的共同好友也计入）。"""
        return self._request("/users/%s/mutuals" % user_id)

    def get_mutual_friends(self, user_id):
        """获取与某玩家公开可见的共同好友列表：[{"id": "usr_xxx", "displayName": "..."}, ...]（支持分页拉取）。"""
        out = []
        offset = 0
        page = 100
        while offset <= 1000:  # 上限保护
            batch = self._request("/users/%s/mutuals/friends?offset=%d&n=%d" % (user_id, offset, page))
            if not isinstance(batch, list):
                break
            out.extend(batch)
            if len(batch) < page:
                break
            offset += page
        return out
