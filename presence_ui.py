"""「状态切换」与「提醒」顶层主面板选项卡及复用组件。

结构：
- ConditionListEditor：可复用的 14 种触发条件编辑器（带实时绿 ✓ / 红 ✕ 刷新）
- SensorStatusStrip：可复用的运行状态指示条（VRChat / OSC / 说话检测 / 可选 Cookie）与告警区
- _EngineRuleTab：基于 PresenceEngine 的规则选项卡基类（防抖写回 + 定时轮询 + 销毁清理）
- PresenceTab：「状态切换」顶层选项卡（状态灯总览 + 状态规则 / 切换记录）
- ReminderTab：「提醒」顶层选项卡（提醒总开关 + 提醒规则列表与条件编辑）
"""
import copy
import json
import time
import tkinter as tk
from tkinter import ttk, filedialog

import theme
from theme import BG, BG_ALT, BG_CARD, BG_INPUT, BORDER, FG, FG_DIM, ACCENT, OK, WARN, ERR
from overlay import short_text
from presence_rules import (
    CONDITION_REGISTRY,
    INSTANCE_TYPES,
    INSTANCE_TYPE_LABELS,
    STATUS_COLORS,
    STATUS_KEEP,
    STATUS_LABELS,
    STATUS_SHORT_LABELS,
    VALID_TARGET_STATUSES,
    WEEKDAY_NAMES,
    list_condition_specs,
    load_presence_rules_payload,
    new_condition,
    new_presence_rule_id,
    normalize_reminder_rules,
    normalize_status_rules,
    reminder_rule_signature,
    reminder_rules_payload,
    status_rule_signature,
    status_rules_payload,
    summarize_condition,
)

WRITEBACK_DEBOUNCE_MS = 280
OP_DISPLAY_LIST = ["≥", ">", "=", "≤", "<"]
OP_FROM_DISPLAY = {"≥": ">=", ">": ">", "=": "=", "≤": "<=", "<": "<"}
OP_TO_DISPLAY = {v: k for k, v in OP_FROM_DISPLAY.items()}

STATUS_VALUES = list(VALID_TARGET_STATUSES)
STATUS_DISPLAY_LIST = [STATUS_LABELS[s] for s in STATUS_VALUES]
STATUS_FROM_DISPLAY = {STATUS_LABELS[s]: s for s in STATUS_VALUES}

INSTANCE_DISPLAY_LIST = [INSTANCE_TYPE_LABELS[t] for t in INSTANCE_TYPES]
INSTANCE_FROM_DISPLAY = {INSTANCE_TYPE_LABELS[t]: t for t in INSTANCE_TYPES}


def _btn(parent, text, command, style="Tool.TButton"):
    units = sum(2 if ord(c) > 127 else 1 for c in text)
    return ttk.Button(parent, text=text, command=command, style=style, width=units + 2)


def _fmt_duration(seconds):
    if seconds is None:
        return "-"
    sec = max(0, int(seconds))
    if sec < 60:
        return "%d 秒" % sec
    m, s = divmod(sec, 60)
    if m < 60:
        return "%d 分 %02d 秒" % (m, s)
    h, m = divmod(m, 60)
    return "%d 小时 %d 分" % (h, m)


def _fmt_age(age):
    if age is None:
        return "未收到"
    sec = max(0, int(age))
    if sec < 60:
        return "%ds前" % sec
    m, s = divmod(sec, 60)
    return "%dm%02ds前" % (m, s)


class ConditionListEditor(ttk.Frame):
    """可复用的条件列表编辑器，支持所有 14 种条件与实时绿 ✓ / 红 ✕ 状态更新。"""

    def __init__(self, parent, config, matcher=None, get_api=None, on_change=None):
        super().__init__(parent)
        self.config = config
        self.matcher = matcher
        self.get_api = get_api or (lambda: None)
        self.on_change = on_change
        self._conditions = []
        self._row_widgets = []    # [{"status_lbl": Label, ...}, ...]
        self._radar_choices = []  # [(rule_id, display_label), ...]

        # 顶部添加条件栏
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 4))
        ttk.Label(bar, text="触发条件（全部满足才命中）", style="Head.TLabel").pack(side="left")

        specs = list_condition_specs()
        self._spec_labels = ["[%s] %s" % (s["category"], s["label"]) for s in specs]
        self._label_to_type = {lbl: s["type"] for lbl, s in zip(self._spec_labels, specs)}

        add_box = ttk.Frame(bar)
        add_box.pack(side="right")
        self._add_var = tk.StringVar(value=self._spec_labels[0] if self._spec_labels else "")
        self._add_combo = ttk.Combobox(
            add_box, textvariable=self._add_var, values=self._spec_labels,
            state="readonly", width=24,
        )
        self._add_combo.pack(side="left")
        _btn(add_box, "＋添加条件", self._add_condition).pack(side="left", padx=(6, 0))

        # 条件列表滚动容器
        wrap = ttk.Frame(self)
        wrap.pack(fill="both", expand=True)
        wrap.columnconfigure(0, weight=1)
        wrap.rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(wrap, highlightthickness=1, highlightbackground=BORDER,
                                bg=BG_ALT, height=theme.px(140))
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=BG_ALT)
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.create_window((0, 0), window=self.inner, anchor="nw", tags="inner")
        self.canvas.configure(yscrollcommand=scroll.set)
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure("inner", width=e.width - 2))
        self.canvas.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")

    def set_conditions(self, conditions):
        self._conditions = [copy.deepcopy(c) for c in (conditions or [])]
        self._rebuild_rows()

    def get_conditions(self):
        return [copy.deepcopy(c) for c in self._conditions]

    def refresh_radar_choices(self):
        choices = [("", "任一雷达规则")]
        for r in (self.config.rules or []):
            if isinstance(r, dict) and r.get("id"):
                choices.append((r["id"], "%s (%s)" % (short_text(r.get("name", ""), 14), r["id"][:10])))
        self._radar_choices = choices

    def _emit_change(self, immediate=False):
        if self.on_change:
            self.on_change(immediate=immediate)

    def _add_condition(self):
        ctype = self._label_to_type.get(self._add_var.get())
        if not ctype:
            return
        self._conditions.append(new_condition(ctype))
        self._rebuild_rows()
        self._emit_change(immediate=True)

    def _remove_condition(self, idx):
        if 0 <= idx < len(self._conditions):
            del self._conditions[idx]
            self._rebuild_rows()
            self._emit_change(immediate=True)

    def _rebuild_rows(self):
        self.refresh_radar_choices()
        for w in self.inner.winfo_children():
            w.destroy()
        self._row_widgets.clear()

        if not self._conditions:
            tk.Label(
                self.inner, text="（暂无条件 · 点击右上角「＋添加条件」）",
                bg=BG_ALT, fg=FG_DIM, font=(theme.FONT, 9), pady=12,
            ).pack(fill="x")
            return

        for idx, cond in enumerate(self._conditions):
            card = tk.Frame(self.inner, bg=BG_CARD, highlightthickness=1, highlightbackground=BORDER)
            card.pack(fill="x", padx=4, pady=3)

            # 左侧实时命中指示（绿 ✓ / 红 ✕ + 当前值）
            status_lbl = tk.Label(
                card, text="· 评估中", bg=BG_CARD, fg=FG_DIM,
                font=(theme.FONT, 9, "bold"), width=18, anchor="w", padx=6,
            )
            status_lbl.pack(side="left", pady=4)

            # 右侧移除按钮
            del_btn = _btn(card, "移除", lambda i=idx: self._remove_condition(i))
            del_btn.pack(side="right", padx=6, pady=3)

            # 中间参数控件
            body = tk.Frame(card, bg=BG_CARD)
            body.pack(side="left", fill="x", expand=True, pady=3)
            self._build_cond_inputs(body, idx, cond)
            self._row_widgets.append({"status_lbl": status_lbl})

    def update_live_eval(self, cond_evals):
        """原地刷新每条条件的绿 ✓ / 红 ✕ 实时值，不重建控件以免丢失焦点。"""
        for idx, info in enumerate(self._row_widgets):
            lbl = info["status_lbl"]
            if not cond_evals or idx >= len(cond_evals):
                lbl.config(text="· 未评估", fg=FG_DIM)
                continue
            ok, disp = cond_evals[idx]
            prefix = "✓" if ok else "✕"
            color = OK if ok else ERR
            text = "%s %s" % (prefix, short_text(str(disp or ""), 15))
            lbl.config(text=text, fg=color)

    def _lbl(self, parent, text):
        return tk.Label(parent, text=text, bg=BG_CARD, fg=FG, font=(theme.FONT, 9))

    def _dim(self, parent, text):
        return tk.Label(parent, text=text, bg=BG_CARD, fg=FG_DIM, font=(theme.FONT, 9))

    def _op_combo(self, parent, cond, key="operator"):
        var = tk.StringVar(value=OP_TO_DISPLAY.get(cond.get(key, ">="), "≥"))
        cb = ttk.Combobox(parent, textvariable=var, values=OP_DISPLAY_LIST, width=3, state="readonly")

        def on_sel(*_):
            cond[key] = OP_FROM_DISPLAY.get(var.get(), ">=")
            self._emit_change(immediate=True)

        var.trace_add("write", on_sel)
        return cb

    def _num_entry(self, parent, cond, key, default, is_float=False, width=6):
        var = tk.StringVar(value=str(cond.get(key, default)))
        ent = ttk.Entry(parent, textvariable=var, width=width)

        def on_edit(*_):
            raw = var.get().strip()
            try:
                val = float(raw) if is_float else int(raw)
                cond[key] = max(0, val)
                self._emit_change(immediate=False)
            except ValueError:
                pass

        var.trace_add("write", on_edit)
        return ent

    def _build_cond_inputs(self, parent, idx, cond):
        ctype = cond.get("type", "")

        if ctype == "speech_idle":
            self._lbl(parent, "距上次开口").pack(side="left")
            self._op_combo(parent, cond).pack(side="left", padx=4)
            self._num_entry(parent, cond, "minutes", 10, is_float=True).pack(side="left")
            self._dim(parent, "分钟").pack(side="left", padx=(4, 0))

        elif ctype == "speech_recent":
            self._lbl(parent, "最近").pack(side="left")
            self._num_entry(parent, cond, "minutes", 3, is_float=True, width=5).pack(side="left", padx=3)
            self._lbl(parent, "分钟说话").pack(side="left")
            self._op_combo(parent, cond).pack(side="left", padx=4)
            self._num_entry(parent, cond, "seconds", 5, is_float=True, width=5).pack(side="left")
            self._dim(parent, "秒").pack(side="left", padx=(4, 0))

        elif ctype in ("afk", "mute_self", "osc_online"):
            titles = {
                "afk": ("AFK 状态 =", "是", "否"),
                "mute_self": ("游戏内闭麦 =", "是", "否"),
                "osc_online": ("OSC 连接状态 =", "在线", "离线"),
            }
            label_txt, t_lbl, f_lbl = titles[ctype]
            self._lbl(parent, label_txt).pack(side="left")
            var = tk.StringVar(value=t_lbl if bool(cond.get("value", True)) else f_lbl)
            cb = ttk.Combobox(parent, textvariable=var, values=[t_lbl, f_lbl], width=6, state="readonly")
            cb.pack(side="left", padx=6)
            var.trace_add("write", lambda *_: (
                cond.__setitem__("value", var.get() == t_lbl),
                self._emit_change(immediate=True),
            ))

        elif ctype == "players_count":
            self._lbl(parent, "房间人数").pack(side="left")
            self._op_combo(parent, cond).pack(side="left", padx=4)
            self._num_entry(parent, cond, "value", 2, is_float=False).pack(side="left")
            self._dim(parent, "人").pack(side="left", padx=(4, 0))

        elif ctype == "instance_type":
            self._lbl(parent, "实例类型 =").pack(side="left")
            cur_val = str(cond.get("value", "public"))
            var = tk.StringVar(value=INSTANCE_TYPE_LABELS.get(cur_val, cur_val))
            cb = ttk.Combobox(parent, textvariable=var, values=INSTANCE_DISPLAY_LIST, width=18, state="readonly")
            cb.pack(side="left", padx=6)
            var.trace_add("write", lambda *_: (
                cond.__setitem__("value", INSTANCE_FROM_DISPLAY.get(var.get(), "public")),
                self._emit_change(immediate=True),
            ))

        elif ctype == "world_name_contains":
            self._lbl(parent, "世界名包含").pack(side="left")
            var = tk.StringVar(value=str(cond.get("keyword", "")))
            ttk.Entry(parent, textvariable=var, width=20).pack(side="left", padx=6, fill="x", expand=True)
            var.trace_add("write", lambda *_: (
                cond.__setitem__("keyword", var.get()),
                self._emit_change(immediate=False),
            ))

        elif ctype == "room_duration":
            self._lbl(parent, "进入当前房间").pack(side="left")
            self._op_combo(parent, cond).pack(side="left", padx=4)
            self._num_entry(parent, cond, "minutes", 5, is_float=True).pack(side="left")
            self._dim(parent, "分钟").pack(side="left", padx=(4, 0))

        elif ctype == "friends_in_room":
            self._lbl(parent, "房间好友数").pack(side="left")
            self._op_combo(parent, cond).pack(side="left", padx=4)
            self._num_entry(parent, cond, "value", 1, is_float=False).pack(side="left")
            self._dim(parent, "位").pack(side="left", padx=(4, 0))

        elif ctype == "specific_users_in_room":
            self._lbl(parent, "指定玩家").pack(side="left")
            mode_var = tk.StringVar(value="全部在场" if cond.get("mode") == "all" else "任一在场")
            cb = ttk.Combobox(parent, textvariable=mode_var, values=["任一在场", "全部在场"], width=9, state="readonly")
            cb.pack(side="left", padx=4)
            mode_var.trace_add("write", lambda *_: (
                cond.__setitem__("mode", "all" if mode_var.get() == "全部在场" else "any"),
                self._emit_change(immediate=True),
            ))

            users_lbl = self._dim(parent, "")
            users_lbl.pack(side="left", padx=4)

            def sync_users_lbl():
                ulist = cond.get("users") or []
                if not ulist:
                    users_lbl.config(text="(未选人)")
                else:
                    names = [u.get("name") or u.get("user_id", "?") for u in ulist[:2]]
                    tail = "等%d人" % len(ulist) if len(ulist) > 2 else ""
                    users_lbl.config(text="、".join(names) + tail)

            sync_users_lbl()

            def pick_user():
                from user_search_dialog import UserSearchDialog

                def on_pick(user):
                    uid = user.get("id", "")
                    if not uid:
                        return
                    ulist = list(cond.get("users") or [])
                    if not any(u.get("user_id") == uid for u in ulist):
                        ulist.append({"user_id": uid, "name": user.get("displayName", "")})
                        cond["users"] = ulist
                        sync_users_lbl()
                        self._emit_change(immediate=True)

                UserSearchDialog(self, self.get_api, on_pick, title="搜索玩家加入条件名单")

            def clear_users():
                cond["users"] = []
                sync_users_lbl()
                self._emit_change(immediate=True)

            _btn(parent, "搜索添加…", pick_user).pack(side="left", padx=(4, 2))
            _btn(parent, "清空", clear_users).pack(side="left")

        elif ctype == "radar_matches_count":
            self._lbl(parent, "命中规则").pack(side="left")
            id_to_lbl = dict(self._radar_choices)
            lbl_to_id = {lbl: rid for rid, lbl in self._radar_choices}
            cur_rid = str(cond.get("rule_id") or "")
            cur_lbl = id_to_lbl.get(cur_rid, "任一雷达规则" if not cur_rid else cur_rid)
            var = tk.StringVar(value=cur_lbl)
            cb = ttk.Combobox(parent, textvariable=var, values=[lbl for _, lbl in self._radar_choices],
                              width=18, state="readonly")
            cb.pack(side="left", padx=4)
            var.trace_add("write", lambda *_: (
                cond.__setitem__("rule_id", lbl_to_id.get(var.get(), "")),
                self._emit_change(immediate=True),
            ))
            self._op_combo(parent, cond).pack(side="left", padx=2)
            self._num_entry(parent, cond, "value", 1, is_float=False, width=4).pack(side="left")
            self._dim(parent, "人").pack(side="left", padx=(3, 0))

        elif ctype == "time_range":
            self._lbl(parent, "时间段").pack(side="left")
            s_var = tk.StringVar(value=str(cond.get("start", "22:00")))
            e_var = tk.StringVar(value=str(cond.get("end", "06:00")))
            ttk.Entry(parent, textvariable=s_var, width=6).pack(side="left", padx=4)
            self._dim(parent, "~").pack(side="left")
            ttk.Entry(parent, textvariable=e_var, width=6).pack(side="left", padx=4)
            s_var.trace_add("write", lambda *_: (
                cond.__setitem__("start", s_var.get().strip()),
                self._emit_change(immediate=False),
            ))
            e_var.trace_add("write", lambda *_: (
                cond.__setitem__("end", e_var.get().strip()),
                self._emit_change(immediate=False),
            ))

        elif ctype == "weekdays":
            self._lbl(parent, "星期").pack(side="left", padx=(0, 4))
            selected = set(cond.get("days") or [])
            day_vars = {}
            for d_idx, d_name in enumerate(WEEKDAY_NAMES):
                dv = tk.BooleanVar(value=d_idx in selected)
                day_vars[d_idx] = dv

                def on_day():
                    cond["days"] = [i for i in range(7) if day_vars[i].get()]
                    self._emit_change(immediate=True)

                ttk.Checkbutton(parent, text=d_name.replace("周", ""), variable=dv,
                                command=on_day).pack(side="left", padx=(0, 8))

        else:
            self._lbl(parent, summarize_condition(cond)).pack(side="left")


class SensorStatusStrip(ttk.Frame):
    """可复用的运行状态指示条（VRChat / OSC / 说话检测 / 可选 Cookie）与右侧告警文本。"""

    def __init__(self, parent, keys=("vrc", "osc", "voice")):
        super().__init__(parent)
        self._keys = tuple(keys)
        self._pills = {}
        self.detail_text = ""
        self._feedback_until = 0.0

        dot_sz = theme.px(8)
        for key in self._keys:
            pill = ttk.Frame(self)
            pill.pack(side="left", padx=(0, 14))
            c = tk.Canvas(pill, width=dot_sz, height=dot_sz, bg=BG, highlightthickness=0)
            c.pack(side="left", padx=(0, 4))
            lbl = ttk.Label(pill, text="", style="Dim.TLabel")
            lbl.pack(side="left")
            self._pills[key] = (c, lbl)
            for w in (pill, c, lbl):
                theme.add_tooltip(w, lambda: self.detail_text)

        self.warn_lbl = ttk.Label(self, text="", foreground=WARN)
        self.warn_lbl.pack(side="left", padx=(6, 0))

    def _set_pill(self, key, text, color):
        entry = self._pills.get(key)
        if not entry:
            return
        c, lbl = entry
        c.delete("all")
        d = theme.px(8) - 1
        c.create_oval(0, 0, d, d, fill=color, outline="")
        lbl.config(text=text)

    def show_feedback(self, text, color=OK, duration=4.0):
        self._feedback_until = time.monotonic() + float(duration)
        self.warn_lbl.config(text=text, foreground=color)

    def refresh(self, st, include_pause=False, include_cookie=False):
        osc = st.get("osc") or {}
        gray = "#5c6066"
        vrc_on = bool(st.get("vrc_running"))
        self._set_pill("vrc", "VRChat", OK if vrc_on else gray)

        if not vrc_on:
            osc_str, osc_color = "等待游戏", gray
        elif osc.get("osc_online"):
            osc_str, osc_color = "在线(%s)" % _fmt_age(osc.get("last_message_age")), OK
        else:
            osc_str, osc_color = "未收到消息", WARN
        self._set_pill("osc", "OSC", osc_color)

        if osc.get("is_speaking"):
            self._set_pill("voice", "正在说话", OK)
        elif osc.get("voice_received"):
            self._set_pill("voice", "已沉默 %s" % _fmt_duration(osc.get("idle_seconds", 0)), OK)
        else:
            self._set_pill("voice", "说话检测", WARN if vrc_on else gray)

        cookie = st.get("cookie_valid")
        if "cookie" in self._pills:
            self._set_pill("cookie", "Cookie", OK if cookie is True else (gray if cookie is None else WARN))

        mute_val = osc.get("mute_self")
        afk_val = osc.get("afk")
        mute_str = "未知" if mute_val is None else ("是" if mute_val else "否")
        afk_str = "未知" if afk_val is None else ("是" if afk_val else "否")
        idle_disp = _fmt_duration(osc.get("idle_seconds", 0)) if osc.get("voice_received") else "未收到 Voice"
        ages = osc.get("param_ages") or {}

        head_parts = ["VRChat: %s" % ("运行中" if vrc_on else "未运行"), "OSC: %s" % osc_str]
        if include_cookie:
            api_str = "正常" if cookie is True else ("未知" if cookie is None else "未就绪")
            head_parts.append("Cookie: %s" % api_str)
        self.detail_text = "\n".join([
            " · ".join(head_parts),
            "说话空闲: %s%s · Voice: %.2f" % (
                idle_disp,
                " [正在说话]" if osc.get("is_speaking") else "",
                float(osc.get("voice", 0.0)),
            ),
            "MuteSelf: %s · AFK: %s" % (mute_str, afk_str),
            "参数最后收到：Voice %s · MuteSelf %s · AFK %s" % (
                _fmt_age(ages.get("Voice")), _fmt_age(ages.get("MuteSelf")), _fmt_age(ages.get("AFK")),
            ),
        ])

        # 按优先级显示最相关的告警（临时导入/导出反馈期间不覆盖）
        if include_pause and st.get("manual_override_paused"):
            self.warn_lbl.config(text="⏸ 检测到手动改状态，已暂停自动切换", foreground=WARN)
        elif include_pause and st.get("timed_pause_remaining", 0) > 0:
            self.warn_lbl.config(
                text="⏸ 已暂停自动切换（剩余 %s）" % _fmt_duration(st["timed_pause_remaining"]),
                foreground=WARN,
            )
        elif vrc_on and not osc.get("osc_online"):
            self.warn_lbl.config(text="⚠ 收不到 VRChat 的 OSC（请在游戏动作菜单开启 OSC）", foreground=WARN)
        elif vrc_on and not osc.get("voice_received"):
            self.warn_lbl.config(text="⚠ 收不到 VRChat 的 Voice（检查 OSC）", foreground=WARN)
        elif include_cookie and st.get("api_error"):
            self.warn_lbl.config(text="⚠ %s" % st["api_error"], foreground=ERR)
        elif osc.get("start_error"):
            self.warn_lbl.config(text="⚠ OSC服务异常: %s" % osc["start_error"], foreground=ERR)
        elif time.monotonic() >= self._feedback_until:
            self.warn_lbl.config(text="")


class _EngineRuleTab(ttk.Frame):
    """基于 PresenceEngine 的规则选项卡基类：防抖写回、定时刷新与销毁清理。"""

    def __init__(self, parent, config, engine, matcher=None, get_api=None, poll_interval_ms=500):
        super().__init__(parent, padding=6)
        self.config = config
        self.engine = engine
        self.matcher = matcher
        self.get_api = get_api or (lambda: None)
        self._poll_interval_ms = int(poll_interval_ms)

        self._loading_globals = False
        self._pending_wb = {}
        self._wb_after = None
        self._poll_after = None
        self._destroyed = False
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _make_more_menu_btn(self, parent, tooltip, items):
        """创建右上角「⋯」更多操作按钮与深色弹出菜单。"""
        menu = tk.Menu(
            self, tearoff=0, bg=BG_CARD, fg=FG,
            activebackground="#34435c", activeforeground=FG, bd=0,
        )
        for label, cmd in items:
            menu.add_command(label=label, command=cmd)
        more_btn = ttk.Button(
            parent, text="⋯", style="Tool.TButton", width=3,
            command=lambda: menu.tk_popup(
                more_btn.winfo_rootx(), more_btn.winfo_rooty() + more_btn.winfo_height()
            ),
        )
        theme.add_tooltip(more_btn, tooltip)
        return more_btn, menu

    def _queue_wb(self, key, fn):
        self._pending_wb[key] = fn
        if self._wb_after:
            self.after_cancel(self._wb_after)
        self._wb_after = self.after(WRITEBACK_DEBOUNCE_MS, self.flush_pending)

    def flush_pending(self):
        if self._wb_after:
            self.after_cancel(self._wb_after)
            self._wb_after = None
        fns = list(self._pending_wb.values())
        self._pending_wb.clear()
        for fn in fns:
            try:
                fn()
            except Exception:
                pass

    def _clear_pending_wb(self):
        if self._wb_after:
            try:
                self.after_cancel(self._wb_after)
            except Exception:
                pass
            self._wb_after = None
        self._pending_wb.clear()

    def _start_polling(self, initial_delay_ms=200):
        self._poll_after = self.after(initial_delay_ms, self._poll)

    def _on_destroy(self, event=None):
        if event is None or event.widget is self:
            self._cancel_afters()

    def _cancel_afters(self):
        self._destroyed = True
        for attr in ("_poll_after", "_wb_after"):
            aid = getattr(self, attr, None)
            if aid:
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)

    def _poll(self):
        self._poll_after = None
        if self._destroyed:
            return
        try:
            if not self.winfo_exists():
                return
            self.refresh_live()
        except Exception:
            pass
        try:
            if not self._destroyed and self.winfo_exists():
                self._poll_after = self.after(self._poll_interval_ms, self._poll)
        except tk.TclError:
            pass

    def refresh_live(self):
        raise NotImplementedError

    def refresh_radar_rules(self):
        pass

    def reload_from_config(self):
        pass


class PresenceTab(_EngineRuleTab):
    """「状态切换」顶层选项卡：实时状态灯总览 + 状态规则 / 切换记录。"""

    def __init__(self, parent, config, engine, matcher=None, get_api=None):
        super().__init__(parent, config, engine, matcher=matcher, get_api=get_api)
        self._selected_status_id = None
        self._last_active_rule_id = None
        self._last_history_len = -1
        self._last_history_head = None

        self._status_cond_editor = None
        self._status_form_rule_id = None

        self._build_live_panel()
        self._build_sub_tabs()
        self._start_polling()

    # =====================================================================
    # 顶部常驻实时状态面板与状态切换开关
    # =====================================================================

    def _build_live_panel(self):
        """顶部实时面板：一眼看当前状态灯；连接细节收进悬停提示，有问题时才显示警告。"""
        box = ttk.Frame(self, padding=(4, 2, 4, 6))
        box.pack(fill="x")

        # 第 1 行：状态灯 + 目标状态（大字）+ 命中规则（小字）；右侧暂停/恢复 + 更多菜单
        row0 = ttk.Frame(box)
        row0.pack(fill="x")
        dot_sz = theme.px(12)
        self._dot_size = dot_sz
        self.live_dot = tk.Canvas(row0, width=dot_sz, height=dot_sz, bg=BG, highlightthickness=0)
        self.live_dot.pack(side="left", padx=(0, 8))
        self._draw_dot("#888888")
        self.live_status_lbl = ttk.Label(row0, text="初始化中…", style="Head.TLabel",
                                         font=(theme.FONT, 13, "bold"))
        self.live_status_lbl.pack(side="left")
        self.live_rule_lbl = ttk.Label(row0, text="", style="Dim.TLabel")
        self.live_rule_lbl.pack(side="left", padx=(10, 0))

        more_btn, self._more_menu = self._make_more_menu_btn(
            row0,
            tooltip="导入 / 导出状态规则",
            items=[
                ("导出状态规则…", self._export_status_rules),
                ("导入状态规则…", self._import_status_rules),
            ],
        )
        more_btn.pack(side="right")

        self.pause_btn = ttk.Button(row0, text="暂停 30 分钟", style="Tool.TButton", width=14,
                                    command=self._on_pause_toggle)
        self.pause_btn.pack(side="right", padx=(0, 6))

        # 第 2 行：连接状态小圆点（VRChat / OSC / 说话检测 / Cookie）+ 警告区
        self.sensor_strip = SensorStatusStrip(box, keys=("vrc", "osc", "voice", "cookie"))
        self.sensor_strip.pack(fill="x", pady=(6, 6))
        self.live_api_warn_lbl = self.sensor_strip.warn_lbl

        # 第 3 行：自动切换总开关与最短切换间隔（说话阈值统一放在「通用设置」）
        row2 = ttk.Frame(box)
        row2.pack(fill="x")
        self.auto_switch_var = tk.BooleanVar(value=self.engine.is_auto_switch_enabled())
        ttk.Checkbutton(row2, text="自动切换状态", variable=self.auto_switch_var,
                        command=self._on_auto_switch_toggle).pack(side="left")

        self.interval_var = tk.StringVar(value=str(self.config.get("presence", "min_switch_interval", default=60)))
        ttk.Label(row2, text="秒", style="Dim.TLabel").pack(side="right", padx=(3, 0))
        iv_entry = ttk.Entry(row2, textvariable=self.interval_var, width=5)
        iv_entry.pack(side="right")
        iv_lbl = ttk.Label(row2, text="切换间隔", style="Dim.TLabel")
        iv_lbl.pack(side="right", padx=(0, 4))
        self.interval_var.trace_add("write", lambda *_: self._on_interval_change())
        for w in (iv_entry, iv_lbl):
            theme.add_tooltip(w, "两次自动切换之间至少间隔多少秒，避免状态来回跳")

        ttk.Separator(self).pack(fill="x", pady=(0, 6))

    def _draw_dot(self, color):
        self.live_dot.delete("all")
        d = self._dot_size - 1
        self.live_dot.create_oval(0, 0, d, d, fill=color, outline="")

    def live_detail_text(self):
        """连接状态的详细数值（悬停提示里显示的内容）。"""
        return self.sensor_strip.detail_text

    def _on_pause_toggle(self):
        st = self.engine.get_state()
        if st["manual_override_paused"] or st["timed_pause_remaining"] > 0:
            self.engine.resume_auto_switch()
        else:
            self.engine.pause_for(1800)
        self.refresh_live()

    def _on_auto_switch_toggle(self):
        self.engine.set_auto_switch_enabled(bool(self.auto_switch_var.get()))

    def _on_interval_change(self):
        if self._loading_globals:
            return
        try:
            iv = max(0, int(float(self.interval_var.get())))
            self.config.set(iv, "presence", "min_switch_interval", defer=True)
            self.engine.reload_settings()
        except ValueError:
            pass

    # =====================================================================
    # 两个子标签页：状态规则 / 切换记录
    # =====================================================================

    def _build_sub_tabs(self):
        self.sub_notebook = ttk.Notebook(self)
        self.sub_notebook.pack(fill="both", expand=True)

        self.status_rules_frame = ttk.Frame(self.sub_notebook, padding=6)
        self.history_frame = ttk.Frame(self.sub_notebook, padding=6)

        self.sub_notebook.add(self.status_rules_frame, text=" 状态规则 ")
        self.sub_notebook.add(self.history_frame, text=" 切换记录 ")
        self.sub_notebook.bind("<<NotebookTabChanged>>", lambda _e: self.flush_pending())

        self._build_status_rules_tab()
        self._build_history_tab()

    # ---- 状态规则子页 ----

    def _status_rules(self):
        return normalize_status_rules(self.config.get("presence", "status_rules", default=None))

    def _save_status_rules(self, rules, select_id=None):
        norm = normalize_status_rules(rules)
        self.config.set(norm, "presence", "status_rules")
        if select_id:
            self._selected_status_id = select_id
        self._reload_status_tree()
        self.engine.reload_settings()

    def _build_status_rules_tab(self):
        bar = ttk.Frame(self.status_rules_frame)
        bar.pack(fill="x", pady=(0, 5))
        _btn(bar, "＋新增状态规则", self._add_status_rule).pack(side="left")
        _btn(bar, "复制", self._copy_status_rule).pack(side="left", padx=(4, 0))
        _btn(bar, "删除", self._del_status_rule).pack(side="left", padx=(4, 0))
        _btn(bar, "上移", lambda: self._move_status_rule(-1)).pack(side="left", padx=(10, 0))
        _btn(bar, "下移", lambda: self._move_status_rule(1)).pack(side="left", padx=(4, 0))
        order_tip = ttk.Label(bar, text="ⓘ 匹配顺序", style="Dim.TLabel", cursor="question_arrow")
        order_tip.pack(side="right")
        theme.add_tooltip(order_tip, "从上到下匹配，命中第一条即停；\n最后一条是兜底，总会命中")

        cols = ("active", "enabled", "name", "status", "hold", "summary")
        self.status_tree = ttk.Treeview(self.status_rules_frame, columns=cols, show="headings", height=4, selectmode="browse")
        for col, text, w in (
            ("active", "当前", theme.px(38)),
            ("enabled", "启用", theme.px(42)),
            ("name", "规则名", theme.px(130)),
            ("status", "目标状态", theme.px(110)),
            ("hold", "保持", theme.px(55)),
            ("summary", "触发条件", theme.px(300)),
        ):
            self.status_tree.heading(col, text=text)
            self.status_tree.column(col, width=w, anchor="w")
        self.status_tree.pack(fill="x")
        self.status_tree.tag_configure("active_rule", background="#25384d")
        self.status_tree.tag_configure("dim", foreground=FG_DIM)
        self.status_tree.bind("<<TreeviewSelect>>", self._on_select_status_rule)

        self.status_form_holder = ttk.Frame(self.status_rules_frame)
        self.status_form_holder.pack(fill="both", expand=True, pady=(6, 0))

        self._reload_status_tree()
        if self.status_tree.get_children():
            self.status_tree.selection_set(self.status_tree.get_children()[0])

    def _status_tree_values(self, rule, active_id):
        is_active = rule.get("id") == active_id
        is_fb = bool(rule.get("is_fallback"))
        conds = rule.get("conditions") or []
        if is_fb:
            cond_summary = "无条件（最后兜底）"
        else:
            r_rules = self.config.rules
            cond_summary = " 且 ".join(summarize_condition(c, r_rules) for c in conds) or "（无条件 · 建议添加）"
        name = rule.get("name", "") + (" [兜底]" if is_fb else "")
        return (
            "▶" if is_active else "",
            "✓" if rule.get("enabled", True) else "×",
            short_text(name, 14),
            STATUS_SHORT_LABELS.get(rule.get("status", "join me"), rule.get("status", "")),
            "%ds" % int(rule.get("hold_seconds", 0)),
            short_text(cond_summary, 42),
        )

    def _reload_status_tree(self):
        rules = self._status_rules()
        active_id = self._last_active_rule_id or ""
        sel = self._selected_status_id
        self.status_tree.delete(*self.status_tree.get_children())
        for r in rules:
            tags = []
            if r.get("id") == active_id:
                tags.append("active_rule")
            elif not r.get("enabled", True):
                tags.append("dim")
            self.status_tree.insert("", "end", iid=r["id"], values=self._status_tree_values(r, active_id), tags=tags)
        if sel and sel in self.status_tree.get_children():
            self.status_tree.selection_set(sel)
        elif self.status_tree.get_children():
            self.status_tree.selection_set(self.status_tree.get_children()[0])

    def _on_select_status_rule(self, _=None):
        self.flush_pending()
        sel = self.status_tree.selection()
        if not sel:
            return
        self._selected_status_id = sel[0]
        rule = next((r for r in self._status_rules() if r["id"] == self._selected_status_id), None)
        if rule:
            self._build_status_form(rule)

    def _add_status_rule(self):
        rules = self._status_rules()
        new_r = {
            "id": new_presence_rule_id("srule"),
            "name": "新状态规则",
            "enabled": True,
            "conditions": [{"type": "players_count", "operator": ">=", "value": 2}],
            "status": "ask me",
            "status_text": "",
            "overlay_text": "新状态",
            "hold_seconds": 0,
            "is_fallback": False,
        }
        # 插入在兜底规则之前
        rules.insert(max(0, len(rules) - 1), new_r)
        self._save_status_rules(rules, select_id=new_r["id"])

    def _copy_status_rule(self):
        rules = self._status_rules()
        cur = next((r for r in rules if r["id"] == self._selected_status_id), None)
        if not cur or cur.get("is_fallback"):
            return
        dup = copy.deepcopy(cur)
        dup["id"] = new_presence_rule_id("srule")
        dup["name"] = cur.get("name", "") + " 副本"
        idx = rules.index(cur)
        rules.insert(idx + 1, dup)
        self._save_status_rules(rules, select_id=dup["id"])

    def _del_status_rule(self):
        rules = self._status_rules()
        cur = next((r for r in rules if r["id"] == self._selected_status_id), None)
        if not cur or cur.get("is_fallback"):
            return
        rules = [r for r in rules if r["id"] != cur["id"]]
        self._selected_status_id = None
        self._save_status_rules(rules)

    def _move_status_rule(self, delta):
        rules = self._status_rules()
        cur = next((r for r in rules if r["id"] == self._selected_status_id), None)
        if not cur or cur.get("is_fallback"):
            return
        i = rules.index(cur)
        j = i + delta
        # 不允许移动到兜底规则之后
        if 0 <= j < len(rules) - 1:
            rules[i], rules[j] = rules[j], rules[i]
            self._save_status_rules(rules, select_id=cur["id"])

    def _build_status_form(self, rule):
        for w in self.status_form_holder.winfo_children():
            w.destroy()
        form = ttk.Frame(self.status_form_holder)
        form.pack(fill="both", expand=True)
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        rid = rule["id"]
        is_fb = bool(rule.get("is_fallback"))
        self._status_form_rule_id = rid

        # Row 0: 名称 / 目标状态 / 保持时间 / 启用
        ttk.Label(form, text="规则名称").grid(row=0, column=0, sticky="e", padx=(0, 6), pady=3)
        name_var = tk.StringVar(value=rule.get("name", ""))
        ttk.Entry(form, textvariable=name_var, width=16).grid(row=0, column=1, sticky="we", pady=3)

        ttk.Label(form, text="目标状态").grid(row=0, column=2, sticky="e", padx=(10, 6), pady=3)
        st_box = ttk.Frame(form)
        st_box.grid(row=0, column=3, sticky="we", pady=3)
        status_var = tk.StringVar(value=STATUS_LABELS.get(rule.get("status", "join me"), STATUS_LABELS["join me"]))
        ttk.Combobox(st_box, textvariable=status_var, values=STATUS_DISPLAY_LIST,
                     width=18, state="readonly").pack(side="left")

        ttk.Label(st_box, text="保持(秒)").pack(side="left", padx=(10, 4))
        hold_var = tk.StringVar(value=str(rule.get("hold_seconds", 0)))
        ttk.Entry(st_box, textvariable=hold_var, width=6).pack(side="left")

        en_var = tk.BooleanVar(value=bool(rule.get("enabled", True)))
        en_chk = ttk.Checkbutton(st_box, text="启用", variable=en_var,
                                 state="disabled" if is_fb else "normal",
                                 command=lambda: flush_now())
        en_chk.pack(side="left", padx=(10, 0))

        # Row 1: VRChat 状态文字 (32字上限提示) & 悬浮窗文字
        ttk.Label(form, text="VRChat状态文字").grid(row=1, column=0, sticky="e", padx=(0, 6), pady=3)
        st_text_box = ttk.Frame(form)
        st_text_box.grid(row=1, column=1, sticky="we", pady=3)
        st_text_var = tk.StringVar(value=rule.get("status_text", ""))
        ttk.Entry(st_text_box, textvariable=st_text_var, width=18).pack(side="left", fill="x", expand=True)
        len_lbl = ttk.Label(st_text_box, text="%d/32" % len(st_text_var.get()), style="Dim.TLabel")
        len_lbl.pack(side="left", padx=(4, 0))

        ttk.Label(form, text="悬浮窗文字").grid(row=1, column=2, sticky="e", padx=(10, 6), pady=3)
        ov_text_var = tk.StringVar(value=rule.get("overlay_text", ""))
        ttk.Entry(form, textvariable=ov_text_var, width=22).grid(row=1, column=3, sticky="we", pady=3)

        # Row 2: 占位符提示
        ttk.Label(
            form,
            text="占位符：{idle_min} 未开口分钟  {players} 房间人数  {friends} 好友数  {rule} 规则名  {radar_matches} 雷达命中",
            style="Dim.TLabel",
        ).grid(row=2, column=1, columnspan=3, sticky="w", pady=(0, 4))

        cond_editor = None
        if is_fb:
            ttk.Label(
                form,
                text="兜底规则无触发条件，当上方所有启用的状态规则都未命中时自动生效。",
                style="Dim.TLabel",
            ).grid(row=3, column=1, columnspan=3, sticky="w", pady=12)
            self._status_cond_editor = None
        else:
            cond_editor = ConditionListEditor(
                form, self.config, matcher=self.matcher, get_api=self.get_api,
                on_change=lambda immediate=False: flush_now() if immediate else queue(),
            )
            cond_editor.grid(row=3, column=0, columnspan=4, sticky="nsew", pady=(2, 0))
            cond_editor.set_conditions(rule.get("conditions") or [])
            form.rowconfigure(3, weight=1)
            self._status_cond_editor = cond_editor
            rule_eval = self.engine.get_state().get("rule_eval") or {}
            if rid in rule_eval:
                cond_editor.update_live_eval(rule_eval[rid].get("conds"))

        def writeback():
            rules = self._status_rules()
            cur = next((r for r in rules if r["id"] == rid), None)
            if cur is None:
                return
            nm = name_var.get().strip()
            if nm:
                cur["name"] = nm
            if not is_fb:
                cur["enabled"] = bool(en_var.get())
            cur["status"] = STATUS_FROM_DISPLAY.get(status_var.get(), "join me")
            try:
                cur["hold_seconds"] = max(0, int(hold_var.get().strip() or 0))
            except ValueError:
                pass
            cur["status_text"] = st_text_var.get()
            cur["overlay_text"] = ov_text_var.get()
            if cond_editor is not None:
                cur["conditions"] = cond_editor.get_conditions()
            self.config.set(normalize_status_rules(rules), "presence", "status_rules", defer=True)
            if self.status_tree.exists(rid):
                tags = ("active_rule",) if rid == self._last_active_rule_id else (() if cur.get("enabled", True) else ("dim",))
                self.status_tree.item(rid, values=self._status_tree_values(cur, self._last_active_rule_id), tags=tags)
            self.engine.reload_settings()

        def update_len(*_):
            txt = st_text_var.get()
            len_lbl.config(text="%d/32" % len(txt), foreground=WARN if len(txt) > 32 else FG_DIM)

        def queue(*_):
            update_len()
            self._queue_wb("status:" + rid, writeback)

        def flush_now(*_):
            update_len()
            self._queue_wb("status:" + rid, writeback)
            self.flush_pending()

        name_var.trace_add("write", queue)
        status_var.trace_add("write", flush_now)
        hold_var.trace_add("write", queue)
        st_text_var.trace_add("write", queue)
        ov_text_var.trace_add("write", queue)
        update_len()

    # ---- 切换记录子页 ----

    def _build_history_tab(self):
        bar = ttk.Frame(self.history_frame)
        bar.pack(fill="x", pady=(0, 5))
        _btn(bar, "清空记录", self._clear_history).pack(side="left")
        self.history_count_lbl = ttk.Label(bar, text="最近最多保留 50 条", style="Dim.TLabel")
        self.history_count_lbl.pack(side="right")

        cols = ("time", "rule", "change", "reason")
        self.history_tree = ttk.Treeview(self.history_frame, columns=cols, show="headings", selectmode="none")
        for col, text, w in (
            ("time", "时间", theme.px(80)),
            ("rule", "规则", theme.px(130)),
            ("change", "状态变更", theme.px(260)),
            ("reason", "原因", theme.px(240)),
        ):
            self.history_tree.heading(col, text=text)
            self.history_tree.column(col, width=w, anchor="w")
        scroll = ttk.Scrollbar(self.history_frame, orient="vertical", command=self.history_tree.yview)
        self.history_tree.configure(yscrollcommand=scroll.set)
        self.history_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    def _clear_history(self):
        self.engine.clear_history()
        self._refresh_history(force=True)

    def _refresh_history(self, force=False):
        hist = self.engine.get_history()
        head = (hist[0].get("time"), hist[0].get("reason")) if hist else None
        if not force and len(hist) == self._last_history_len and head == self._last_history_head:
            return
        self._last_history_len = len(hist)
        self._last_history_head = head

        self.history_count_lbl.config(text="共 %d 条（最多保留 50 条）" % len(hist))
        self.history_tree.delete(*self.history_tree.get_children())
        for item in hist:
            t_str = time.strftime("%H:%M:%S", time.localtime(item.get("time", time.time())))
            fs = item.get("from_status") or "-"
            ts = item.get("to_status") or "-"
            td = item.get("to_desc") or ""
            change = "%s → %s" % (fs, ts) + (("「%s」" % short_text(td, 16)) if td else "")
            self.history_tree.insert("", "end", values=(
                t_str,
                item.get("rule") or "-",
                change,
                item.get("reason") or "",
            ))

    # =====================================================================
    # 导入导出 / 刷新 / 同步
    # =====================================================================

    def _export_status_rules(self):
        self.flush_pending()
        path = filedialog.asksaveasfilename(
            parent=self, title="导出状态规则", defaultextension=".json",
            initialfile="status-rules-" + time.strftime("%Y%m%d") + ".json",
            filetypes=[("JSON 规则文件", "*.json"), ("所有文件", "*.*")],
        )
        if not path:
            return
        payload = status_rules_payload(self._status_rules())
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            self.sensor_strip.show_feedback("已导出 %d 条状态规则" % len(payload["status_rules"]), OK)
        except OSError as exc:
            self.sensor_strip.show_feedback("导出失败: %s" % exc, ERR)

    def _import_status_rules(self):
        self.flush_pending()
        path = filedialog.askopenfilename(
            parent=self, title="导入状态规则",
            filetypes=[("JSON 规则文件", "*.json"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            self.sensor_strip.show_feedback("导入失败: %s" % exc, ERR)
            return

        new_s, _new_r, skipped_invalid = load_presence_rules_payload(data)
        if not new_s:
            self.sensor_strip.show_feedback("文件中没有可导入的状态规则", WARN)
            return

        cur_s = self._status_rules()
        s_sigs = {status_rule_signature(r) for r in cur_s}
        s_ids = {r["id"] for r in cur_s}
        s_added, s_dup = 0, 0
        for r in new_s:
            if r.get("is_fallback"):
                continue
            sig = status_rule_signature(r)
            if sig in s_sigs:
                s_dup += 1
                continue
            if r["id"] in s_ids:
                r["id"] = new_presence_rule_id("srule")
            cur_s.insert(max(0, len(cur_s) - 1), r)
            s_sigs.add(sig)
            s_ids.add(r["id"])
            s_added += 1

        if s_added:
            self._save_status_rules(cur_s)
        self.sensor_strip.show_feedback(
            "导入状态规则 %d 条（跳过重复 %d 条，无效 %d 条）" % (s_added, s_dup, skipped_invalid),
            OK if s_added else WARN,
        )

    def refresh_radar_rules(self):
        if self._status_cond_editor is not None:
            self._status_cond_editor.refresh_radar_choices()

    def reload_from_config(self):
        """切换配置文件后彻底刷新状态规则列表与编辑表单。"""
        self._clear_pending_wb()
        self._selected_status_id = None

        self._loading_globals = True
        try:
            self.interval_var.set(str(self.config.get("presence", "min_switch_interval", default=60)))
        finally:
            self._loading_globals = False

        self._reload_status_tree()
        s_children = self.status_tree.get_children()
        if s_children:
            self.status_tree.selection_set(s_children[0])
            self._on_select_status_rule()
        else:
            self._status_cond_editor = None
            for w in self.status_form_holder.winfo_children():
                w.destroy()

        self.refresh_radar_rules()
        self.engine.reload_settings()
        self.refresh_live()

    def refresh_live(self):
        st = self.engine.get_state()

        # 同步外部修改过的自动切换开关（如演示脚本或悬浮窗菜单修改）
        self._loading_globals = True
        try:
            if bool(self.auto_switch_var.get()) != bool(st["auto_switch_enabled"]):
                self.auto_switch_var.set(bool(st["auto_switch_enabled"]))
        finally:
            self._loading_globals = False

        # 状态灯 + 目标状态 + 命中规则
        self._draw_dot(st["dot_color"])
        self.live_status_lbl.config(text=st["effective_status_label"] or "-")
        rule_bits = ["命中「%s」" % (st["active_rule_name"] or "-")]
        if st["hold_remaining"] > 0:
            rule_bits.append("保持剩余 %ds" % round(st["hold_remaining"]))
        if not st["auto_switch_enabled"]:
            rule_bits.append("自动切换未开启，仅预览")
        self.live_rule_lbl.config(text=" · ".join(rule_bits))

        # 暂停/恢复按钮：自动切换关闭时无意义，置灰
        paused = st["manual_override_paused"] or st["timed_pause_remaining"] > 0
        self.pause_btn.configure(
            text="恢复自动切换" if paused else "暂停 30 分钟",
            style="Accent.TButton" if paused else "Tool.TButton",
            state="normal" if (paused or st["auto_switch_enabled"]) else "disabled",
        )

        # 连接状态与告警
        self.sensor_strip.refresh(st, include_pause=True, include_cookie=True)

        # 刷新状态规则树中的「▶ 当前」标记
        active_id = st["active_rule_id"]
        if active_id != self._last_active_rule_id:
            self._last_active_rule_id = active_id
            for r in self._status_rules():
                rid = r["id"]
                if self.status_tree.exists(rid):
                    tags = ("active_rule",) if rid == active_id else (() if r.get("enabled", True) else ("dim",))
                    self.status_tree.item(rid, values=self._status_tree_values(r, active_id), tags=tags)

        # 原地更新条件行的绿 ✓ / 红 ✕ 实时值
        rule_eval = st.get("rule_eval") or {}
        if self._status_cond_editor is not None and self._status_form_rule_id in rule_eval:
            self._status_cond_editor.update_live_eval(rule_eval[self._status_form_rule_id].get("conds"))

        # 刷新切换记录
        self._refresh_history()


class ReminderTab(_EngineRuleTab):
    """「提醒」顶层选项卡：提醒总开关 + 传感器状态条 + 提醒规则列表与条件编辑器。"""

    def __init__(self, parent, config, engine, matcher=None, get_api=None):
        super().__init__(parent, config, engine, matcher=matcher, get_api=get_api)
        self._selected_reminder_id = None
        self._reminder_cond_editor = None
        self._reminder_form_rule_id = None

        self._build_header_panel()
        self._build_reminder_body()
        self._start_polling()

    # =====================================================================
    # 顶部控制栏与传感器指示
    # =====================================================================

    def _build_header_panel(self):
        box = ttk.Frame(self, padding=(4, 2, 4, 6))
        box.pack(fill="x")

        row0 = ttk.Frame(box)
        row0.pack(fill="x")
        self.reminder_var = tk.BooleanVar(value=self.engine.is_reminder_enabled())
        ttk.Checkbutton(
            row0, text="启用提醒", variable=self.reminder_var,
            command=self._on_reminder_toggle,
        ).pack(side="left")

        self.summary_lbl = ttk.Label(row0, text="", style="Dim.TLabel")
        self.summary_lbl.pack(side="left", padx=(12, 0))

        more_btn, self._more_menu = self._make_more_menu_btn(
            row0,
            tooltip="导入 / 导出提醒规则",
            items=[
                ("导出提醒规则…", self._export_reminder_rules),
                ("导入提醒规则…", self._import_reminder_rules),
            ],
        )
        more_btn.pack(side="right")

        # 提醒只依赖 VRChat / OSC / 说话检测，不展示无关的 Cookie 与状态切换暂停提示
        self.sensor_strip = SensorStatusStrip(box, keys=("vrc", "osc", "voice"))
        self.sensor_strip.pack(fill="x", pady=(6, 0))
        self.live_warn_lbl = self.sensor_strip.warn_lbl

        ttk.Separator(self).pack(fill="x", pady=(0, 6))

    def live_detail_text(self):
        return self.sensor_strip.detail_text

    def _on_reminder_toggle(self):
        if self._loading_globals:
            return
        self.config.set(bool(self.reminder_var.get()), "presence", "reminder_enabled")
        self.engine.reload_settings()
        self._update_summary()

    def _update_summary(self):
        rules = self._reminder_rules()
        enabled_cnt = sum(1 for r in rules if r.get("enabled", True))
        if not self.reminder_var.get():
            self.summary_lbl.config(text="提醒已关闭（共 %d 条规则）" % len(rules))
        else:
            self.summary_lbl.config(text="已启用 %d/%d 条规则 · 触发时悬浮窗底部高亮提示" % (enabled_cnt, len(rules)))

    # =====================================================================
    # 提醒规则列表与编辑表单
    # =====================================================================

    def _reminder_rules(self):
        return normalize_reminder_rules(self.config.get("presence", "reminder_rules", default=None))

    def _save_reminder_rules(self, rules, select_id=None):
        norm = normalize_reminder_rules(rules)
        self.config.set(norm, "presence", "reminder_rules")
        if getattr(self.engine, "_demo_reminder_rules", None) is not None:
            self.engine._demo_reminder_rules = None
        if select_id:
            self._selected_reminder_id = select_id
        self._reload_reminder_tree()
        self._update_summary()
        self.engine.reload_settings()

    def _build_reminder_body(self):
        body = ttk.Frame(self, padding=(4, 0, 4, 2))
        body.pack(fill="both", expand=True)

        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(0, 5))
        _btn(bar, "＋新增提醒规则", self._add_reminder_rule).pack(side="left")
        _btn(bar, "复制", self._copy_reminder_rule).pack(side="left", padx=(4, 0))
        _btn(bar, "删除", self._del_reminder_rule).pack(side="left", padx=(4, 0))
        _btn(bar, "上移", lambda: self._move_reminder_rule(-1)).pack(side="left", padx=(10, 0))
        _btn(bar, "下移", lambda: self._move_reminder_rule(1)).pack(side="left", padx=(4, 0))
        trig_tip = ttk.Label(bar, text="ⓘ 上升沿触发", style="Dim.TLabel", cursor="question_arrow")
        trig_tip.pack(side="right")
        theme.add_tooltip(trig_tip, "条件从「不满足」变为「满足」且已过冷却时间时触发一次，\n避免持续满足期间反复打扰")

        cols = ("enabled", "name", "cooldown", "sound", "summary")
        self.reminder_tree = ttk.Treeview(body, columns=cols, show="headings", height=5, selectmode="browse")
        for col, text, w in (
            ("enabled", "启用", theme.px(42)),
            ("name", "规则名", theme.px(140)),
            ("cooldown", "冷却", theme.px(65)),
            ("sound", "提示音", theme.px(55)),
            ("summary", "触发条件", theme.px(360)),
        ):
            self.reminder_tree.heading(col, text=text)
            self.reminder_tree.column(col, width=w, anchor="w")
        self.reminder_tree.pack(fill="x")
        self.reminder_tree.tag_configure("dim", foreground=FG_DIM)
        self.reminder_tree.bind("<<TreeviewSelect>>", self._on_select_reminder_rule)

        self.reminder_form_holder = ttk.Frame(body)
        self.reminder_form_holder.pack(fill="both", expand=True, pady=(6, 0))

        self._reload_reminder_tree()
        self._update_summary()
        if self.reminder_tree.get_children():
            self.reminder_tree.selection_set(self.reminder_tree.get_children()[0])

    def _reminder_tree_values(self, rule):
        r_rules = self.config.rules
        cond_summary = " 且 ".join(summarize_condition(c, r_rules) for c in (rule.get("conditions") or [])) or "（无条件）"
        return (
            "✓" if rule.get("enabled", True) else "×",
            short_text(rule.get("name", ""), 14),
            "%g 分钟" % float(rule.get("cooldown_minutes", 10)),
            "开" if rule.get("play_sound", False) else "关",
            short_text(cond_summary, 46),
        )

    def _reload_reminder_tree(self):
        rules = self._reminder_rules()
        sel = self._selected_reminder_id
        self.reminder_tree.delete(*self.reminder_tree.get_children())
        for r in rules:
            tags = () if r.get("enabled", True) else ("dim",)
            self.reminder_tree.insert("", "end", iid=r["id"], values=self._reminder_tree_values(r), tags=tags)
        if sel and sel in self.reminder_tree.get_children():
            self.reminder_tree.selection_set(sel)
        elif self.reminder_tree.get_children():
            self.reminder_tree.selection_set(self.reminder_tree.get_children()[0])

    def _on_select_reminder_rule(self, _=None):
        self.flush_pending()
        sel = self.reminder_tree.selection()
        if not sel:
            return
        self._selected_reminder_id = sel[0]
        rule = next((r for r in self._reminder_rules() if r["id"] == self._selected_reminder_id), None)
        if rule:
            self._build_reminder_form(rule)

    def _add_reminder_rule(self):
        rules = self._reminder_rules()
        new_r = {
            "id": new_presence_rule_id("rrule"),
            "name": "新提醒规则",
            "enabled": True,
            "conditions": [{"type": "speech_idle", "operator": ">=", "minutes": 10}],
            "text": "{idle_min} 分钟没开口了",
            "append_radar_matches": False,
            "play_sound": False,
            "cooldown_minutes": 10,
        }
        rules.append(new_r)
        self._save_reminder_rules(rules, select_id=new_r["id"])

    def _copy_reminder_rule(self):
        rules = self._reminder_rules()
        cur = next((r for r in rules if r["id"] == self._selected_reminder_id), None)
        if not cur:
            return
        dup = copy.deepcopy(cur)
        dup["id"] = new_presence_rule_id("rrule")
        dup["name"] = cur.get("name", "") + " 副本"
        rules.insert(rules.index(cur) + 1, dup)
        self._save_reminder_rules(rules, select_id=dup["id"])

    def _del_reminder_rule(self):
        rules = self._reminder_rules()
        cur = next((r for r in rules if r["id"] == self._selected_reminder_id), None)
        if not cur:
            return
        rules = [r for r in rules if r["id"] != cur["id"]]
        self._selected_reminder_id = None
        self._save_reminder_rules(rules)

    def _move_reminder_rule(self, delta):
        rules = self._reminder_rules()
        cur = next((r for r in rules if r["id"] == self._selected_reminder_id), None)
        if not cur:
            return
        i = rules.index(cur)
        j = i + delta
        if 0 <= j < len(rules):
            rules[i], rules[j] = rules[j], rules[i]
            self._save_reminder_rules(rules, select_id=cur["id"])

    def _build_reminder_form(self, rule):
        for w in self.reminder_form_holder.winfo_children():
            w.destroy()
        form = ttk.Frame(self.reminder_form_holder)
        form.pack(fill="both", expand=True)
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        rid = rule["id"]
        self._reminder_form_rule_id = rid

        ttk.Label(form, text="规则名称").grid(row=0, column=0, sticky="e", padx=(0, 6), pady=3)
        name_var = tk.StringVar(value=rule.get("name", ""))
        ttk.Entry(form, textvariable=name_var, width=18).grid(row=0, column=1, sticky="we", pady=3)

        ttk.Label(form, text="冷却(分钟)").grid(row=0, column=2, sticky="e", padx=(10, 6), pady=3)
        opt_box = ttk.Frame(form)
        opt_box.grid(row=0, column=3, sticky="we", pady=3)
        cool_var = tk.StringVar(value=str(rule.get("cooldown_minutes", 10)))
        ttk.Entry(opt_box, textvariable=cool_var, width=6).pack(side="left")

        sound_var = tk.BooleanVar(value=bool(rule.get("play_sound", False)))
        ttk.Checkbutton(opt_box, text="播放提示音", variable=sound_var, command=lambda: flush_now()).pack(side="left", padx=(10, 0))

        en_var = tk.BooleanVar(value=bool(rule.get("enabled", True)))
        ttk.Checkbutton(opt_box, text="启用", variable=en_var, command=lambda: flush_now()).pack(side="left", padx=(10, 0))

        ttk.Label(form, text="提醒文字").grid(row=1, column=0, sticky="e", padx=(0, 6), pady=3)
        text_var = tk.StringVar(value=rule.get("text", ""))
        ttk.Entry(form, textvariable=text_var, width=32).grid(row=1, column=1, columnspan=2, sticky="we", pady=3)

        append_var = tk.BooleanVar(value=bool(rule.get("append_radar_matches", False)))
        ttk.Checkbutton(
            form, text="有雷达命中时附带提示", variable=append_var, command=lambda: flush_now(),
        ).grid(row=1, column=3, sticky="w", padx=(10, 0), pady=3)

        ttk.Label(
            form,
            text="占位符：{idle_min} 未开口分钟  {players} 房间人数  {friends} 好友数  {rule} 规则名  {radar_matches} 雷达命中",
            style="Dim.TLabel",
        ).grid(row=2, column=1, columnspan=3, sticky="w", pady=(0, 4))

        cond_editor = ConditionListEditor(
            form, self.config, matcher=self.matcher, get_api=self.get_api,
            on_change=lambda immediate=False: flush_now() if immediate else queue(),
        )
        cond_editor.grid(row=3, column=0, columnspan=4, sticky="nsew", pady=(2, 0))
        cond_editor.set_conditions(rule.get("conditions") or [])
        form.rowconfigure(3, weight=1)
        self._reminder_cond_editor = cond_editor
        rule_eval = self.engine.get_state().get("rule_eval") or {}
        if rid in rule_eval:
            cond_editor.update_live_eval(rule_eval[rid].get("conds"))

        def writeback():
            rules = self._reminder_rules()
            cur = next((r for r in rules if r["id"] == rid), None)
            if cur is None:
                return
            nm = name_var.get().strip()
            if nm:
                cur["name"] = nm
            cur["enabled"] = bool(en_var.get())
            try:
                cur["cooldown_minutes"] = max(0.0, float(cool_var.get().strip() or 10))
            except ValueError:
                pass
            cur["play_sound"] = bool(sound_var.get())
            cur["text"] = text_var.get()
            cur["append_radar_matches"] = bool(append_var.get())
            cur["conditions"] = cond_editor.get_conditions()
            self.config.set(normalize_reminder_rules(rules), "presence", "reminder_rules", defer=True)
            if getattr(self.engine, "_demo_reminder_rules", None) is not None:
                self.engine._demo_reminder_rules = None
            if self.reminder_tree.exists(rid):
                tags = () if cur.get("enabled", True) else ("dim",)
                self.reminder_tree.item(rid, values=self._reminder_tree_values(cur), tags=tags)
            self._update_summary()
            self.engine.reload_settings()

        def queue(*_):
            self._queue_wb("rem:" + rid, writeback)

        def flush_now(*_):
            self._queue_wb("rem:" + rid, writeback)
            self.flush_pending()

        name_var.trace_add("write", queue)
        cool_var.trace_add("write", queue)
        text_var.trace_add("write", queue)

    # =====================================================================
    # 导入导出 / 刷新 / 同步
    # =====================================================================

    def _export_reminder_rules(self):
        self.flush_pending()
        path = filedialog.asksaveasfilename(
            parent=self, title="导出提醒规则", defaultextension=".json",
            initialfile="reminder-rules-" + time.strftime("%Y%m%d") + ".json",
            filetypes=[("JSON 规则文件", "*.json"), ("所有文件", "*.*")],
        )
        if not path:
            return
        payload = reminder_rules_payload(self._reminder_rules())
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            self.sensor_strip.show_feedback("已导出 %d 条提醒规则" % len(payload["reminder_rules"]), OK)
        except OSError as exc:
            self.sensor_strip.show_feedback("导出失败: %s" % exc, ERR)

    def _import_reminder_rules(self):
        self.flush_pending()
        path = filedialog.askopenfilename(
            parent=self, title="导入提醒规则",
            filetypes=[("JSON 规则文件", "*.json"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            self.sensor_strip.show_feedback("导入失败: %s" % exc, ERR)
            return

        _new_s, new_r, skipped_invalid = load_presence_rules_payload(data)
        if not new_r:
            self.sensor_strip.show_feedback("文件中没有可导入的提醒规则", WARN)
            return

        cur_r = self._reminder_rules()
        r_sigs = {reminder_rule_signature(r) for r in cur_r}
        r_ids = {r["id"] for r in cur_r}
        r_added, r_dup = 0, 0
        for r in new_r:
            sig = reminder_rule_signature(r)
            if sig in r_sigs:
                r_dup += 1
                continue
            if r["id"] in r_ids:
                r["id"] = new_presence_rule_id("rrule")
            cur_r.append(r)
            r_sigs.add(sig)
            r_ids.add(r["id"])
            r_added += 1

        if r_added:
            self._save_reminder_rules(cur_r)
        self.sensor_strip.show_feedback(
            "导入提醒规则 %d 条（跳过重复 %d 条，无效 %d 条）" % (r_added, r_dup, skipped_invalid),
            OK if r_added else WARN,
        )

    def refresh_radar_rules(self):
        if self._reminder_cond_editor is not None:
            self._reminder_cond_editor.refresh_radar_choices()

    def reload_from_config(self):
        """切换配置文件后彻底刷新提醒规则列表与编辑表单。"""
        self._clear_pending_wb()
        if getattr(self.engine, "_demo_reminder_rules", None) is not None:
            self.engine._demo_reminder_rules = None
        self._selected_reminder_id = None

        self._reload_reminder_tree()
        r_children = self.reminder_tree.get_children()
        if r_children:
            self.reminder_tree.selection_set(r_children[0])
            self._on_select_reminder_rule()
        else:
            self._reminder_cond_editor = None
            for w in self.reminder_form_holder.winfo_children():
                w.destroy()

        self.refresh_radar_rules()
        self._update_summary()
        self.engine.reload_settings()
        self.refresh_live()

    def refresh_live(self):
        st = self.engine.get_state()

        self._loading_globals = True
        try:
            if bool(self.reminder_var.get()) != bool(st["reminder_enabled"]):
                self.reminder_var.set(bool(st["reminder_enabled"]))
        finally:
            self._loading_globals = False

        self._update_summary()
        self.sensor_strip.refresh(st, include_pause=False, include_cookie=False)

        rule_eval = st.get("rule_eval") or {}
        if self._reminder_cond_editor is not None and self._reminder_form_rule_id in rule_eval:
            self._reminder_cond_editor.update_live_eval(rule_eval[self._reminder_form_rule_id].get("conds"))
