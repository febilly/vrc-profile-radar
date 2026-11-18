"""OSCQuery 数据接收、说话追踪与 VRChat 进程检测（纯逻辑，不依赖 tkinter）。

通过 vrchat_oscquery 发布 OSCQuery 服务（避免直接占用 UDP 9001 端口与 Yakutan 等程序冲突），
接收 VRChat 内置头像参数：
  - /avatar/parameters/Voice (float, 0~1)
  - /avatar/parameters/MuteSelf (bool)
  - /avatar/parameters/AFK (bool)
启动时同时通过 zeroconf 浏览 _oscjson._tcp.local. 寻找 VRChat-Client-* 服务读取初始值。
"""
import ctypes
import sys
import threading
import time

import requests

PARAM_VOICE = "/avatar/parameters/Voice"
PARAM_MUTE = "/avatar/parameters/MuteSelf"
PARAM_AFK = "/avatar/parameters/AFK"
OSC_APP_NAME = "VRCSocialAssistant"

_PARAM_SHORT_NAME = {
    PARAM_VOICE: "Voice",
    PARAM_MUTE: "MuteSelf",
    PARAM_AFK: "AFK",
}


VOICE_STALE_SECONDS = 3.0


class SpeechTracker:
    """基于 Voice 音量与 MuteSelf 状态的说话区间追踪器（可注入假时钟）。"""

    def __init__(self, voice_threshold=0.05, time_fn=None, max_history_seconds=3600.0,
                 voice_timeout=VOICE_STALE_SECONDS):
        self._time_fn = time_fn or time.monotonic
        self._lock = threading.RLock()
        self.voice_threshold = max(0.0, float(voice_threshold))
        self.max_history_seconds = max(60.0, float(max_history_seconds))
        self.voice_timeout = max(0.5, float(voice_timeout))

        now = self._time_fn()
        self._start_time = now
        self.voice = 0.0
        self.mute_self = None       # Optional[bool]
        self.is_speaking = False
        self.voice_received = False
        self._last_voice_at = None
        self._current_start = None
        self._last_speech_end = None
        self._intervals = []        # [(start, end), ...]

    def set_threshold(self, threshold):
        with self._lock:
            now = self._time_fn()
            self._expire_stale_voice_locked(now)
            self.voice_threshold = max(0.0, float(threshold))
            self._reevaluate_locked(now)

    def update(self, voice=None, mute_self=None):
        """更新最新 Voice / MuteSelf 并记录说话区间起止。"""
        with self._lock:
            now = self._time_fn()
            self._expire_stale_voice_locked(now)
            if voice is not None:
                try:
                    self.voice = float(voice)
                    self.voice_received = True
                    self._last_voice_at = now
                except (TypeError, ValueError):
                    pass
            if mute_self is not None:
                self.mute_self = bool(mute_self)
            self._reevaluate_locked(now)

    def force_stop(self):
        """VRChat 退出或连接断开时强制结束当前说话区间。"""
        with self._lock:
            self.voice = 0.0
            if self.is_speaking:
                now = self._time_fn()
                end_t = self._last_voice_at if (self._last_voice_at is not None and now - self._last_voice_at > self.voice_timeout) else now
                if self._current_start is not None and end_t > self._current_start:
                    self._intervals.append((self._current_start, end_t))
                if self._last_speech_end is None or end_t > self._last_speech_end:
                    self._last_speech_end = end_t
                self._current_start = None
                self.is_speaking = False
                self._prune_locked(now)

    def reset_session(self):
        """VRChat 退出时重置会话级说话状态与已收到 Voice 标记。"""
        with self._lock:
            self.force_stop()
            self.voice_received = False
            self._last_voice_at = None
            self.mute_self = None

    def _expire_stale_voice_locked(self, now):
        """超过 voice_timeout (3s) 没收到新 Voice 时，把说话区间结束在最后一次收到 Voice 的时刻。"""
        if self._last_voice_at is not None and (now - self._last_voice_at) > self.voice_timeout:
            if self.is_speaking:
                end_t = self._last_voice_at
                self.is_speaking = False
                if self._current_start is not None and end_t > self._current_start:
                    self._intervals.append((self._current_start, end_t))
                if self._last_speech_end is None or end_t > self._last_speech_end:
                    self._last_speech_end = end_t
                self._current_start = None
                self._prune_locked(now)
            self.voice = 0.0

    def _reevaluate_locked(self, now):
        speaking_now = self.voice_received and (self.voice > self.voice_threshold) and (self.mute_self is not True)
        if speaking_now and not self.is_speaking:
            self.is_speaking = True
            self._current_start = now
        elif not speaking_now and self.is_speaking:
            self.is_speaking = False
            if self._current_start is not None and now > self._current_start:
                self._intervals.append((self._current_start, now))
            self._last_speech_end = now
            self._current_start = None
            self._prune_locked(now)

    def _prune_locked(self, now):
        cutoff = now - self.max_history_seconds
        if self._intervals and self._intervals[0][1] < cutoff:
            self._intervals = [(s, e) for s, e in self._intervals if e >= cutoff]

    def seconds_since_last_speech(self, now=None):
        """距离上次开口的秒数；正在说话时为 0；尚未开过口时从追踪开始计时。"""
        with self._lock:
            cur = self._time_fn() if now is None else now
            self._expire_stale_voice_locked(cur)
            if self.is_speaking:
                return 0.0
            if self._last_speech_end is not None:
                return max(0.0, cur - self._last_speech_end)
            return max(0.0, cur - self._start_time)

    def recent_speech_seconds(self, minutes, now=None):
        """最近 N 分钟累计说话秒数。"""
        with self._lock:
            cur = self._time_fn() if now is None else now
            self._expire_stale_voice_locked(cur)
            window_sec = max(0.0, float(minutes)) * 60.0
            if window_sec <= 0.0:
                return 0.0
            window_start = cur - window_sec
            total = 0.0
            for s, e in self._intervals:
                if e <= window_start or s >= cur:
                    continue
                total += min(e, cur) - max(s, window_start)
            if self.is_speaking and self._current_start is not None and cur > window_start:
                s = max(self._current_start, window_start)
                if cur > s:
                    total += cur - s
            return total

    def snapshot(self, now=None):
        with self._lock:
            cur = self._time_fn() if now is None else now
            self._expire_stale_voice_locked(cur)
            if self.is_speaking:
                idle = 0.0
            elif self._last_speech_end is not None:
                idle = max(0.0, cur - self._last_speech_end)
            else:
                idle = max(0.0, cur - self._start_time)
            return {
                "voice": self.voice,
                "is_speaking": self.is_speaking,
                "idle_seconds": idle,
                "voice_received": self.voice_received,
            }

    def seed_demo_state(self, recent_duration=0.0, idle_seconds=None):
        """演示模式专用：注入虚拟说话区间或空闲时长，不影响真实运行逻辑。"""
        with self._lock:
            now = self._time_fn()
            self._intervals.clear()
            self.is_speaking = False
            self._current_start = None
            self.voice_received = True
            self._last_voice_at = now
            if recent_duration > 0:
                end_t = now - max(0.0, float(idle_seconds or 0.0))
                start_t = end_t - float(recent_duration)
                self._intervals.append((start_t, end_t))
                self._last_speech_end = end_t
            elif idle_seconds is not None:
                self._last_speech_end = now - max(0.0, float(idle_seconds))
                self._start_time = min(self._start_time, self._last_speech_end)


def extract_oscjson_value(data, path):
    """从 VRChat OSCQuery JSON 响应中提取 VALUE[0]。

    优先直接读叶子节点 data["VALUE"][0]；若传入的是整棵树，则按 CONTENTS 逐级查找 path。
    """
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("VALUE"), list) and data["VALUE"]:
        return data["VALUE"][0]
    parts = [p for p in str(path or "").strip("/").split("/") if p]
    node = data
    for part in parts:
        contents = node.get("CONTENTS")
        if not isinstance(contents, dict) or part not in contents:
            return None
        node = contents[part]
        if not isinstance(node, dict):
            return None
    val = node.get("VALUE")
    if isinstance(val, list) and val:
        return val[0]
    return None


def is_vrchat_running(process_name="VRChat.exe"):
    """检测 VRChat.exe 是否正在运行（使用 Win32 Toolhelp 快照，不弹控制台窗口、不新增 psutil 依赖）。"""
    target = process_name.lower()
    if sys.platform == "win32" and hasattr(ctypes, "windll"):
        import ctypes.wintypes as wt

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wt.DWORD),
                ("cntUsage", wt.DWORD),
                ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wt.DWORD),
                ("cntThreads", wt.DWORD),
                ("th32ParentProcessID", wt.DWORD),
                ("pcPriClassBase", wt.LONG),
                ("dwFlags", wt.DWORD),
                ("szExeFile", wt.WCHAR * 260),
            ]

        TH32CS_SNAPPROCESS = 0x00000002
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
        k32 = ctypes.windll.kernel32
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == INVALID_HANDLE_VALUE or not snap:
            return False
        try:
            pe = PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(pe))
            while ok:
                if (pe.szExeFile or "").lower() == target:
                    return True
                ok = k32.Process32NextW(snap, ctypes.byref(pe))
            return False
        finally:
            k32.CloseHandle(snap)
    return False


class PresenceOSC:
    """OSCQuery 接收器：管理 VRChat OSCQuery 服务注册、初始值拉取与说话追踪。"""

    def __init__(self, voice_threshold=0.05, time_fn=None, app_name=OSC_APP_NAME):
        self._time_fn = time_fn or time.monotonic
        self.app_name = app_name
        self.speech = SpeechTracker(voice_threshold=voice_threshold, time_fn=self._time_fn)
        self._lock = threading.RLock()

        self.voice = 0.0
        self.mute_self = None
        self.afk = None
        self.last_message_at = None
        self.last_message_wall = None
        self.param_last_at = {"Voice": None, "MuteSelf": None, "AFK": None}
        self.param_last_wall = {"Voice": None, "MuteSelf": None, "AFK": None}

        self.vrc_osc_service_present = False
        self.start_error = ""
        self._started = False
        self._httpd = None
        self._zc = None
        self._browser = None
        self._stop_event = threading.Event()
        self._listeners = []

    def add_listener(self, cb):
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def _notify(self):
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb()
            except Exception:
                pass

    def set_voice_threshold(self, threshold):
        self.speech.set_threshold(threshold)

    def handle_osc_message(self, address, *args):
        """OSC 消息统一回调（也可由演示模式或自检直接调用）。"""
        val = args[0] if args else None
        self._apply_param(address, val, mark_message=True)

    def _apply_param(self, address, val, mark_message=True):
        now = self._time_fn()
        wall = time.time()
        short = _PARAM_SHORT_NAME.get(address)
        with self._lock:
            if mark_message:
                self.last_message_at = now
                self.last_message_wall = wall
            if short:
                self.param_last_at[short] = now
                self.param_last_wall[short] = wall

            if address == PARAM_VOICE and val is not None:
                try:
                    self.voice = float(val)
                except (TypeError, ValueError):
                    return
                self.speech.update(voice=self.voice)
            elif address == PARAM_MUTE and val is not None:
                self.mute_self = bool(val)
                self.speech.update(mute_self=self.mute_self)
            elif address == PARAM_AFK and val is not None:
                self.afk = bool(val)
        self._notify()

    def clear_vrc_session(self):
        """VRChat 退出时清理当前会话的活跃说话/Voice接收/服务在线状态。"""
        self.speech.reset_session()
        with self._lock:
            self.voice = 0.0
            self.mute_self = None
            self.afk = None
            self.last_message_at = None
            self.last_message_wall = None
            self.param_last_at = {"Voice": None, "MuteSelf": None, "AFK": None}
            self.param_last_wall = {"Voice": None, "MuteSelf": None, "AFK": None}
            self.vrc_osc_service_present = False

    def is_osc_online(self, vrc_running=True):
        with self._lock:
            if not vrc_running:
                return False
            return (self.last_message_at is not None) or self.vrc_osc_service_present

    def get_snapshot(self, now=None, vrc_running=True):
        with self._lock:
            cur = self._time_fn() if now is None else now
            speech_snap = self.speech.snapshot(cur)
            self.voice = speech_snap["voice"]
            last_age = (cur - self.last_message_at) if self.last_message_at is not None else None
            param_ages = {
                k: ((cur - t) if t is not None else None)
                for k, t in self.param_last_at.items()
            }
            return {
                "voice": speech_snap["voice"],
                "mute_self": self.mute_self,
                "afk": self.afk,
                "is_speaking": speech_snap["is_speaking"],
                "idle_seconds": speech_snap["idle_seconds"],
                "voice_received": speech_snap["voice_received"],
                "last_message_age": last_age,
                "last_message_wall": self.last_message_wall,
                "param_ages": param_ages,
                "param_walls": dict(self.param_last_wall),
                "osc_online": self.is_osc_online(vrc_running=vrc_running),
                "vrc_osc_service_present": self.vrc_osc_service_present,
                "start_error": self.start_error,
            }

    def start(self):
        """启动 OSCQuery HTTP/UDP 服务，并后台浏览 VRChat OSCQuery 服务读取初始值。"""
        with self._lock:
            if self._started:
                return
            self._started = True
            self._stop_event.clear()
            self.start_error = ""

        try:
            import vrchat_oscquery.common as vrchat_osc_common
            from vrchat_oscquery.common import dict_to_dispatcher
            from vrchat_oscquery.threaded import vrc_osc

            vrchat_osc_common.APP_HOST = "127.0.0.1"
            dispatcher = dict_to_dispatcher({
                PARAM_VOICE: self.handle_osc_message,
                PARAM_MUTE: self.handle_osc_message,
                PARAM_AFK: self.handle_osc_message,
            })
            self._httpd = vrc_osc(self.app_name, dispatcher, foreground=False)
        except Exception as exc:
            with self._lock:
                self.start_error = str(exc)

        threading.Thread(target=self._discover_vrc_oscjson, daemon=True, name="VRCOscQueryBrowse").start()

    def _discover_vrc_oscjson(self):
        """通过 zeroconf 浏览 _oscjson._tcp.local.，找 VRChat-Client-* 服务读取 MuteSelf / AFK 初始值。"""
        try:
            from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
        except Exception:
            return

        osc_self = self

        class _Listener(ServiceListener):
            def add_service(self, zc, type_, name):
                if not name.startswith("VRChat-Client-"):
                    return
                with osc_self._lock:
                    osc_self.vrc_osc_service_present = True
                threading.Thread(
                    target=osc_self._fetch_initial_values,
                    args=(zc, type_, name),
                    daemon=True,
                    name="VRCOscInitRead",
                ).start()

            def update_service(self, zc, type_, name):
                if name.startswith("VRChat-Client-"):
                    with osc_self._lock:
                        osc_self.vrc_osc_service_present = True

            def remove_service(self, zc, type_, name):
                if name.startswith("VRChat-Client-"):
                    with osc_self._lock:
                        osc_self.vrc_osc_service_present = False

        try:
            self._zc = Zeroconf()
            self._browser = ServiceBrowser(self._zc, "_oscjson._tcp.local.", _Listener())
        except Exception:
            pass

    def _fetch_initial_values(self, zc, type_, name):
        try:
            info = zc.get_service_info(type_, name, timeout=2000)
            if not info:
                return
            addrs = info.parsed_addresses()
            host = next((a for a in addrs if "." in a), addrs[0] if addrs else "127.0.0.1")
            port = info.port
            if not port:
                return
            base = "http://%s:%d" % (host, port)
            tree_cache = None
            for param in (PARAM_MUTE, PARAM_AFK, PARAM_VOICE):
                val = None
                try:
                    resp = requests.get(base + param, timeout=2.0)
                    if resp.status_code == 200:
                        val = extract_oscjson_value(resp.json(), param)
                except Exception:
                    val = None
                if val is None:
                    if tree_cache is None:
                        try:
                            resp = requests.get(base + "/", timeout=2.5)
                            if resp.status_code == 200:
                                tree_cache = resp.json()
                        except Exception:
                            tree_cache = {}
                    val = extract_oscjson_value(tree_cache, param)
                if val is not None:
                    self._apply_param(param, val, mark_message=True)
        except Exception:
            pass

    def stop(self):
        self._stop_event.set()
        with self._lock:
            self._started = False
            if self._browser is not None:
                try:
                    self._browser.cancel()
                except Exception:
                    pass
                self._browser = None
            if self._zc is not None:
                try:
                    self._zc.close()
                except Exception:
                    pass
                self._zc = None
            if self._httpd is not None:
                try:
                    self._httpd.shutdown()
                    self._httpd.server_close()
                except Exception:
                    pass
                self._httpd = None
