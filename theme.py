"""深色主题：颜色常量 + ttk 样式（基于 clam 主题，Windows 上可完全自定义配色）+ 高DPI适配。"""
import ctypes
import hashlib
import math
import tkinter as tk
from tkinter import ttk, font as tkfont

SCALE = 1.0   # 像素尺寸缩放系数（系统 DPI / 96），init_scaling() 后生效


def enable_high_dpi():
    """声明进程 DPI 感知，避免 Windows 把 96DPI 渲染的窗口位图拉伸导致模糊。

    必须在创建任何窗口（tk.Tk()）之前调用。
    """
    if not hasattr(ctypes, "windll"):
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def init_scaling(root):
    """创建 Tk root 后调用：计算像素缩放系数并应用到 ttk 像素尺寸。"""
    global SCALE
    try:
        SCALE = max(1.0, root.winfo_fpixels("1i") / 96.0)
    except Exception:
        SCALE = 1.0
    return SCALE


def px(n):
    """把按 96DPI 设计的像素尺寸换算成当前 DPI 的实际像素。"""
    return int(n * SCALE)


BG        = "#1e1f22"   # 主背景
BG_ALT    = "#26282b"   # 列表/次级背景
BG_CARD   = "#2b2d31"   # 卡片/按钮
BG_INPUT  = "#131417"   # 输入框
BG_HOVER  = "#33363b"
BORDER    = "#3a3d42"
FG        = "#e6e7ea"
FG_DIM    = "#9aa0a8"
ACCENT    = "#5aa2ff"
OK        = "#3ba55d"
WARN      = "#faa61a"
ERR       = "#ed4245"
LINK      = "#6cb2ff"

CHIP_COLORS = ["#7bd88f", "#69c0ff", "#f5b971", "#e397de", "#66d9e5", "#ffd76e", "#b3a3ff"]
CHIP_BG = "#33363b"

# 规则标签的可选颜色（18 色，色相彼此错开，深色底上都清晰）
RULE_COLORS = [
    "#ff5c5c",  # 红
    "#ff8c4d",  # 橙
    "#ffb84d",  # 琥珀
    "#ffe14d",  # 黄
    "#d6ff4d",  # 黄绿
    "#8cff5c",  # 绿
    "#4dff88",  # 翠
    "#4dffd2",  # 薄荷
    "#4de5ff",  # 天青
    "#4db8ff",  # 天蓝
    "#5c8cff",  # 蓝
    "#8c5cff",  # 靛
    "#b84dff",  # 紫
    "#e55cff",  # 品红
    "#ff5cd6",  # 玫
    "#ff5c8c",  # 粉红
    "#c0c0c0",  # 灰
    "#ffffff",  # 白
]

FONT = "Microsoft YaHei UI"


def chip_color(name):
    return CHIP_COLORS[int(hashlib.md5(name.encode("utf-8")).hexdigest(), 16) % len(CHIP_COLORS)]


def add_tooltip(widget, text):
    """悬停提示（不占布局空间）。text 可以是返回字符串的函数，悬停时才取值（用于实时数据）。"""
    if not text:
        return
    tip = {"win": None}

    def enter(_):
        if tip["win"]:
            return
        shown = text() if callable(text) else text
        if not shown:
            return
        x = widget.winfo_rootx() + 10
        y = widget.winfo_rooty() + widget.winfo_height() + 2
        tw = tk.Toplevel(widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry("+%d+%d" % (x, y))
        tk.Label(tw, text=shown, background="#0f1011", foreground="#e6e7ea",
                 relief="flat", font=(FONT, 8), justify="left", padx=6, pady=3).pack()
        tip["win"] = tw

    def leave(_):
        if tip["win"]:
            tip["win"].destroy()
            tip["win"] = None

    widget.bind("<Enter>", enter, add="+")
    widget.bind("<Leave>", leave, add="+")


_INDICATOR_SIZE = 16          # 复选框/单选框边长（96DPI 下的像素）
_IND_FILL = BG_INPUT          # 方框底色
_IND_LINE = "#5c6068"         # 方框描边
_IND_LINE_HOVER = "#8a9099"
_IND_LINE_DISABLED = "#3a3d42"
_IND_MARK = "#ffffff"         # 勾 / 圆点
_IND_MARK_DISABLED = "#6b7078"


def _indicator_image(kind, checked, line, mark):
    """画一个复选框（kind="check"）或单选框（kind="radio"）指示器，返回 PIL RGBA 图。

    先按 4 倍尺寸画再缩小，边缘抗锯齿；背景透明，放在任何底色上都不露白边。
    """
    from PIL import Image, ImageDraw

    size = max(12, px(_INDICATOR_SIZE))
    k = 4
    big = size * k
    unit = big / 16.0                   # 以 16×16 的设计坐标作图
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    stroke = max(k, int(round(1.2 * unit)))
    box = (unit * 0.5, unit * 0.5, big - unit * 0.5 - 1, big - unit * 0.5 - 1)
    if kind == "radio":
        d.ellipse(box, fill=_IND_FILL, outline=line, width=stroke)
        if checked:
            r = unit * 3.6
            c = big / 2.0
            d.ellipse((c - r, c - r, c + r, c + r), fill=mark)
    else:
        d.rounded_rectangle(box, radius=unit * 3, fill=_IND_FILL, outline=line, width=stroke)
        if checked:
            pts = [(unit * 3.8, unit * 8.4), (unit * 6.8, unit * 11.3), (unit * 12.3, unit * 5.2)]
            w = int(round(unit * 2.0))
            d.line(pts, fill=mark, width=w, joint="curve")
            for x, y in (pts[0], pts[-1]):      # 圆头线端
                d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=mark)
    img = img.resize((size, size), Image.LANCZOS)
    out = Image.new("RGBA", (size + px(6), size), (0, 0, 0, 0))   # 右侧透明留白 = 与文字的间距
    out.paste(img, (0, 0))
    return out


def _globe_image(size_96=17, color=FG_DIM):
    """画一个带经纬度线的线框地球图标，返回 PIL RGBA 图（4x 超采样抗锯齿）。"""
    from PIL import Image, ImageDraw

    size = max(14, px(size_96))
    k = 4
    big = size * k
    unit = big / 16.0
    stroke = max(k, int(round(1.15 * unit)))
    cx = cy = big / 2.0
    r = big / 2.0 - unit * 0.85

    # 先画在透明画布上，并用圆形遮罩裁切内部经纬线，避免超出外圆
    inner = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    di = ImageDraw.Draw(inner)
    # 中央经线
    di.line((cx, cy - r, cx, cy + r), fill=color, width=stroke)
    # 两侧弧形经线（内接椭圆）
    rx = r * 0.50
    di.ellipse((cx - rx, cy - r, cx + rx, cy + r), outline=color, width=stroke)
    # 赤道线
    di.line((cx - r, cy, cx + r, cy), fill=color, width=stroke)
    # 南北纬线（略微向极点弯曲的弧线效果：使用大半径上下偏移椭圆，或干净的上下纬线）
    lat_y = r * 0.48
    di.line((cx - r, cy - lat_y, cx + r, cy - lat_y), fill=color, width=stroke)
    di.line((cx - r, cy + lat_y, cx + r, cy + lat_y), fill=color, width=stroke)

    mask = Image.new("L", (big, big), 0)
    dm = ImageDraw.Draw(mask)
    dm.ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)

    out = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    out.paste(inner, (0, 0), mask)
    do = ImageDraw.Draw(out)
    # 最后描一遍清晰的外圆轮廓
    do.ellipse((cx - r, cy - r, cx + r, cy + r), outline=color, width=stroke)
    return out.resize((size, size), Image.LANCZOS)


def globe_icon_image(root, size=17, color=FG_DIM):
    """返回缓存在 root 上的线框地球 PhotoImage（无 Pillow 时返回 None）。"""
    try:
        from PIL import ImageTk
    except Exception:
        return None
    cache = getattr(root, "_globe_images", None)
    if cache is None:
        cache = {}
        root._globe_images = cache
    key = (int(size), str(color), round(SCALE, 3))
    img = cache.get(key)
    if img is None:
        img = ImageTk.PhotoImage(_globe_image(size_96=size, color=color), master=root)
        cache[key] = img
    return img


def _install_indicators(root, style):
    """把 clam 主题自带的小号复选框/单选框换成深色方框 + 白色勾（圆框 + 白点）的图片指示器。"""
    try:
        from PIL import ImageTk
    except Exception:
        return
    images = getattr(root, "_indicator_images", None)
    if images is None:
        images = {}
        for kind in ("check", "radio"):
            for name, checked, line, mark in (
                ("off", False, _IND_LINE, _IND_MARK),
                ("off_hover", False, _IND_LINE_HOVER, _IND_MARK),
                ("off_disabled", False, _IND_LINE_DISABLED, _IND_MARK_DISABLED),
                ("on", True, _IND_LINE, _IND_MARK),
                ("on_hover", True, _IND_LINE_HOVER, _IND_MARK),
                ("on_disabled", True, _IND_LINE_DISABLED, _IND_MARK_DISABLED),
            ):
                images[(kind, name)] = ImageTk.PhotoImage(
                    _indicator_image(kind, checked, line, mark), master=root)
        root._indicator_images = images   # 保持引用，否则图片会被回收

    for kind, widget in (("check", "Checkbutton"), ("radio", "Radiobutton")):
        element = "Dark.%s.indicator" % widget
        if element not in style.element_names():
            img = lambda n: images[(kind, n)]
            style.element_create(
                element, "image", img("off"),
                ("selected", "disabled", img("on_disabled")),
                ("disabled", img("off_disabled")),
                ("selected", "active", img("on_hover")),
                ("selected", img("on")),
                ("active", img("off_hover")),
                sticky="w",
            )
        style.layout("T" + widget, [
            ("%s.padding" % widget, {"sticky": "nswe", "children": [
                (element, {"side": "left", "sticky": ""}),
                ("%s.focus" % widget, {"side": "left", "sticky": "w", "children": [
                    ("%s.label" % widget, {"sticky": "nswe"}),
                ]}),
            ]}),
        ])


def apply_dark_style(root):
    # Tk 原生控件全局后备样式（确保 Combobox 弹出列表、Listbox、Text、Menu 等在 Windows 下不回退到默认白色）
    for pattern, value in [
        ("*ComboboxPopdown.background", BG),
        ("*TCombobox*Listbox.background", BG_INPUT),
        ("*TCombobox*Listbox.foreground", FG),
        ("*TCombobox*Listbox.selectBackground", "#34435c"),
        ("*TCombobox*Listbox.selectForeground", FG),
        ("*TCombobox*Listbox.relief", "flat"),
        ("*TCombobox*Listbox.borderWidth", 0),
        ("*TCombobox*Listbox.highlightThickness", 1),
        ("*TCombobox*Listbox.highlightBackground", BORDER),
        ("*TCombobox*Listbox.highlightColor", BORDER),
        ("*TCombobox*Listbox.font", (FONT, 9)),
        ("*ComboboxListbox.background", BG_INPUT),
        ("*ComboboxListbox.foreground", FG),
        ("*ComboboxListbox.selectBackground", "#34435c"),
        ("*ComboboxListbox.selectForeground", FG),
        ("*ComboboxListbox.relief", "flat"),
        ("*ComboboxListbox.borderWidth", 0),
        ("*ComboboxListbox.highlightThickness", 1),
        ("*ComboboxListbox.highlightBackground", BORDER),
        ("*ComboboxListbox.highlightColor", BORDER),
        ("*ComboboxListbox.font", (FONT, 9)),
        ("*Listbox.background", BG_INPUT),
        ("*Listbox.foreground", FG),
        ("*Listbox.selectBackground", "#34435c"),
        ("*Listbox.selectForeground", FG),
        ("*Listbox.relief", "flat"),
        ("*Listbox.highlightBackground", BORDER),
        ("*Listbox.highlightColor", BORDER),
        ("*Text.background", BG_INPUT),
        ("*Text.foreground", FG),
        ("*Text.insertBackground", FG),
        ("*Text.selectBackground", "#34435c"),
        ("*Text.selectForeground", FG),
        ("*Entry.background", BG_INPUT),
        ("*Entry.foreground", FG),
        ("*Entry.insertBackground", FG),
        ("*Entry.selectBackground", "#34435c"),
        ("*Entry.selectForeground", FG),
        ("*Menu.background", "#0f1011"),
        ("*Menu.foreground", FG),
        ("*Menu.activeBackground", BG_HOVER),
        ("*Menu.activeForeground", FG),
        ("*Toplevel.background", BG),
    ]:
        root.option_add(pattern, value)

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    style.configure(".", background=BG, foreground=FG, bordercolor=BORDER,
                    lightcolor=BG, darkcolor=BG, troughcolor=BG_ALT,
                    focuscolor=BG, selectbackground="#3b5a7a", selectforeground=FG,
                    font=(FONT, 9))
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG, foreground=FG)
    style.configure("Dim.TLabel", background=BG, foreground=FG_DIM)
    style.configure("Head.TLabel", background=BG, foreground=FG, font=(FONT, 10, "bold"))

    style.configure("TButton", background=BG_CARD, foreground=FG, borderwidth=0,
                    padding=(px(10), px(4)), relief="flat")
    style.map("TButton", background=[("active", BG_HOVER), ("disabled", BG_ALT)],
              foreground=[("disabled", FG_DIM)])
    style.configure("Tool.TButton", background=BG_CARD, foreground=FG, borderwidth=0,
                    padding=(px(7), px(3)), relief="flat", font=(FONT, 9))
    style.map("Tool.TButton", background=[("active", BG_HOVER), ("disabled", BG_ALT)],
              foreground=[("disabled", FG_DIM)])
    style.configure("Accent.TButton", background="#2d5a9e", foreground="#ffffff")
    style.map("Accent.TButton", background=[("active", "#3a6cbb"), ("disabled", BG_CARD)])

    style.configure("TEntry", fieldbackground=BG_INPUT, foreground=FG,
                    insertcolor=FG, bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                    padding=px(3))
    style.map("TEntry",
              fieldbackground=[("readonly", BG_ALT), ("disabled", BG_ALT)],
              foreground=[("readonly", FG), ("disabled", FG_DIM)],
              bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)])
    style.configure("TText", background=BG_INPUT, foreground=FG)

    # 下拉选择框（深色背景、暗色输入底色、只读状态与弹出列表完全适配）
    style.configure("TCombobox",
                    fieldbackground=BG_INPUT,
                    background=BG_CARD,
                    foreground=FG,
                    arrowcolor=FG,
                    arrowsize=px(14),
                    bordercolor=BORDER,
                    lightcolor=BORDER,
                    darkcolor=BORDER,
                    insertcolor=FG,
                    relief="flat",
                    padding=(px(6), px(3)))
    style.map("TCombobox",
              fieldbackground=[("readonly", "focus", BG_INPUT),
                               ("readonly", BG_INPUT),
                               ("disabled", BG_ALT)],
              background=[("active", BG_HOVER), ("disabled", BG_ALT)],
              foreground=[("disabled", FG_DIM)],
              arrowcolor=[("disabled", FG_DIM)],
              bordercolor=[("focus", ACCENT)],
              lightcolor=[("focus", ACCENT)],
              selectbackground=[("readonly", BG_INPUT)],
              selectforeground=[("readonly", FG)])

    # 微调数值框
    style.configure("TSpinbox",
                    fieldbackground=BG_INPUT,
                    background=BG_CARD,
                    foreground=FG,
                    arrowcolor=FG,
                    bordercolor=BORDER,
                    lightcolor=BORDER,
                    darkcolor=BORDER,
                    insertcolor=FG,
                    relief="flat",
                    padding=px(3))
    style.map("TSpinbox",
              fieldbackground=[("readonly", BG_INPUT), ("disabled", BG_ALT)],
              background=[("active", BG_HOVER), ("disabled", BG_ALT)],
              foreground=[("disabled", FG_DIM)],
              arrowcolor=[("disabled", FG_DIM)],
              bordercolor=[("focus", ACCENT)],
              lightcolor=[("focus", ACCENT)])

    style.configure("TCheckbutton", background=BG, foreground=FG, focuscolor=BG)
    style.map("TCheckbutton", background=[("active", BG)],
              foreground=[("disabled", FG_DIM)])
    style.configure("TRadiobutton", background=BG, foreground=FG, focuscolor=BG)
    style.map("TRadiobutton", background=[("active", BG)],
              foreground=[("disabled", FG_DIM)])
    _install_indicators(root, style)

    style.configure("Treeview", background=BG_ALT, fieldbackground=BG_ALT,
                    foreground=FG, borderwidth=0, rowheight=px(26))
    style.configure("Treeview.Heading", background=BG_CARD, foreground=FG_DIM,
                    borderwidth=0, padding=(px(4), px(3)))
    style.map("Treeview", background=[("selected", "#34435c")],
              foreground=[("selected", FG)],
              fieldbackground=[("disabled", BG_ALT)])

    style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(px(6), px(6), px(6), 0))
    # 未选中标签：与页面同色的扁平暗灰；选中标签：更亮、更大、无描边 —— 明确区分
    style.configure("TNotebook.Tab", background=BG, foreground=FG_DIM,
                    padding=(px(12), px(5)), borderwidth=0,
                    lightcolor=BG, darkcolor=BG, bordercolor=BG)
    style.map("TNotebook.Tab",
              background=[("selected", BG_HOVER)],
              foreground=[("selected", FG)],
              lightcolor=[("selected", BG_HOVER)],
              darkcolor=[("selected", BG_HOVER)],
              bordercolor=[("selected", BG_HOVER)],
              padding=[("selected", (px(16), px(7)))],
              expand=[("selected", (px(1), px(1), px(1), 0))])

    style.configure("TLabelframe", background=BG, borderwidth=0)
    style.configure("TLabelframe.Label", background=BG, foreground=FG_DIM)
    style.configure("TSeparator", background=BORDER)
    style.configure("Horizontal.TScale", background=BG, troughcolor=BG_ALT,
                    bordercolor=BORDER, lightcolor=ACCENT, darkcolor=ACCENT)
    style.configure("TScrollbar", background=BG_CARD, troughcolor=BG,
                    bordercolor=BG, arrowcolor=FG_DIM, relief="flat")


def _ui_font(widget=None, size=9, weight="normal"):
    """缓存当前 Tk root 下的测量字体，避免重复创建 Font 对象。"""
    root = widget.winfo_toplevel() if widget is not None else tk._default_root
    key = (int(size), str(weight))
    if root is not None:
        cache = getattr(root, "_measure_fonts", None)
        if cache is None:
            cache = {}
            root._measure_fonts = cache
        f = cache.get(key)
        if f is not None:
            return f
        f = tkfont.Font(root=root, family=FONT, size=size, weight=weight)
        cache[key] = f
        return f
    return tkfont.Font(family=FONT, size=size, weight=weight)


def measure_text(text, widget=None, size=9, weight="normal"):
    """按界面字体精确测量文本像素宽度。"""
    try:
        return int(_ui_font(widget, size=size, weight=weight).measure(str(text or "")))
    except Exception:
        s = str(text or "")
        return px(sum(12 if ord(c) > 127 else 7 for c in s))


def btn(parent, text, command, style="Tool.TButton", min_chars=4):
    """按实际文字宽度自适应的 ttk 按钮：避免 clam 主题固定宽或粗估字符数导致的过宽与挤压。"""
    width = -int(min_chars) if min_chars and int(min_chars) > 0 else 0
    return ttk.Button(parent, text=text, command=command, style=style, width=width)


def combo_width(values, widget=None, min_w=6, max_w=38, extra=2):
    """根据下拉候选项的实际像素宽度计算合适的 ttk.Combobox width（字符单位）。"""
    items = [str(v or "") for v in (values or ())]
    if not items:
        return int(min_w)
    try:
        f = _ui_font(widget, size=9)
        zero_w = max(1, f.measure("0"))
        max_px = max(f.measure(s) for s in items)
        chars = int(math.ceil(max_px / float(zero_w))) + int(extra)
    except Exception:
        chars = max(sum(2 if ord(c) > 127 else 1 for c in s) for s in items) + int(extra)
    return max(int(min_w), min(int(max_w), chars))


def bind_wraplength(label, container=None, pad=16, min_w=120):
    """随容器宽度动态调整 Label 的 wraplength，避免不同语言长文案被裁切或超宽。"""
    target = container if container is not None else label.master
    pad_px = px(pad)
    min_px = px(min_w)
    state = {"last": 0}

    def _update(event=None):
        try:
            if not label.winfo_exists() or not target.winfo_exists():
                return
            w = event.width if (event is not None and event.widget is target) else target.winfo_width()
            if w <= 1:
                return
            new_wrap = max(min_px, w - pad_px)
            if abs(new_wrap - state["last"]) >= 4:
                state["last"] = new_wrap
                label.configure(wraplength=new_wrap)
        except tk.TclError:
            pass

    target.bind("<Configure>", _update, add="+")
    label.after_idle(_update)
    return _update


def fit_tree_columns(tree, specs):
    """批量配置 Treeview 列头与宽度，确保各语言列头文字不被截断。

    specs: [(col_id, heading_text, base_width_96dpi, anchor, stretch), ...]
    """
    for col, text, base_w, anchor, stretch in specs:
        hdr_w = measure_text(text, tree, size=9) + px(14)
        w = max(px(base_w), hdr_w)
        min_w = min(w, max(px(36), hdr_w))
        tree.heading(col, text=text)
        tree.column(col, width=w, minwidth=min_w, anchor=anchor, stretch=stretch)


class FlowFrame(ttk.Frame):
    """自动换行流式容器：按当前可用宽度将子控件排成一行或多行，不裁剪、不挤压。"""

    def __init__(self, parent, hgap=4, vgap=4):
        super().__init__(parent)
        self._hgap = px(hgap)
        self._vgap = px(vgap)
        self._items = []
        self._last_width = 0
        self._deferred_relayout = False
        self.bind("<Configure>", self._on_configure)
        self.bind("<Map>", self._on_map)

    def add(self, widget, gap_before=0):
        self._items.append((widget, px(gap_before)))
        return widget

    def clear(self):
        for w, _ in self._items:
            w.destroy()
        self._items.clear()
        self._last_width = 0

    def _run_deferred_relayout(self):
        self._deferred_relayout = False
        try:
            if self.winfo_exists() and self.winfo_width() > 1:
                self._last_width = self.winfo_width()
                self.relayout(self._last_width)
        except tk.TclError:
            pass

    def _on_map(self, _event=None):
        if not self._deferred_relayout:
            self._deferred_relayout = True
            self.after_idle(self._run_deferred_relayout)

    def _on_configure(self, event=None):
        width = event.width if event is not None else self.winfo_width()
        if width <= 1 or width == self._last_width:
            return
        self._last_width = width
        self.relayout(width)

    def relayout(self, width=None):
        if width is None:
            width = self.winfo_width()
        if width <= 1:
            width = max(self.winfo_reqwidth(), px(700))
            if not self._deferred_relayout:
                self._deferred_relayout = True
                self.after_idle(self._run_deferred_relayout)
        x = 0
        y = 0
        row_h = 0
        for w, extra_gap in self._items:
            if not w.winfo_exists():
                continue
            rw = w.winfo_reqwidth()
            rh = w.winfo_reqheight()
            step_x = (self._hgap + extra_gap) if x > 0 else 0
            if x > 0 and x + step_x + rw > width:
                x = 0
                y += row_h + self._vgap
                row_h = 0
                step_x = 0
            x += step_x
            w.place(x=x, y=y)
            x += rw
            if rh > row_h:
                row_h = rh
        total_h = y + row_h if self._items else 0
        if total_h > 0:
            self.configure(height=total_h)
