"""悬浮窗 HUD：无边框深色小窗，自动随内容缩放，显示匹配到的玩家。

- 标题栏可拖动、可折叠；右键菜单：主面板 / 折叠 / 置顶 / 透明度 / 退出
- 条目：小头像 + 昵称 + 命中规则彩色标签；悬停看理由，单击看详情
- 窗口大小随匹配人数自动收缩/展开，不占地方
"""
import ctypes
import hashlib
import io
import os
import queue
import threading
import time
import tkinter as tk
import webbrowser

import i18n
import theme
from i18n import t
from languages import extract_profile_languages, language_display_name
from rules import LABEL_MAX_CHARS
from theme import BG, BG_CARD, BG_HOVER, BORDER, FG, FG_DIM, OK, WARN, ERR

try:
    from PIL import Image, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

AVATAR_BASE = 22     # 96DPI 基准像素，实际用 theme.px() 缩放
MIN_WIDTH_BASE = 200
MAX_WIDTH_FACTOR = 0.95   # 悬浮窗最大宽度占屏幕比例（支持多列）
NAME_FONT = (theme.FONT, 10)
SMALL_FONT = (theme.FONT, 9)
TINY_FONT = (theme.FONT, 8)
STATUS_COLOR = {"info": OK, "warn": WARN, "error": ERR}


def short_text(text, limit):
    return text if len(text) <= limit else text[:limit] + "…"


def short_text_width(text, max_units):
    """按显示宽度截断（ASCII 算 1，宽字符算 2），避免英文短语被窄字数上限腰斩。"""
    text = str(text or "")
    units = 0
    out = []
    for ch in text:
        w = 2 if ord(ch) > 127 else 1
        if units + w > max_units:
            return "".join(out) + "…"
        units += w
        out.append(ch)
    return text


def _resolve_rule_reason(rule):
    """按当前界面语言解析命中条目的理由文案（优先动态渲染 reason_spec / reason_i18n）。"""
    if not isinstance(rule, dict):
        return ""
    if i18n.is_spec(rule.get("reason_spec")):
        return i18n.render_spec(rule["reason_spec"])
    if isinstance(rule.get("reason_i18n"), dict):
        return i18n.resolve_i18n_map(rule["reason_i18n"], fallback=rule.get("reason") or "")
    return rule.get("reason") or ""


CHIP_NAME_LIMIT = 10    # 标签显示规则名称时的最大字数
CHIP_LABEL_LIMIT = LABEL_MAX_CHARS   # 标签显示命中词等自定义内容时的最大字数


CHIPS_PER_LINE = 3      # 每行最多几个标签
MAX_CHIP_LINES = 3      # 每人标签最多可设几行


def chip_lines_setting(config):
    """通用设置里的「每人最多显示几行标签」，限制在 1~MAX_CHIP_LINES。"""
    try:
        n = int(config.get("ui", "overlay_chip_lines", default=1) or 1)
    except (TypeError, ValueError):
        n = 1
    return max(1, min(MAX_CHIP_LINES, n))


def chip_layout(n_chips, max_lines, per_line=CHIPS_PER_LINE):
    """标签分行：返回 (每行标签数列表, 折叠为 +N 的数量)。没有标签时仍占 1 行（只有昵称）。"""
    shown = min(n_chips, per_line * max_lines)
    lines = [min(per_line, shown - i) for i in range(0, shown, per_line)] or [0]
    return lines, n_chips - shown


def split_columns(line_counts, max_rows):
    """按实际占用行数把玩家分列：每列累计行数不超过 max_rows，一个玩家的多行不拆到两列。

    line_counts：每个玩家占几行；返回每列包含的玩家下标列表。
    """
    columns, cur, used = [], [], 0
    for i, n in enumerate(line_counts):
        if cur and used + n > max_rows:
            columns.append(cur)
            cur, used = [], 0
        cur.append(i)
        used += n
    if cur:
        columns.append(cur)
    return columns


def chip_text(rule):
    """悬浮窗标签文字：有自定义 label（命中词 / AI 理由）用 label，否则用规则名称。"""
    name = rule.get("name", "") or ""
    label = rule.get("label") or ""
    if label and label != name:
        return short_text(label, CHIP_LABEL_LIMIT)
    return short_text(name, CHIP_NAME_LIMIT)


class Overlay:
    def __init__(self, root, config, matcher, open_main, on_quit, presence_engine=None):
        self.root = root
        self.config = config
        self.matcher = matcher
        self.open_main = open_main
        self.on_quit = on_quit
        self.presence_engine = presence_engine

        self.events = queue.Queue()
        matcher.sinks.append(self.events.put)
        if presence_engine is not None and hasattr(presence_engine, "sinks"):
            presence_engine.sinks.append(self.events.put)
        self.ui_queue = queue.Queue()

        self.matches = []
        self.photos = {}          # uid -> PhotoImage
        self.row_avatar_labels = {}
        self.status_spec = getattr(matcher, "_last_status_spec", None)
        self.status_text = (
            i18n.render_spec(self.status_spec)
            if self.status_spec is not None
            else (getattr(matcher, "_last_status_text", "") or "")
        )
        self.status_level = getattr(matcher, "_last_status_level", "info") or "info"
        self.collapsed = False
        self._drag = None
        self.avatar_px = theme.px(AVATAR_BASE)

        # 状态切换底部栏运行态
        self._presence_state = presence_engine.get_state() if presence_engine is not None else None
        self._presence_dot_color = (self._presence_state or {}).get("dot_color", "#888888")
        self._showing_presence = None
        self._showing_radar_body = None
        self._reminder_until = 0.0
        self._reminder_text = ""
        self._reminder_flash_phase = 0
        self._reminder_after_id = None
        self._reminder_flash_id = None
        self._poll_after_id = None
        self._appwindow_after_id = None
        self._header_refresh_after_id = None
        self._full_refresh_after_id = None
        self._drain_idle_id = None
        self._destroyed = False

        self.top = tk.Toplevel(root)
        self._update_window_title()
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", bool(config.get("ui", "always_on_top", default=True)))
        self._alpha = float(config.get("ui", "alpha", default=0.9) or 0.9)
        self.top.configure(bg=BG, highlightthickness=1,
                           highlightbackground=BORDER, highlightcolor=BORDER)
        self.top.bind("<Destroy>", self._on_top_destroy, add="+")

        self._build_header()
        self.body = tk.Frame(self.top, bg=BG)
        self.content_frame = None
        self._rendered_matches_sig = None
        self._header_refresh_pending = False
        self._full_refresh_pending = False

        self._build_presence_bar()
        self.collapsed_line = tk.Frame(
            self.top, bg=self._presence_dot_color, height=max(6, theme.px(6)), cursor="hand2"
        )
        self.collapsed_line.pack_propagate(False)
        self.collapsed_line.bind("<Button-3>", self._popup_menu)
        self.collapsed_line.bind("<Double-Button-1>", lambda e: self.toggle_collapse())

        self._rebuild_rows()
        self._refresh_presence_bar(refit=False)
        self._update_layout_visibility(refit=True)

        self.set_alpha(self._alpha)
        self._bind_drag()
        self._restore_position()
        self._win32_set_appwindow()
        self._appwindow_after_id = self.top.after(10, self._win32_set_appwindow)
        self._poll_after_id = self.top.after(150, self._poll)

    def _update_window_title(self):
        title = t("app.overlay_title")
        if getattr(self.root, "_demo", False):
            title += t("app.demo_suffix")
        self.top.title(title)

    def _open_main_tab(self, tab=None):
        if not self.open_main:
            return
        if tab:
            try:
                self.open_main(tab)
                return
            except TypeError:
                pass
        self.open_main()

    # ---------- 透明度与任务栏窗口 ----------

    def set_alpha(self, value):
        """统一入口：Tk 属性 + Win32 兜底，保证透明度一定生效。"""
        value = min(1.0, max(0.05, float(value)))
        self._alpha = value
        try:
            self.top.attributes("-alpha", value)
        except tk.TclError:
            pass
        self._win32_apply_alpha(value)

    def _win32_apply_alpha(self, value):
        """兜底：部分 Tk 构建对 overrideredirect 窗口可能不真正应用 -alpha，
        直接补上 WS_EX_LAYERED 并写入不透明度。"""
        if not hasattr(ctypes, "windll"):
            return
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.top.winfo_id()) or self.top.winfo_id()
            if not hwnd:
                return
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            LWA_ALPHA = 2
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if not style & WS_EX_LAYERED:
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED)
            user32.SetLayeredWindowAttributes(hwnd, 0, int(value * 255), LWA_ALPHA)
        except Exception:
            pass

    def _win32_set_appwindow(self):
        """让无边框悬浮窗在 Windows 任务栏中作为一个独立应用窗口可见，支持任务栏点击最小化与恢复。"""
        self._appwindow_after_id = None
        if self._destroyed or not hasattr(ctypes, "windll"):
            return
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.top.winfo_id()) or self.top.winfo_id()
            if not hwnd:
                return
            GWL_STYLE = -16
            GWL_EXSTYLE = -20
            WS_EX_APPWINDOW = 0x00040000
            WS_EX_TOOLWINDOW = 0x00000080
            WS_MINIMIZEBOX = 0x00020000
            WS_SYSMENU = 0x00080000

            # 启用最小化能力与系统菜单（允许任务栏点击最小化/还原）
            style = user32.GetWindowLongW(hwnd, GWL_STYLE)
            user32.SetWindowLongW(hwnd, GWL_STYLE, style | WS_MINIMIZEBOX | WS_SYSMENU)

            # 移除 WS_EX_TOOLWINDOW，加入 WS_EX_APPWINDOW
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, (ex_style & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW)

            self.top.withdraw()
            self.top.deiconify()
        except Exception:
            pass

    # ---------- 布局 ----------

    def _build_header(self):
        self.header = tk.Frame(self.top, bg=BG_CARD)
        self.header.pack(fill="x", padx=1, pady=(1, 0))

        # 右侧小按钮先 pack，避免长副标题把它们挤出窗口
        collapse = tk.Label(self.header, text="–", bg=BG_CARD, fg=FG_DIM, font=(theme.FONT, 10, "bold"),
                            cursor="hand2", width=2)
        collapse.pack(side="right", padx=(0, 4))
        collapse.bind("<Button-1>", lambda e: self.toggle_collapse())
        gear = tk.Label(self.header, text="⚙", bg=BG_CARD, fg=FG_DIM, font=("Segoe UI Symbol", 10),
                        cursor="hand2", width=2)
        gear.pack(side="right")
        gear.bind("<Button-1>", lambda e: self._open_main_tab())

        self._dot_size = theme.px(8)
        self.dot = tk.Canvas(self.header, width=self._dot_size, height=self._dot_size,
                             bg=BG_CARD, highlightthickness=0)
        self.dot.pack(side="left", padx=(8, 5))
        self._draw_dot("#888888")

        self.title_label = tk.Label(self.header, text=t("overlay.matches_count", count=0), bg=BG_CARD, fg=FG,
                                    font=(theme.FONT, 10, "bold"))
        self.title_label.pack(side="left")

        self.sub_label = tk.Label(self.header, text="", bg=BG_CARD, fg=FG_DIM, font=TINY_FONT)
        self.sub_label.pack(side="left", padx=(6, 0))

        for w in (self.header, self.dot, self.title_label, self.sub_label):
            w.bind("<Button-3>", self._popup_menu)

    def _build_presence_bar(self):
        self.presence_bar = tk.Frame(self.top, bg=BG_CARD, cursor="hand2")
        self._presence_sep = tk.Frame(self.presence_bar, bg=BORDER, height=1)
        self._presence_sep.pack(fill="x")

        self._presence_row = tk.Frame(self.presence_bar, bg=BG_CARD, padx=8, pady=4)
        self._presence_row.pack(fill="x")

        self._p_dot_size = theme.px(8)
        self.presence_dot = tk.Canvas(
            self._presence_row, width=self._p_dot_size, height=self._p_dot_size,
            bg=BG_CARD, highlightthickness=0,
        )
        self.presence_dot.pack(side="left", padx=(0, 6))
        self._draw_presence_dot("#888888")

        self.presence_label = tk.Label(
            self._presence_row, text=t("overlay.presence_init"), bg=BG_CARD, fg=FG_DIM,
            font=SMALL_FONT, anchor="w",
        )
        self.presence_label.pack(side="left", fill="x", expand=True)

        def on_bar_click(_e):
            is_alert = bool(self._reminder_text and time.monotonic() < self._reminder_until)
            self._open_main_tab("reminder" if is_alert else "presence")

        for w in (self.presence_bar, self._presence_row, self.presence_dot, self.presence_label):
            w.bind("<Button-1>", on_bar_click)
            w.bind("<Button-3>", self._popup_menu)

    def _matches_signature(self, matches):
        sig = []
        for m in (matches or []):
            uid = m.get("user_id") or ""
            name = m.get("name") or ""
            rules = tuple(
                (r.get("id"), r.get("name"), r.get("label"), r.get("color"), r.get("reason"))
                for r in m.get("rules", [])
            )
            sig.append((uid, name, rules))
        return tuple(sig)

    def _matches_changed(self, new_matches):
        return self._matches_signature(self.matches) != self._matches_signature(new_matches)

    def _rebuild_rows(self, force=False):
        show_avatars = bool(self.config.get("ui", "show_avatars", default=True))
        try:
            max_rows = int(self.config.get("ui", "overlay_max_rows", default=20) or 20)
        except (ValueError, TypeError):
            max_rows = 20
        if max_rows < 1:
            max_rows = 20

        chip_lines = chip_lines_setting(self.config)
        sig = (self._matches_signature(self.matches), show_avatars, max_rows, chip_lines)
        if not force and sig == self._rendered_matches_sig:
            return
        self._rendered_matches_sig = sig

        new_frame = tk.Frame(self.body, bg=BG)
        new_avatar_labels = {}

        if not self.matches:
            hint = tk.Label(new_frame, text=t("overlay.empty_hint"), bg=BG, fg=FG_DIM, font=TINY_FONT,
                            anchor="w", padx=10, pady=4)
            hint.pack(fill="x")
        else:
            # 累计行数超过 max_rows 时切分成多列（一人多行标签时按实际行数计）
            line_counts = [len(chip_layout(len(m.get("rules", [])), chip_lines)[0])
                           for m in self.matches]
            columns = [[self.matches[i] for i in idxs]
                       for idxs in split_columns(line_counts, max_rows)]
            cols_container = tk.Frame(new_frame, bg=BG)
            cols_container.pack(fill="both", expand=True)

            for col_idx, col_matches in enumerate(columns):
                if col_idx > 0:
                    sep = tk.Frame(cols_container, bg=BORDER, width=1)
                    sep.pack(side="left", fill="y", padx=3, pady=2)
                col_frame = tk.Frame(cols_container, bg=BG)
                col_frame.pack(side="left", fill="y", anchor="n")
                for match in col_matches:
                    self._build_row(col_frame, match, show_avatars, new_avatar_labels, chip_lines)

        new_frame.pack(fill="both", expand=True)
        old_frame = self.content_frame
        self.content_frame = new_frame
        self.row_avatar_labels = new_avatar_labels
        if old_frame is not None:
            old_frame.destroy()
        self._refit()

    def _build_row(self, parent, match, show_avatars, avatar_dict=None, chip_lines=1):
        row = tk.Frame(parent, bg=BG)
        # 允许多行标签时加大人与人之间的间距、收紧同一人的行距，避免续行看起来像下一个人
        row.pack(fill="x", padx=6, pady=theme.px(4) if chip_lines > 1 else 2)

        uid = match.get("user_id")
        avatar = None
        if show_avatars:
            avatar = tk.Label(row, bg=BG, fg=FG_DIM, font=(theme.FONT, 8))
            if uid and uid not in self.photos and HAS_PIL and hasattr(self.matcher, "avatar_dir"):
                disk_path = os.path.join(self.matcher.avatar_dir, hashlib.md5(uid.encode()).hexdigest() + ".png")
                if os.path.exists(disk_path):
                    try:
                        size = self.avatar_px
                        img = Image.open(disk_path).convert("RGBA").resize((size, size), Image.LANCZOS)
                        self.photos[uid] = ImageTk.PhotoImage(img, master=self.root)
                    except Exception:
                        pass

            if uid in self.photos:
                photo = self.photos[uid]
                avatar.config(image=photo, text="", width=self.avatar_px, height=self.avatar_px)
            else:
                avatar.config(text="·", width=2, height=1)
            avatar.pack(side="left", anchor="n", padx=(0, 6))
            if uid:
                if avatar_dict is not None:
                    avatar_dict[uid] = avatar
                else:
                    self.row_avatar_labels[uid] = avatar

        # 右侧内容区：第 1 行昵称 + 标签；放不下的标签换到下一行，与昵称左对齐
        content = tk.Frame(row, bg=BG)
        content.pack(side="left", fill="x", anchor="n")
        rules = match.get("rules", [])
        lines, more = chip_layout(len(rules), chip_lines)
        line_frames = []
        idx = 0
        for li, count in enumerate(lines):
            line = tk.Frame(content, bg=BG)
            line.pack(fill="x", anchor="w", pady=(0 if li == 0 else 1, 0))
            line_frames.append(line)
            if li == 0:
                tk.Label(line, text=match.get("name") or "?", bg=BG, fg=FG,
                         font=NAME_FONT).pack(side="left")
            for j in range(count):
                rule = rules[idx]
                idx += 1
                fg_color = rule.get("color") or theme.chip_color(rule.get("name", ""))
                chip = tk.Label(line, text=chip_text(rule), bg=theme.CHIP_BG,
                                fg=fg_color, font=TINY_FONT, padx=5, pady=1, cursor="hand2")
                chip._is_chip = True
                # 续行第一个标签贴着左边（与昵称对齐），其余与前一个隔 5px
                chip.pack(side="left", padx=(0 if (li > 0 and j == 0) else 5, 0))
                chip.bind("<Button-1>", lambda e, r=rule, m=match: self._on_chip_click(e, r, m))
                chip.bind("<Enter>", lambda e, c=chip: c.config(bg="#3d4046"), add="+")
                chip.bind("<Leave>", lambda e, c=chip: c.config(bg=theme.CHIP_BG), add="+")
                chip_reason = _resolve_rule_reason(rule)
                if chip_reason:
                    self._tooltip(chip, "%s: %s" % (rule.get("name", ""), chip_reason))
        if more > 0:
            more_lbl = tk.Label(line_frames[-1], text="+%d" % more, bg=BG, fg=FG_DIM, font=TINY_FONT)
            more_lbl.pack(side="left", padx=(4, 0))

        row_widgets = [w for w in self._descendants(row) if not getattr(w, "_is_chip", False)]
        tip_parts = []
        enc = match.get("encounters") or {}
        if enc.get("total"):
            tip_parts.append(t(
                "overlay.enc_tip",
                total=int(enc.get("total", 0)),
                pub=int(enc.get("public", 0)),
                priv=int(enc.get("private", 0)),
            ))
        reasons = t("common.semi_sep").join(
            "%s: %s" % (r.get("name", ""), _resolve_rule_reason(r))
            for r in rules if _resolve_rule_reason(r)
        )
        if reasons:
            tip_parts.append(reasons)
        tooltip_text = "\n".join(tip_parts)
        for w in row_widgets:
            w.bind("<Button-1>", lambda e, m=match: self._show_detail(m))
            w.bind("<Enter>", lambda e, r=row: self._hover(r, True))
            w.bind("<Leave>", lambda e, r=row: self._hover(r, False))
            if tooltip_text:
                self._tooltip(w, tooltip_text)

    @staticmethod
    def _descendants(widget):
        out = [widget]
        for child in widget.winfo_children():
            out.extend(Overlay._descendants(child))
        return out

    def _on_chip_click(self, event, rule, match):
        """点击标签：执行各规则的自定义动作（内置规则为详情弹窗，插件规则为自定义动作如打开网页）。"""
        if self.matcher and hasattr(self.matcher, "plugin_manager"):
            self.matcher.plugin_manager.handle_chip_action(rule, match, on_show_detail=self._show_detail)
        else:
            action = rule.get("action") or {}
            if action.get("type") == "open_url" and action.get("url"):
                import webbrowser
                webbrowser.open(action["url"])
            else:
                self._show_detail(match)
        return "break"

    def _hover(self, row, on):
        color = BG_HOVER if on else BG
        row.config(bg=color)
        for child in self._descendants(row)[1:]:
            try:
                if getattr(child, "_is_chip", False):
                    continue
                if isinstance(child, tk.Label) and child.cget("image"):
                    continue  # 头像图片不改底色
                child.config(bg=color)
            except tk.TclError:
                pass

    def _tooltip(self, widget, text):
        tip = {"win": None}

        def enter(_):
            if tip["win"] or not text:
                return
            x = widget.winfo_rootx() + 12
            y = widget.winfo_rooty() + widget.winfo_height() + 3
            tw = tk.Toplevel(widget)
            tw.wm_overrideredirect(True)
            tw.wm_geometry("+%d+%d" % (x, y))
            tk.Label(tw, text=text, background="#0f1011", foreground=FG,
                     relief="flat", font=TINY_FONT, justify="left",
                     padx=6, pady=3).pack()
            tip["win"] = tw

        def leave(_):
            if tip["win"]:
                tip["win"].destroy()
                tip["win"] = None

        widget.bind("<Enter>", enter, add="+")
        widget.bind("<Leave>", leave, add="+")

    # ---------- 尺寸/位置 ----------

    def _refit(self):
        self.top.update_idletasks()
        req_w = self.top.winfo_reqwidth()
        req_h = self.top.winfo_reqheight()
        sw = self.top.winfo_screenwidth()
        sh = self.top.winfo_screenheight()

        min_w = theme.px(MIN_WIDTH_BASE)
        max_w = int(sw * MAX_WIDTH_FACTOR)
        w = max(min(req_w, max_w), min_w)

        # 悬浮窗最大高度避免溢出屏幕下边缘
        max_h = max(100, sh - 40)
        h = min(req_h, max_h)

        if self._pos_saved():
            x, y = self._saved_pos()
            x = max(0, min(x, sw - w))
            y = max(0, min(y, sh - h))
        else:
            # 未保存过位置时始终贴屏幕右上角（窗口变宽时向左生长，不会跑出屏幕）
            x = max(0, sw - w - theme.px(48))
            y = min(120, max(0, sh - h))
        self.top.geometry("%dx%d+%d+%d" % (w, h, x, y))

    def _pos_saved(self):
        return self.config.get("ui", "overlay_x", default=-1) >= 0

    def _saved_pos(self):
        sw, sh = self.top.winfo_screenwidth(), self.top.winfo_screenheight()
        x = min(max(0, self.config.get("ui", "overlay_x", default=40)), sw - 80)
        y = min(max(0, self.config.get("ui", "overlay_y", default=120)), sh - 60)
        return x, y

    def _restore_position(self):
        # 初始位置由 _refit 决定（未保存过时贴屏幕右上角）
        pass

    def _bind_drag(self):
        def start(e):
            self._drag = (e.x_root - self.top.winfo_x(), e.y_root - self.top.winfo_y())

        def move(e):
            if self._drag:
                self.top.geometry("+%d+%d" % (e.x_root - self._drag[0], e.y_root - self._drag[1]))

        def release(_):
            if self._drag:
                self._drag = None
                self.config.set(self.top.winfo_x(), "ui", "overlay_x")
                self.config.set(self.top.winfo_y(), "ui", "overlay_y")

        for w in (self.header, self.dot, self.title_label, self.sub_label):
            w.bind("<Button-1>", start, add="+")
            w.bind("<B1-Motion>", move, add="+")
            w.bind("<ButtonRelease-1>", release, add="+")

    def toggle_collapse(self):
        self.collapsed = not self.collapsed
        self._update_layout_visibility(refit=True)

    def _should_show_presence_bar(self):
        if self.presence_engine is None:
            return False
        st = self._presence_state or self.presence_engine.get_state()
        return bool(st.get("auto_switch_enabled") or st.get("reminder_enabled"))

    def _update_layout_visibility(self, refit=True):
        radar_on = bool(self.config.get("radar", "enabled", default=True))
        pres_on = self._should_show_presence_bar()

        self.body.pack_forget()
        self.presence_bar.pack_forget()
        self.collapsed_line.pack_forget()

        if self.collapsed:
            self.collapsed_line.config(bg=self._presence_dot_color)
            self.collapsed_line.pack(fill="x", padx=1, pady=(0, 1))
        else:
            if radar_on:
                self.body.pack(fill="both", expand=True, padx=1, pady=(0, 1))
            if pres_on:
                self.presence_bar.pack(fill="x", padx=1, pady=(0, 1))

        self._showing_radar_body = radar_on and not self.collapsed
        self._showing_presence = pres_on and not self.collapsed
        if refit:
            self._refit()

    # ---------- 菜单 ----------

    def _popup_menu(self, event):
        menu = tk.Menu(self.top, tearoff=0, bg="#0f1011", fg=FG,
                       activebackground=BG_HOVER, activeforeground=FG,
                       font=SMALL_FONT, bd=0)
        menu.add_command(label=t("overlay.menu.open_main"), command=lambda: self._open_main_tab())
        menu.add_command(label=t("overlay.menu.collapse") if not self.collapsed else t("overlay.menu.expand"),
                         command=self.toggle_collapse)
        if self.presence_engine is not None:
            menu.add_separator()
            menu.add_command(label=t("overlay.menu.pause_30"),
                             command=lambda: self.presence_engine.pause_for(1800))
            menu.add_command(label=t("overlay.menu.resume"),
                             command=self.presence_engine.resume_auto_switch)
        menu.add_separator()
        topmost = tk.BooleanVar(value=bool(self.config.get("ui", "always_on_top", default=True)))
        menu.add_checkbutton(label=t("overlay.menu.topmost"), variable=topmost,
                             command=lambda: self._set_topmost(topmost.get()))
        alpha_menu = tk.Menu(menu, tearoff=0, bg="#0f1011", fg=FG,
                             activebackground=BG_HOVER, activeforeground=FG, font=SMALL_FONT)
        for pct in (100, 90, 80, 70):
            alpha_menu.add_command(label="%d%%" % pct,
                                   command=lambda p=pct: self._set_alpha(p / 100.0))
        menu.add_cascade(label=t("overlay.menu.alpha"), menu=alpha_menu)
        menu.add_separator()
        menu.add_command(label=t("overlay.menu.quit"), command=self.on_quit)
        menu.tk_popup(event.x_root, event.y_root)

    def _set_topmost(self, value):
        self.top.attributes("-topmost", bool(value))
        self.config.set(bool(value), "ui", "always_on_top")

    def _set_alpha(self, value):
        self.set_alpha(value)
        self.config.set(value, "ui", "alpha")

    # ---------- 事件与线程安全调度与销毁清理 ----------

    def _on_top_destroy(self, event=None):
        if event is None or event.widget is self.top:
            self._cancel_all_afters()

    def _cancel_all_afters(self):
        self._destroyed = True
        for attr in (
            "_poll_after_id",
            "_appwindow_after_id",
            "_header_refresh_after_id",
            "_full_refresh_after_id",
            "_reminder_after_id",
            "_reminder_flash_id",
            "_drain_idle_id",
        ):
            aid = getattr(self, attr, None)
            if aid:
                try:
                    self.top.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)

    def destroy(self):
        self._cancel_all_afters()
        try:
            if self.top.winfo_exists():
                self.top.destroy()
        except Exception:
            pass

    def dispatch_ui(self, callback):
        """线程安全地向 Tkinter 主线程派发 UI 更新任务。"""
        if self._destroyed:
            return
        self.ui_queue.put(callback)
        if threading.current_thread() is threading.main_thread():
            try:
                if not self._destroyed and self._drain_idle_id is None:
                    self._drain_idle_id = self.top.after_idle(self._drain_ui)
            except Exception:
                pass

    def _drain_ui(self):
        self._drain_idle_id = None
        if self._destroyed:
            return
        try:
            for _ in range(50):
                cb = self.ui_queue.get_nowait()
                try:
                    cb()
                except Exception:
                    pass
        except queue.Empty:
            pass

    def _poll(self):
        self._poll_after_id = None
        if self._destroyed:
            return
        try:
            if not self.top.winfo_exists():
                return
        except tk.TclError:
            return
        self._drain_ui()
        try:
            for _ in range(50):
                self._handle(self.events.get_nowait())
        except queue.Empty:
            pass
        try:
            if not self._destroyed and self.top.winfo_exists():
                self._poll_after_id = self.top.after(150, self._poll)
        except tk.TclError:
            pass

    def _handle(self, event):
        if self._destroyed:
            return
        etype = event.get("type")
        if etype == "status":
            changed = False
            text_spec = event.get("text_spec")
            if i18n.is_spec(text_spec):
                rendered = i18n.render_spec(text_spec)
                if text_spec != self.status_spec or rendered != self.status_text:
                    self.status_spec = text_spec
                    self.status_text = rendered
                    changed = True
            elif event.get("text"):
                if event["text"] != self.status_text or self.status_spec is not None:
                    self.status_spec = None
                    self.status_text = event["text"]
                    changed = True
            level = event.get("level", "info")
            if level != self.status_level:
                self.status_level = level
                changed = True
            players = event.get("players")
            if players is not None and players != getattr(self, "_players", None):
                self._players = players
                changed = True
            if changed:
                self._schedule_header_refresh()
        elif etype == "matches":
            new_matches = event.get("matches", [])
            players = event.get("players")
            if players is not None and players != getattr(self, "_players", None):
                self._players = players
            changed = self._matches_changed(new_matches)
            self.matches = new_matches
            if changed:
                self._schedule_full_refresh()
            else:
                self._schedule_header_refresh()
        elif etype == "avatar":
            self._apply_avatar(event.get("user_id"), event.get("data"))
        elif etype == "presence_state":
            self._presence_state = event
            self._refresh_presence_bar(refit=True)
        elif etype == "presence_reminder":
            self.trigger_reminder_highlight(event.get("text") or event.get("rule_name") or t("overlay.reminder_default"))

    def trigger_reminder_highlight(self, text, duration_ms=30000):
        if self._destroyed:
            return
        self._reminder_text = str(text or t("overlay.reminder_default"))
        self._reminder_until = time.monotonic() + max(0.5, duration_ms / 1000.0)
        self._reminder_flash_phase = 8
        for attr in ("_reminder_after_id", "_reminder_flash_id"):
            aid = getattr(self, attr, None)
            if aid:
                try:
                    self.top.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)
        self._refresh_presence_bar(refit=True)
        if not self._destroyed:
            self._reminder_flash_id = self.top.after(350, self._step_reminder_flash)
            self._reminder_after_id = self.top.after(int(duration_ms), self._clear_reminder_highlight)

    def _step_reminder_flash(self):
        self._reminder_flash_id = None
        if self._destroyed:
            return
        try:
            if not self.top.winfo_exists():
                return
        except tk.TclError:
            return
        if self._reminder_flash_phase > 0 and time.monotonic() < self._reminder_until:
            self._reminder_flash_phase -= 1
            self._refresh_presence_bar(refit=False)
            if not self._destroyed:
                self._reminder_flash_id = self.top.after(350, self._step_reminder_flash)

    def _clear_reminder_highlight(self):
        self._reminder_after_id = None
        if self._destroyed:
            return
        try:
            if not self.top.winfo_exists():
                return
        except tk.TclError:
            return
        self._reminder_until = 0.0
        self._reminder_text = ""
        self._reminder_flash_phase = 0
        self._refresh_presence_bar(refit=True)

    def _refresh_presence_bar(self, refit=True):
        if self.presence_engine is None:
            return
        st = self._presence_state or self.presence_engine.get_state()
        dot_color = st.get("dot_color") or "#888888"
        self._presence_dot_color = dot_color
        self.collapsed_line.config(bg=dot_color)

        is_alert = bool(self._reminder_text and time.monotonic() < self._reminder_until)
        if is_alert:
            flash_alt = (self._reminder_flash_phase % 2 == 1)
            row_bg = "#5f430b" if flash_alt else "#453008"
            sep_bg = WARN
            fg_col = "#ffe6a3" if flash_alt else "#ffd27d"
            bar_dot = WARN
            text = "🔔 " + short_text(self._reminder_text, 64)
        else:
            row_bg = BG_CARD
            sep_bg = BORDER
            bar_dot = dot_color
            auto_on = bool(st.get("auto_switch_enabled"))
            base = st.get("effective_overlay_text") or st.get("active_rule_name") or t("tab.presence")
            text = base if auto_on else (base + t("overlay.bar.disabled_suffix"))
            if st.get("manual_override_paused"):
                text += t("overlay.bar.paused_manual")
                fg_col = WARN
            elif st.get("timed_pause_remaining", 0) > 0:
                text += t("overlay.bar.paused_timed")
                fg_col = WARN
            elif st.get("vrc_running") and not (st.get("osc") or {}).get("osc_online"):
                text += t("overlay.bar.no_osc")
                fg_col = WARN
            elif st.get("vrc_running") and not (st.get("osc") or {}).get("voice_received"):
                text = t("overlay.bar.no_voice")
                fg_col = WARN
            elif auto_on and st.get("cookie_valid") is False:
                err = st.get("api_error") or ""
                is_missing = (
                    (not self.config.auth_cookie)
                    or (st.get("api_error_code") == "no_cookie")
                    or (err == t("presence.engine.err_no_cookie"))
                    or (not err)
                )
                text += t("overlay.bar.no_cookie") if is_missing else t("overlay.bar.cookie_invalid")
                fg_col = ERR
            else:
                fg_col = FG if auto_on else FG_DIM

        self.presence_bar.config(bg=row_bg)
        self._presence_sep.config(bg=sep_bg)
        self._presence_row.config(bg=row_bg)
        self.presence_dot.config(bg=row_bg)
        self.presence_label.config(bg=row_bg, fg=fg_col, text=text)
        self._draw_presence_dot(bar_dot)

        want_pres = self._should_show_presence_bar()
        if not self.collapsed and want_pres != self._showing_presence:
            self._update_layout_visibility(refit=refit)
        elif refit:
            self._refit()

    def _schedule_header_refresh(self):
        if self._destroyed or getattr(self, "_header_refresh_pending", False) or getattr(self, "_full_refresh_pending", False):
            return
        self._header_refresh_pending = True
        self._header_refresh_after_id = self.top.after(50, self._do_header_refresh)

    def _do_header_refresh(self):
        self._header_refresh_after_id = None
        self._header_refresh_pending = False
        if self._destroyed:
            return
        self._refresh_header()

    def _schedule_full_refresh(self):
        if self._destroyed or getattr(self, "_full_refresh_pending", False):
            return
        self._full_refresh_pending = True
        self._full_refresh_after_id = self.top.after(50, self._do_full_refresh)

    def _do_full_refresh(self):
        self._full_refresh_after_id = None
        self._full_refresh_pending = False
        if self._destroyed:
            return
        self._refresh_header()
        self._rebuild_rows()

    def _refresh_header(self):
        self._draw_dot(STATUS_COLOR.get(self.status_level, "#888888"))
        self.title_label.config(text=t("overlay.matches_count", count=len(self.matches)))
        parts = []
        players = getattr(self, "_players", 0)
        if players:
            parts.append(t("overlay.room_players", count=players))
        status_text = (
            i18n.render_spec(self.status_spec)
            if i18n.is_spec(self.status_spec)
            else self.status_text
        )
        if status_text:
            parts.append(short_text_width(status_text, 28))
        self.sub_label.config(text=" · ".join(parts))

    def _draw_dot(self, color):
        self.dot.delete("all")
        d = self._dot_size - 1
        self.dot.create_oval(0, 0, d, d, fill=color, outline="")

    def _draw_presence_dot(self, color):
        self.presence_dot.delete("all")
        d = self._p_dot_size - 1
        self.presence_dot.create_oval(0, 0, d, d, fill=color, outline="")

    def _apply_avatar(self, uid, data):
        if not uid or not data or not HAS_PIL:
            return
        try:
            size = self.avatar_px
            img = Image.open(io.BytesIO(data)).convert("RGBA").resize((size, size), Image.LANCZOS)
            photo = ImageTk.PhotoImage(img, master=self.root)
        except Exception:
            return
        self.photos[uid] = photo
        label = self.row_avatar_labels.get(uid)
        if label:
            label.config(image=photo, text="", width=self.avatar_px, height=self.avatar_px)

    def apply_settings(self):
        self.top.attributes("-topmost", bool(self.config.get("ui", "always_on_top", default=True)))
        self.set_alpha(float(self.config.get("ui", "alpha", default=0.9) or 0.9))
        self._rebuild_rows(force=True)
        if self.presence_engine is not None:
            self._presence_state = self.presence_engine.get_state()
            self._refresh_presence_bar(refit=False)
        self._update_layout_visibility(refit=True)

    def apply_language(self):
        """切换界面语言后立即刷新悬浮窗标题、顶栏、空列表提示与底部状态栏。"""
        if self._destroyed:
            return
        if i18n.is_spec(self.status_spec):
            self.status_text = i18n.render_spec(self.status_spec)
        self._update_window_title()
        self._refresh_header()
        self._rebuild_rows(force=True)
        if self.presence_engine is not None:
            self._presence_state = self.presence_engine.get_state()
            self._refresh_presence_bar(refit=True)
        else:
            self._refit()

    # ---------- 详情弹窗 ----------

    def _show_detail(self, match):
        win = tk.Toplevel(self.top)
        self._detail_win = win
        win.title(match.get("name") or t("overlay.detail.title"))
        win.configure(bg=BG)
        win.attributes("-topmost", True)

        def make_copy_btn(parent, text_to_copy, btn_text=None):
            label_text = btn_text if btn_text is not None else t("common.copy")
            copied_text = t("common.copied")
            btn = tk.Label(parent, text=label_text, bg=BG_CARD, fg=FG_DIM,
                           font=TINY_FONT, padx=6, pady=1, cursor="hand2",
                           highlightthickness=1, highlightbackground=BORDER)

            def on_enter(e):
                if btn.cget("text") != copied_text:
                    btn.config(bg=BG_HOVER, fg=FG)

            def on_leave(e):
                if btn.cget("text") != copied_text:
                    btn.config(bg=BG_CARD, fg=FG_DIM)

            def on_click(e):
                if not text_to_copy:
                    return
                try:
                    win.clipboard_clear()
                    win.clipboard_append(text_to_copy)
                    win.update()
                except Exception:
                    pass
                btn.config(text=copied_text, fg=OK, bg=BG_CARD)
                win.after(1200, lambda: btn.config(text=label_text, fg=FG_DIM, bg=BG_CARD))

            btn.bind("<Enter>", on_enter)
            btn.bind("<Leave>", on_leave)
            btn.bind("<Button-1>", on_click)
            return btn

        body = tk.Frame(win, bg=BG, padx=14, pady=12)
        body.pack(fill="both", expand=True)

        head = tk.Frame(body, bg=BG)
        head.pack(fill="x")
        uid = match.get("user_id") or ""

        detail_photo = None
        if HAS_PIL and uid:
            disk_path = os.path.join(self.matcher.avatar_dir, hashlib.md5(uid.encode()).hexdigest() + ".png")
            if os.path.exists(disk_path):
                try:
                    img = Image.open(disk_path).convert("RGBA").resize((48, 48), Image.LANCZOS)
                    detail_photo = ImageTk.PhotoImage(img, master=win)
                except Exception:
                    detail_photo = None
            if not detail_photo and self.photos.get(uid):
                detail_photo = self.photos[uid]

        if detail_photo:
            win._detail_photo = detail_photo
            tk.Label(head, image=detail_photo, bg=BG).pack(side="left", padx=(0, 10))

        info_box = tk.Frame(head, bg=BG)
        info_box.pack(side="left", fill="x", expand=True)

        # 用户名
        name = match.get("name") or ""
        name_row = tk.Frame(info_box, bg=BG)
        name_row.pack(anchor="w", fill="x")
        tk.Label(name_row, text=name, bg=BG, fg=FG,
                 font=(theme.FONT, 13, "bold")).pack(side="left")
        if name:
            make_copy_btn(name_row, name).pack(side="left", padx=(8, 0))

        # 用户 ID
        if uid:
            uid_row = tk.Frame(info_box, bg=BG)
            uid_row.pack(anchor="w", fill="x", pady=(3, 0))
            tk.Label(uid_row, text=uid, bg=BG, fg=FG_DIM, font=TINY_FONT).pack(side="left")
            make_copy_btn(uid_row, uid).pack(side="left", padx=(8, 0))

        # 相遇次数统计（总次数 + 公开房 / 私人房）
        enc = None
        if uid and self.matcher and hasattr(self.matcher, "get_encounter"):
            enc = self.matcher.get_encounter(uid)
        if not enc:
            enc = match.get("encounters") or {"total": 0, "public": 0, "private": 0}
        enc_row = tk.Frame(info_box, bg=BG)
        enc_row.pack(anchor="w", fill="x", pady=(3, 0))
        enc_text = t(
            "overlay.detail.enc",
            total=int(enc.get("total", 0)),
            pub=int(enc.get("public", 0)),
            priv=int(enc.get("private", 0)),
        )
        win._encounter_label = tk.Label(enc_row, text=enc_text, bg=BG, fg=FG_DIM, font=TINY_FONT)
        win._encounter_label.pack(side="left")

        # 个人资料语言
        profile_langs = extract_profile_languages(match.get("profile") or {})
        if profile_langs:
            lang_names = [language_display_name(c) for c in profile_langs]
            lang_row = tk.Frame(info_box, bg=BG)
            lang_row.pack(anchor="w", fill="x", pady=(3, 0))
            tk.Label(lang_row, text=t("overlay.detail.languages", langs=" · ".join(lang_names)), bg=BG, fg=FG_DIM,
                     font=TINY_FONT).pack(side="left")

        # 命中规则
        for rule in match.get("rules", []):
            line = tk.Frame(body, bg=BG)
            line.pack(fill="x", pady=(8, 0))
            tk.Label(line, text=rule.get("name", ""), bg=theme.CHIP_BG,
                     fg=rule.get("color") or theme.chip_color(rule.get("name", "")),
                     font=SMALL_FONT, padx=6, pady=1).pack(side="left")
            rule_reason = _resolve_rule_reason(rule)
            if rule_reason:
                tk.Label(line, text="  " + rule_reason, bg=BG, fg=FG_DIM,
                         font=SMALL_FONT).pack(side="left")

        # 共同好友
        mf_frame = tk.Frame(body, bg=BG)
        mf_frame.pack(fill="x", pady=(10, 0))
        mf_head = tk.Frame(mf_frame, bg=BG)
        mf_head.pack(fill="x")
        mf_title = tk.Label(mf_head, text=t("overlay.detail.mutuals"), bg=BG, fg=FG_DIM, font=SMALL_FONT)
        mf_title.pack(side="left")

        mf_content = tk.Frame(mf_frame, bg=BG)
        mf_content.pack(fill="x", pady=(4, 0))

        def render_mutuals(friends):
            for w in mf_content.winfo_children():
                w.destroy()
            if not friends:
                tk.Label(mf_content, text=t("overlay.detail.mutuals_none"), bg=BG, fg=FG_DIM, font=TINY_FONT).pack(anchor="w")
                mf_title.config(text=t("overlay.detail.mutuals_count", count=0))
                return
            mf_title.config(text=t("overlay.detail.mutuals_count", count=len(friends)))
            flow = theme.FlowFrame(mf_content, hgap=6, vgap=4)
            flow.pack(fill="x")
            for i, f in enumerate(friends[:20]):
                f_name = f.get("displayName") or f.get("name") or "?"
                f_id = f.get("id") or f.get("userId") or ""
                item_chip = tk.Frame(flow, bg=BG_CARD, highlightthickness=1, highlightbackground=BORDER, padx=5, pady=2)
                tk.Label(item_chip, text=f_name, bg=BG_CARD, fg=FG, font=TINY_FONT).pack(side="left")
                if f_id:
                    make_copy_btn(item_chip, f_id, btn_text=t("overlay.detail.copy_id")).pack(side="left", padx=(4, 0))
                flow.add(item_chip)
            if len(friends) > 20:
                flow.add(tk.Label(flow, text=t("overlay.detail.mutuals_more", count=len(friends)), bg=BG, fg=FG_DIM, font=TINY_FONT))
            flow.relayout()

        me = self.matcher._get_me_uid() if hasattr(self.matcher, "_get_me_uid") else ""
        if not me or not uid:
            render_mutuals([])
        else:
            cached_friends = None
            if hasattr(self.matcher, "cache"):
                cf, fetched_at = self.matcher.cache.get_mutual_friends(me, uid)
                from matcher import MUTUAL_TTL
                if cf is not None and time.time() - fetched_at < MUTUAL_TTL:
                    cached_friends = cf

            if cached_friends is not None:
                render_mutuals(cached_friends)
            else:
                loading_lbl = tk.Label(mf_content, text=t("overlay.detail.mutuals_loading"), bg=BG, fg=FG_DIM, font=TINY_FONT)
                loading_lbl.pack(anchor="w")

                def fetch_task():
                    try:
                        flist = self.matcher._get_mutual_friends_list(me, uid)
                    except Exception:
                        flist = []

                    def do_render():
                        try:
                            if win.winfo_exists():
                                render_mutuals(flist or [])
                        except Exception:
                            pass

                    self.dispatch_ui(do_render)

                threading.Thread(target=fetch_task, daemon=True, name="FetchMutualDetail").start()

        # 简介
        bio_text = (match.get("profile") or {}).get("bio") or ""
        bio_head = tk.Frame(body, bg=BG)
        bio_head.pack(fill="x", pady=(12, 4))
        tk.Label(bio_head, text=t("overlay.detail.bio"), bg=BG, fg=FG_DIM, font=SMALL_FONT).pack(side="left")
        if bio_text:
            make_copy_btn(bio_head, bio_text, btn_text=t("overlay.detail.copy_bio")).pack(side="left", padx=(8, 0))

        bio_box = tk.Text(body, height=8, wrap="word", relief="flat", bg="#131417", fg=FG,
                          insertbackground=FG, selectbackground="#34435c", selectforeground=FG,
                          font=SMALL_FONT, padx=8, pady=6, highlightthickness=1,
                          highlightbackground=BORDER)
        bio_box.insert("1.0", bio_text or t("overlay.detail.no_bio"))
        bio_box.config(state="disabled")
        bio_box.pack(fill="both", expand=True)

        # 外部链接
        links = (match.get("profile") or {}).get("bioLinks") or []
        if links:
            links_head = tk.Frame(body, bg=BG)
            links_head.pack(fill="x", pady=(10, 2))
            tk.Label(links_head, text=t("overlay.detail.links"), bg=BG, fg=FG_DIM, font=SMALL_FONT).pack(side="left")

            for link in links:
                link_row = tk.Frame(body, bg=BG)
                link_row.pack(fill="x", pady=(2, 0))
                make_copy_btn(link_row, link, btn_text=t("common.copy")).pack(side="right", padx=(8, 0))
                lbl = tk.Label(link_row, text=link, bg=BG, fg="#6cb2ff", cursor="hand2",
                               font=SMALL_FONT, anchor="w")
                lbl.pack(side="left", fill="x", expand=True)
                lbl.bind("<Button-1>", lambda e, u=link: webbrowser.open(u))
        return win
