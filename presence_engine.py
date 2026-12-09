"""状态切换与提醒规则引擎（纯逻辑，不依赖 tkinter）。

负责：
- 每 ~1 秒汇总 OSC、房间、好友、雷达、本地时间上下文并评估状态规则与提醒规则
- 保持时间（hold_seconds）与高优先级抢占
- 最短切换间隔（默认 60 秒）
- 手动覆盖检测（切换前 + 每 ~2 分钟轮询 /auth/user）与自动/手动恢复
- 暂停 30 分钟、最近 50 次切换历史记录、401/未配置 Cookie 状态暴露
"""
from collections import deque
from datetime import datetime
import sys
import threading
import time
from typing import Callable, Optional

import i18n
from i18n import t
from presence_osc import is_vrchat_running
from presence_rules import (
    EvaluationContext,
    STATUS_COLORS,
    STATUS_KEEP,
    evaluate_condition,
    format_presence_text,
    normalize_reminder_rules,
    normalize_status_rules,
    parse_instance_type,
    rules_require_friends,
    status_short_label,
)
from vrchat_api import VRChatAPIError, truncate_status_description


def default_play_sound():
    """Windows 下用内置 winsound 播放轻提示音；其他平台静默跳过。"""
    if sys.platform == "win32":
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            pass


class PresenceEngine:
    """状态切换与提醒引擎。支持注入时钟/进程检测/API/声音函数以便单元测试。"""

    def __init__(
        self,
        config,
        osc,
        matcher=None,
        api=None,
        time_fn: Optional[Callable[[], float]] = None,
        wall_time_fn: Optional[Callable[[], float]] = None,
        local_dt_fn: Optional[Callable[[], datetime]] = None,
        vrc_running_fn: Optional[Callable[[], bool]] = None,
        sound_fn: Optional[Callable[[], None]] = None,
        vrc_check_interval: float = 10.0,
        manual_poll_interval: float = 120.0,
        eval_interval: float = 1.0,
        demo_mode: bool = False,
    ):
        self.config = config
        self.osc = osc
        self.matcher = matcher
        self.api = api
        self._time_fn = time_fn or time.monotonic
        self._wall_time_fn = wall_time_fn or time.time
        self._local_dt_fn = local_dt_fn or datetime.now
        self._vrc_running_fn = vrc_running_fn or is_vrchat_running
        self._sound_fn = sound_fn if sound_fn is not None else default_play_sound

        self.vrc_check_interval = float(vrc_check_interval)
        self.manual_poll_interval = float(manual_poll_interval)
        self.eval_interval = float(eval_interval)
        self.demo_mode = bool(demo_mode)

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wakeup = threading.Event()
        self._thread = None
        self.sinks = []

        # 运行态
        self.vrc_running = False
        self._last_vrc_check_at = None
        self.me_uid = ""
        self.cookie_valid = None          # None=未测/未知, True=有效, False=失效或未配
        self.api_error = ""
        self._api_error_spec = None
        self._api_error_code = ""

        # 状态规则保持与切换保护
        self.active_rule_id = ""
        self.active_rule_name = ""
        self.hold_until = 0.0
        self.effective_status = STATUS_KEEP
        self.effective_status_text = ""
        self.effective_overlay_text = ""

        self.last_api_switch_at = None
        self.last_set_status = None       # (status, statusDescription) 程序上次写入后远端实际生效的值
        self._last_desired_pair = None    # (status, statusDescription) 程序上次请求写入的原始值
        self.last_remote_status = None    # (status, statusDescription) 最近一次 /auth/user 读到的值
        self.manual_override_paused = False
        self.timed_pause_until = 0.0
        self._last_manual_poll_at = None
        self._api_inflight = False
        self._api_gen = 0
        self._api_fail_count = 0
        self._api_retry_after = 0.0

        # 提醒状态：{rule_id: {"was_satisfied": bool, "last_triggered_at": Optional[float]}}
        self._reminder_state = {}
        # 切换历史（最多 50 条，最新在前或追加后反转展示）
        self.history = deque(maxlen=50)
        # 实时评估明细（供 UI 条件绿/红展示）
        self._rule_eval = {}              # rule_id -> {"matched": bool, "conds": [(bool, str), ...]}
        self._last_context = EvaluationContext()
        self._last_state_sig = None

        # Demo 模式下不修改真实 config 的局部覆盖开关
        self._demo_auto_switch = None
        self._demo_min_switch_interval = None
        self._demo_reminder_rules = None

    # ---- 配置读取 ----

    def is_auto_switch_enabled(self) -> bool:
        if self.demo_mode and self._demo_auto_switch is not None:
            return bool(self._demo_auto_switch)
        return bool(self.config.get("presence", "auto_switch_enabled", default=False))

    def is_reminder_enabled(self) -> bool:
        return bool(self.config.get("presence", "reminder_enabled", default=True))

    def get_voice_threshold(self) -> float:
        try:
            return max(0.0, float(self.config.get("presence", "voice_threshold", default=0.05) or 0.05))
        except (TypeError, ValueError):
            return 0.05

    def get_min_switch_interval(self) -> float:
        if self.demo_mode and self._demo_min_switch_interval is not None:
            return float(self._demo_min_switch_interval)
        try:
            return max(0.0, float(self.config.get("presence", "min_switch_interval", default=60) or 60))
        except (TypeError, ValueError):
            return 60.0

    def get_status_rules(self):
        return normalize_status_rules(self.config.get("presence", "status_rules", default=None))

    def get_reminder_rules(self):
        if self.demo_mode and self._demo_reminder_rules is not None:
            return normalize_reminder_rules(self._demo_reminder_rules)
        return normalize_reminder_rules(self.config.get("presence", "reminder_rules", default=None))

    def reload_settings(self):
        if self.osc is not None:
            self.osc.set_voice_threshold(self.get_voice_threshold())
        if self.matcher is not None and hasattr(self.matcher, "refresh_friends_if_needed"):
            self.matcher.refresh_friends_if_needed()
        self._wakeup.set()

    def _set_api_error_locked(self, code="", spec=None, raw=""):
        self._api_error_code = str(code or "")
        self._api_error_spec = spec if i18n.is_spec(spec) else None
        if self._api_error_spec is not None:
            self.api_error = i18n.render_spec(self._api_error_spec)
        else:
            self.api_error = str(raw or "")

    def set_api(self, api):
        with self._lock:
            self.api = api
            self._api_gen += 1
            self.me_uid = ""
            self.cookie_valid = None
            self._set_api_error_locked()
            self.last_remote_status = None
            self._reset_api_backoff_locked()
        self._wakeup.set()

    def set_auto_switch_enabled(self, enabled: bool):
        if self.demo_mode:
            self._demo_auto_switch = bool(enabled)
        else:
            self.config.set(bool(enabled), "presence", "auto_switch_enabled")
        with self._lock:
            if enabled:
                # 打开总开关时清除遗留状态，避免把旧状态误判为手动覆盖
                self.last_set_status = None
                self._last_desired_pair = None
                self.manual_override_paused = False
                self._reset_api_backoff_locked()
        self._wakeup.set()

    def pause_for(self, seconds: float = 1800.0):
        now = self._time_fn()
        with self._lock:
            self.timed_pause_until = now + max(1.0, float(seconds))
            self._append_history(
                from_status=(self.last_remote_status or ("", ""))[0],
                from_desc=(self.last_remote_status or ("", ""))[1],
                to_status="-",
                to_desc="",
                rule_name="-",
                reason_spec=i18n.spec("presence.engine.reason_manual_pause", mins=max(1, round(seconds / 60))),
            )
        self._emit_state(force=True)

    def resume_auto_switch(self):
        with self._lock:
            self.manual_override_paused = False
            self.timed_pause_until = 0.0
            self.last_set_status = None
            self._last_desired_pair = None
            self._reset_api_backoff_locked()
            self._append_history(
                from_status=(self.last_remote_status or ("", ""))[0],
                from_desc=(self.last_remote_status or ("", ""))[1],
                to_status="-",
                to_desc="",
                rule_name="-",
                reason_spec=i18n.spec("presence.engine.reason_manual_resume"),
            )
        self._wakeup.set()
        self._emit_state(force=True)

    def clear_history(self):
        with self._lock:
            self.history.clear()

    def get_history(self):
        with self._lock:
            out = []
            for item in self.history:
                entry = dict(item)
                rspec = entry.get("reason_spec")
                if i18n.is_spec(rspec):
                    rendered = i18n.render_spec(rspec)
                    cnt = int(entry.get("fail_count", 1) or 1)
                    if entry.get("is_failure") and cnt > 1:
                        rendered = "%s (×%d)" % (rendered, cnt)
                    entry["reason"] = rendered
                out.append(entry)
            return out

    def refresh_language(self):
        """切换界面语言后立即刷新条件评估文案与 API 错误文本（不改写规则自身文本）。"""
        with self._lock:
            if self._api_error_spec is not None:
                self.api_error = i18n.render_spec(self._api_error_spec)
            ctx = self._last_context
            if ctx is not None:
                status_rules = self.get_status_rules()
                reminder_rules = self.get_reminder_rules()
                new_eval = {}
                for rule in status_rules:
                    conds = rule.get("conditions") or []
                    cond_res = [evaluate_condition(c, ctx) for c in conds]
                    all_ok = True if rule.get("is_fallback") else all(ok for ok, _ in cond_res)
                    new_eval[rule["id"]] = {"matched": bool(rule.get("enabled", True) and all_ok), "conds": cond_res}
                for rrule in reminder_rules:
                    conds = rrule.get("conditions") or []
                    cond_res = [evaluate_condition(c, ctx) for c in conds]
                    all_ok = bool(conds) and all(ok for ok, _ in cond_res)
                    new_eval[rrule["id"]] = {"matched": bool(rrule.get("enabled", True) and all_ok), "conds": cond_res}
                self._rule_eval = new_eval
        self._emit_state(force=True)
        self._wakeup.set()

    # ---- 生命周期 ----

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="PresenceEngine")
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wakeup.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.step()
            except Exception:
                pass
            self._wakeup.wait(self.eval_interval)
            self._wakeup.clear()

    # ---- 核心评估步 ----

    def _refresh_vrc_running(self, now: float):
        if self._last_vrc_check_at is None or (now - self._last_vrc_check_at >= self.vrc_check_interval):
            self._last_vrc_check_at = now
            running = bool(self._vrc_running_fn())
            if self.vrc_running and not running and self.osc is not None:
                self.osc.clear_vrc_session()
            self.vrc_running = running

    def _build_context(self, now: float) -> EvaluationContext:
        osc_snap = self.osc.get_snapshot(now=now, vrc_running=self.vrc_running) if self.osc is not None else {}
        room = self.matcher.get_presence_room_info() if (self.matcher and hasattr(self.matcher, "get_presence_room_info")) else {}

        entered_at = room.get("room_entered_at")
        in_room = bool(room.get("in_room", False))
        room_dur_min = max(0.0, (now - entered_at) / 60.0) if (in_room and entered_at is not None) else 0.0

        dt = self._local_dt_fn()
        recent_fn = (
            (lambda m, _n=now: self.osc.speech.recent_speech_seconds(m, now=_n))
            if (self.osc is not None and hasattr(self.osc, "speech"))
            else (lambda _m: 0.0)
        )

        return EvaluationContext(
            idle_seconds=float(osc_snap.get("idle_seconds", 0.0)),
            recent_speech_fn=recent_fn,
            voice_received=bool(osc_snap.get("voice_received", False)),
            afk=osc_snap.get("afk"),
            mute_self=osc_snap.get("mute_self"),
            osc_online=bool(osc_snap.get("osc_online", False)),
            players_count=int(room.get("players_count", 0)),
            instance_type=parse_instance_type(room.get("location", "")),
            world_name=str(room.get("world_name", "") or ""),
            in_room=in_room,
            room_duration_minutes=room_dur_min,
            friends_in_room=int(room.get("friends_in_room", 0)),
            room_user_ids=set(room.get("room_user_ids") or set()),
            room_user_names=dict(room.get("room_user_names") or {}),
            radar_matched_total=int(room.get("radar_matched_total", 0)),
            radar_matched_by_rule=dict(room.get("radar_matched_by_rule") or {}),
            radar_matched_names=list(room.get("radar_matched_names") or []),
            local_hour=dt.hour,
            local_minute=dt.minute,
            local_weekday=dt.weekday(),
        )

    @staticmethod
    def _fetch_remote_me(api):
        """无锁执行 GET /auth/user，返回 (me_dict_or_None, exc_or_None)。"""
        try:
            me = api.get_me()
            return (me if isinstance(me, dict) else None), None
        except Exception as exc:
            return None, exc

    def _apply_remote_me_locked(self, me, exc):
        """在持有 self._lock 时应用 GET /auth/user 结果并检查手动覆盖。"""
        if exc is not None:
            if isinstance(exc, VRChatAPIError) and exc.status == 401:
                self.cookie_valid = False
                self._set_api_error_locked(code="401", spec=i18n.spec("presence.engine.err_401"))
            else:
                self._set_api_error_locked(
                    code="",
                    spec=getattr(exc, "i18n_spec", None),
                    raw=str(exc),
                )
            return None

        if not isinstance(me, dict):
            return None
        self.cookie_valid = True
        self._set_api_error_locked()
        if me.get("id"):
            self.me_uid = me["id"]
        remote_status = str(me.get("status") or "")
        remote_desc = str(me.get("statusDescription") or "")
        remote_pair = (remote_status, remote_desc)
        self.last_remote_status = remote_pair

        if self.last_set_status is not None:
            if remote_pair != self.last_set_status:
                if not self.manual_override_paused:
                    self.manual_override_paused = True
                    self._append_history(
                        from_status=self.last_set_status[0],
                        from_desc=self.last_set_status[1],
                        to_status=remote_status,
                        to_desc=remote_desc,
                        rule_name="-",
                        reason_spec=i18n.spec("presence.engine.reason_manual_override"),
                    )
            else:
                if self.manual_override_paused:
                    self.manual_override_paused = False
                    self._append_history(
                        from_status=remote_status,
                        from_desc=remote_desc,
                        to_status=remote_status,
                        to_desc=remote_desc,
                        rule_name="-",
                        reason_spec=i18n.spec("presence.engine.reason_auto_resume"),
                    )
        return remote_pair

    def _poll_remote_status(self):
        """调用 GET /auth/user 获取当前用户 id、status、statusDescription，并更新手动覆盖状态（不持锁发网络请求）。"""
        with self._lock:
            api = self.api
            gen = self._api_gen
            if not api or not getattr(api, "configured", False):
                self.cookie_valid = False
                self._set_api_error_locked(code="no_cookie", spec=i18n.spec("presence.engine.err_no_cookie"))
                return None

        me, exc = self._fetch_remote_me(api)

        with self._lock:
            if self._api_gen != gen or self.api is not api:
                return None
            return self._apply_remote_me_locked(me, exc)

    def _reset_api_backoff_locked(self):
        self._api_fail_count = 0
        self._api_retry_after = 0.0

    def _record_api_failure_locked(self, now: float):
        self._api_fail_count += 1
        base = max(5.0, float(self.get_min_switch_interval()))
        cap = max(600.0, base)
        exp = min(self._api_fail_count - 1, 10)
        delay = min(cap, base * (2 ** exp))
        self._api_retry_after = now + delay

    def _append_history(self, from_status, from_desc, to_status, to_desc, rule_name, reason="", reason_spec=None):
        if i18n.is_spec(reason_spec):
            reason = i18n.render_spec(reason_spec)
        entry = {
            "time": self._wall_time_fn(),
            "from_status": from_status or "",
            "from_desc": from_desc or "",
            "to_status": to_status or "",
            "to_desc": to_desc or "",
            "rule": rule_name or "",
            "reason": reason or "",
        }
        if i18n.is_spec(reason_spec):
            entry["reason_spec"] = reason_spec
        self.history.appendleft(entry)

    def _append_failure_history(self, from_status, from_desc, to_status, to_desc, rule_name,
                                base_reason="", reason_spec=None):
        """连续相同的失败原因只记一条并合并为「原因 (×N)」，避免刷屏。"""
        if i18n.is_spec(reason_spec):
            base = i18n.render_spec(reason_spec)
            dedupe_key = reason_spec
        elif base_reason:
            base = str(base_reason)
            dedupe_key = base
        else:
            reason_spec = i18n.spec("presence.engine.reason_switch_failed_generic")
            base = i18n.render_spec(reason_spec)
            dedupe_key = reason_spec
        if self.history:
            head = self.history[0]
            head_key = head.get("reason_spec") if i18n.is_spec(head.get("reason_spec")) else head.get("raw_reason")
            if head.get("is_failure") and head_key == dedupe_key:
                cnt = int(head.get("fail_count", 1)) + 1
                head["fail_count"] = cnt
                head["time"] = self._wall_time_fn()
                head["reason"] = "%s (×%d)" % (base, cnt)
                return
        entry = {
            "time": self._wall_time_fn(),
            "from_status": from_status or "",
            "from_desc": from_desc or "",
            "to_status": to_status or "",
            "to_desc": to_desc or "",
            "rule": rule_name or "",
            "reason": base,
            "is_failure": True,
            "raw_reason": base,
            "fail_count": 1,
        }
        if i18n.is_spec(reason_spec):
            entry["reason_spec"] = reason_spec
        self.history.appendleft(entry)

    def step(self):
        """执行一次完整评估（线程安全，网络请求在锁外执行以免阻塞界面）。"""
        now = self._time_fn()
        triggered_reminders = []
        api_plan = None

        with self._lock:
            self._refresh_vrc_running(now)
            if self.timed_pause_until > 0 and now >= self.timed_pause_until:
                self.timed_pause_until = 0.0

            ctx = self._build_context(now)
            self._last_context = ctx

            status_rules = self.get_status_rules()
            reminder_rules = self.get_reminder_rules()

            # 若启用了需要好友列表的规则，提醒 matcher 按需拉取
            if self.matcher and hasattr(self.matcher, "refresh_friends_if_needed"):
                if rules_require_friends(status_rules, reminder_rules):
                    self.matcher.refresh_friends_if_needed()

            # 1. 评估状态规则（从上到下，命中第一条即停）
            new_eval = {}
            matched_idx = None
            matched_rule = None
            for idx, rule in enumerate(status_rules):
                conds = rule.get("conditions") or []
                cond_res = [evaluate_condition(c, ctx) for c in conds]
                all_ok = True if rule.get("is_fallback") else all(ok for ok, _ in cond_res)
                new_eval[rule["id"]] = {"matched": bool(rule.get("enabled", True) and all_ok), "conds": cond_res}
                if matched_rule is None and rule.get("enabled", True) and all_ok:
                    matched_idx = idx
                    matched_rule = rule

            if matched_rule is None:
                matched_idx = len(status_rules) - 1
                matched_rule = status_rules[-1]

            # 2. 保持时间与高优先级抢占
            prev_idx = next((i for i, r in enumerate(status_rules) if r["id"] == self.active_rule_id), None)
            if prev_idx is not None and status_rules[prev_idx].get("enabled", True) and now < self.hold_until:
                if matched_idx < prev_idx:
                    # 严格更靠上的规则抢占
                    chosen_rule = matched_rule
                    self.hold_until = now + max(0, int(chosen_rule.get("hold_seconds", 0)))
                elif matched_idx == prev_idx:
                    # 本规则仍在命中，刷新保持期
                    chosen_rule = status_rules[prev_idx]
                    self.hold_until = max(self.hold_until, now + max(0, int(chosen_rule.get("hold_seconds", 0))))
                else:
                    # 保持期内保持原规则，不延长 hold_until
                    chosen_rule = status_rules[prev_idx]
            else:
                chosen_rule = matched_rule
                self.hold_until = now + max(0, int(chosen_rule.get("hold_seconds", 0)))

            self.active_rule_id = chosen_rule["id"]
            self.active_rule_name = chosen_rule["name"]
            self.effective_status = chosen_rule.get("status", STATUS_KEEP)
            self.effective_status_text = format_presence_text(
                chosen_rule.get("status_text", ""), ctx, rule_name=chosen_rule["name"]
            )
            self.effective_overlay_text = format_presence_text(
                chosen_rule.get("overlay_text", "") or chosen_rule["name"],
                ctx,
                rule_name=chosen_rule["name"],
            )

            # 3. 评估提醒规则（独立评估，上升沿触发 + 冷却）
            rem_enabled = self.is_reminder_enabled()
            for rrule in reminder_rules:
                rid = rrule["id"]
                conds = rrule.get("conditions") or []
                cond_res = [evaluate_condition(c, ctx) for c in conds]
                all_ok = bool(conds) and all(ok for ok, _ in cond_res)
                new_eval[rid] = {"matched": bool(rrule.get("enabled", True) and all_ok), "conds": cond_res}

                st = self._reminder_state.setdefault(rid, {"was_satisfied": False, "last_triggered_at": None})
                if not rem_enabled or not self.vrc_running or not rrule.get("enabled", True) or not ctx.voice_received:
                    st["was_satisfied"] = False
                    continue

                if not st["was_satisfied"] and all_ok:
                    cooldown_sec = max(0.0, float(rrule.get("cooldown_minutes", 10)) * 60.0)
                    last_trig = st["last_triggered_at"]
                    if last_trig is None or (now - last_trig >= cooldown_sec):
                        st["last_triggered_at"] = now
                        msg = format_presence_text(
                            rrule.get("text", ""),
                            ctx,
                            rule_name=rrule["name"],
                            append_radar=bool(rrule.get("append_radar_matches", False)),
                        )
                        triggered_reminders.append({
                            "type": "presence_reminder",
                            "rule_id": rid,
                            "rule_name": rrule["name"],
                            "text": msg,
                            "play_sound": bool(rrule.get("play_sound", False)),
                        })
                st["was_satisfied"] = all_ok

            self._rule_eval = new_eval

            # 4. 计划自动切换 / 手动覆盖轮询（不持锁发起网络请求）
            auto_on = self.is_auto_switch_enabled()
            paused = self.manual_override_paused or (self.timed_pause_until > now)
            has_api = self.api is not None and bool(getattr(self.api, "configured", False))

            if not has_api:
                self.cookie_valid = False
                if auto_on:
                    self._set_api_error_locked(code="no_cookie", spec=i18n.spec("presence.engine.err_no_cookie"))
            elif self._api_error_code == "no_cookie":
                self._set_api_error_locked()

            if auto_on and self.vrc_running and has_api and not self._api_inflight and now >= self._api_retry_after:
                need_switch = False
                desired_pair = None
                if not paused and self.effective_status != STATUS_KEEP and ctx.voice_received:
                    desired_status = self.effective_status
                    desired_desc = truncate_status_description(self.effective_status_text)
                    desired_pair = (desired_status, desired_desc)
                    if desired_pair != self.last_set_status and desired_pair != self._last_desired_pair:
                        min_interval = self.get_min_switch_interval()
                        interval_ok = (self.last_api_switch_at is None) or (now - self.last_api_switch_at >= min_interval)
                        if interval_ok:
                            need_switch = True

                need_poll = (self.last_set_status is not None or self.manual_override_paused) and (
                    self._last_manual_poll_at is None or (now - self._last_manual_poll_at >= self.manual_poll_interval)
                )

                if need_switch:
                    self._last_manual_poll_at = now
                    self._api_inflight = True
                    api_plan = {
                        "kind": "switch",
                        "api": self.api,
                        "gen": self._api_gen,
                        "desired_pair": desired_pair,
                        "rule_name": self.active_rule_name,
                        "now": now,
                    }
                elif need_poll:
                    self._last_manual_poll_at = now
                    self._api_inflight = True
                    api_plan = {
                        "kind": "poll",
                        "api": self.api,
                        "gen": self._api_gen,
                        "now": now,
                    }

        for rem in triggered_reminders:
            if rem.get("play_sound") and self._sound_fn:
                try:
                    self._sound_fn()
                except Exception:
                    pass
            self._emit(rem)

        self._emit_state()

        if api_plan is not None:
            try:
                self._run_api_plan(api_plan)
            finally:
                with self._lock:
                    self._api_inflight = False
            self._emit_state()

    def _run_api_plan(self, plan):
        """在无锁状态下执行计划好的 GET / PUT，仅在读写内存状态时短暂持锁。"""
        api = plan["api"]
        gen = plan["gen"]
        me, me_exc = self._fetch_remote_me(api)

        put_info = None
        with self._lock:
            if self._api_gen != gen or self.api is not api:
                return
            cur_now = self._time_fn()
            remote_pair = self._apply_remote_me_locked(me, me_exc)
            if remote_pair is None:
                self._record_api_failure_locked(cur_now)
                if plan["kind"] == "switch":
                    dp = plan["desired_pair"]
                    err_part = self._api_error_spec or self.api_error or i18n.spec("presence.engine.reason_fetch_failed")
                    self._append_failure_history(
                        from_status="-",
                        from_desc="",
                        to_status=dp[0],
                        to_desc=dp[1],
                        rule_name=plan["rule_name"],
                        reason_spec=i18n.spec("presence.engine.reason_switch_failed", err=err_part),
                    )
                return

            if self.manual_override_paused or not self.is_auto_switch_enabled() or not self.vrc_running:
                self._reset_api_backoff_locked()
                return
            if self.timed_pause_until > cur_now or self.effective_status == STATUS_KEEP or not self._last_context.voice_received:
                self._reset_api_backoff_locked()
                return
            desired_pair = (self.effective_status, truncate_status_description(self.effective_status_text))
            if desired_pair == self.last_set_status or (self.last_set_status is not None and desired_pair == self._last_desired_pair):
                self._reset_api_backoff_locked()
                return
            min_interval = self.get_min_switch_interval()
            interval_ok = (self.last_api_switch_at is None) or (cur_now - self.last_api_switch_at >= min_interval)
            if not interval_ok:
                self._reset_api_backoff_locked()
                return
            if remote_pair == desired_pair:
                self._reset_api_backoff_locked()
                self.last_set_status = desired_pair
                self._last_desired_pair = desired_pair
                return
            put_info = (self.me_uid, desired_pair[0], desired_pair[1], remote_pair, self.active_rule_name)

        uid, desired_status, desired_desc, remote_pair, rule_name = put_info
        put_res = None
        put_exc = None
        try:
            put_res = api.update_status(
                uid,
                status=desired_status,
                status_description=desired_desc,
            )
        except Exception as exc:
            put_exc = exc

        with self._lock:
            if self._api_gen != gen or self.api is not api:
                return
            if put_exc is None:
                self._reset_api_backoff_locked()
                actual_status = desired_status
                actual_desc = desired_desc
                if isinstance(put_res, dict):
                    if put_res.get("status") is not None:
                        actual_status = str(put_res.get("status"))
                    if put_res.get("statusDescription") is not None:
                        actual_desc = str(put_res.get("statusDescription"))
                actual_pair = (actual_status, actual_desc)
                self.cookie_valid = True
                self._set_api_error_locked()
                self.last_set_status = actual_pair
                self._last_desired_pair = (desired_status, desired_desc)
                self.last_remote_status = actual_pair
                self.last_api_switch_at = plan["now"]
                self._append_history(
                    from_status=remote_pair[0],
                    from_desc=remote_pair[1],
                    to_status=actual_status,
                    to_desc=actual_desc,
                    rule_name=rule_name,
                    reason_spec=i18n.spec("presence.engine.reason_rule_switch"),
                )
            else:
                self._record_api_failure_locked(self._time_fn())
                if isinstance(put_exc, VRChatAPIError) and put_exc.status == 401:
                    self.cookie_valid = False
                    self._set_api_error_locked(code="401", spec=i18n.spec("presence.engine.err_401"))
                else:
                    self._set_api_error_locked(
                        code="",
                        spec=getattr(put_exc, "i18n_spec", None),
                        raw=str(put_exc),
                    )
                err_part = getattr(put_exc, "i18n_spec", None) or str(put_exc)
                self._append_failure_history(
                    from_status=remote_pair[0],
                    from_desc=remote_pair[1],
                    to_status=desired_status,
                    to_desc=desired_desc,
                    rule_name=rule_name,
                    reason_spec=i18n.spec("presence.engine.reason_switch_failed", err=err_part),
                )

    def get_state(self) -> dict:
        now = self._time_fn()
        with self._lock:
            osc_snap = self.osc.get_snapshot(now=now, vrc_running=self.vrc_running) if self.osc is not None else {}
            auto_on = self.is_auto_switch_enabled()
            rem_on = self.is_reminder_enabled()
            timed_left = max(0.0, self.timed_pause_until - now) if self.timed_pause_until > now else 0.0
            hold_left = max(0.0, self.hold_until - now) if self.hold_until > now else 0.0
            if self._api_error_spec is not None:
                self.api_error = i18n.render_spec(self._api_error_spec)

            # 显示用的状态灯颜色
            display_status = self.effective_status
            if display_status == STATUS_KEEP and self.last_remote_status:
                display_status = self.last_remote_status[0] or STATUS_KEEP
            no_voice = not bool(osc_snap.get("voice_received", False))
            if self.manual_override_paused or timed_left > 0 or no_voice:
                # 未收到 Voice 时不会切换状态，灯也显示为灰色，避免误以为已切到蓝灯
                dot_color = "#888888"
            else:
                dot_color = STATUS_COLORS.get(display_status, "#888888")

            return {
                "type": "presence_state",
                "auto_switch_enabled": auto_on,
                "reminder_enabled": rem_on,
                "vrc_running": self.vrc_running,
                "osc": osc_snap,
                "active_rule_id": self.active_rule_id,
                "active_rule_name": self.active_rule_name,
                "hold_remaining": hold_left,
                "effective_status": self.effective_status,
                "effective_status_label": status_short_label(self.effective_status),
                "effective_status_text": self.effective_status_text,
                "effective_overlay_text": self.effective_overlay_text,
                "dot_color": dot_color,
                "manual_override_paused": self.manual_override_paused,
                "timed_pause_remaining": timed_left,
                "last_remote_status": self.last_remote_status,
                "last_set_status": self.last_set_status,
                "cookie_valid": self.cookie_valid,
                "api_error": self.api_error,
                "api_error_code": self._api_error_code,
                "rule_eval": dict(self._rule_eval),
                "context": self._last_context,
            }

    def _emit(self, event: dict):
        for sink in list(self.sinks):
            try:
                sink(event)
            except Exception:
                pass

    def _emit_state(self, force=False):
        st = self.get_state()
        osc = st.get("osc") or {}
        sig = (
            st["auto_switch_enabled"],
            st["reminder_enabled"],
            st["vrc_running"],
            st["active_rule_id"],
            st["effective_status"],
            st["effective_overlay_text"],
            st["dot_color"],
            st["manual_override_paused"],
            int(st["timed_pause_remaining"] // 10),
            st["cookie_valid"],
            st["api_error"],
            osc.get("osc_online"),
            osc.get("voice_received"),
            int(osc.get("idle_seconds", 0) // 10),
        )
        if force or sig != self._last_state_sig:
            self._last_state_sig = sig
            self._emit(st)
