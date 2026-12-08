"""状态切换与提醒规则定义、条件注册表、实例类型解析与占位符替换（纯逻辑，不依赖 tkinter）。"""
import hashlib
import json
import operator
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

STATUS_KEEP = "keep"
VALID_TARGET_STATUSES = ("join me", "active", "ask me", "busy", STATUS_KEEP)

STATUS_LABELS = {
    "join me": "join me（蓝 · 来找我玩）",
    "active": "active（绿 · 在线）",
    "ask me": "ask me（黄 · 询问）",
    "busy": "busy（红 · 免打扰）",
    STATUS_KEEP: "不改",
}

STATUS_SHORT_LABELS = {
    "join me": "join me (蓝)",
    "active": "active (绿)",
    "ask me": "ask me (黄)",
    "busy": "busy (红)",
    STATUS_KEEP: "不改",
}

STATUS_COLORS = {
    "join me": "#4db8ff",
    "active": "#3ba55d",
    "ask me": "#faa61a",
    "busy": "#ed4245",
}

INSTANCE_TYPES = ("public", "friends+", "friends", "invite+", "invite", "group", "未知")
INSTANCE_TYPE_LABELS = {
    "public": "Public（公开）",
    "friends+": "Friends+（好友+）",
    "friends": "Friends（仅好友）",
    "invite+": "Invite+（邀请+）",
    "invite": "Invite（仅邀请）",
    "group": "Group（群组）",
    "未知": "未知",
}

OPERATORS = {
    ">=": operator.ge,
    ">": operator.gt,
    "=": operator.eq,
    "<=": operator.le,
    "<": operator.lt,
}
OPERATOR_DISPLAY = {">=": "≥", ">": ">", "=": "=", "<=": "≤", "<": "<"}
WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def parse_instance_type(location: str) -> str:
    """从 Joining wrld_...:实例ID~... 行解析实例类型；解析不出返回 '未知'。"""
    loc = (location or "").strip()
    if not loc or "wrld_" not in loc or ":" not in loc:
        return "未知"
    _world, rest = loc.split(":", 1)
    if not rest.strip():
        return "未知"
    lower = rest.lower()
    if "~group(" in lower:
        return "group"
    if "~hidden(" in lower:
        return "friends+"
    if "~friends(" in lower:
        return "friends"
    if "~private(" in lower:
        if "~canrequestinvite" in lower:
            return "invite+"
        return "invite"
    return "public"


def classify_instance_privacy(location: str) -> Optional[str]:
    """将实例归类为 'public'（仅 Public 与 Group Public）或 'private'（其余所有实例）。

    无法解析有效实例位置时返回 None。
    """
    loc = (location or "").strip()
    if not loc or "wrld_" not in loc or ":" not in loc:
        return None
    _world, rest = loc.split(":", 1)
    if not rest.strip():
        return None
    lower = rest.lower()
    if "~group(" in lower:
        if "~groupaccesstype(public)" in lower:
            return "public"
        return "private"
    if (
        "~hidden(" in lower
        or "~friends(" in lower
        or "~private(" in lower
        or "~canrequestinvite" in lower
    ):
        return "private"
    return "public"


def compare_num(op_str: str, actual: float, target: float) -> bool:
    fn = OPERATORS.get(op_str, operator.ge)
    try:
        return bool(fn(float(actual), float(target)))
    except (TypeError, ValueError):
        return False


def _parse_hhmm(text: str) -> Optional[int]:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(text or ""))
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh * 60 + mm
    return None


@dataclass
class EvaluationContext:
    """单次规则评估上下文（纯数据快照）。"""
    idle_seconds: float = 0.0
    recent_speech_fn: Optional[Callable[[float], float]] = None
    voice_received: bool = False
    afk: Optional[bool] = None
    mute_self: Optional[bool] = None
    osc_online: bool = False
    players_count: int = 0
    instance_type: str = "未知"
    world_name: str = ""
    in_room: bool = False
    room_duration_minutes: float = 0.0
    friends_in_room: int = 0
    room_user_ids: set = field(default_factory=set)
    room_user_names: dict = field(default_factory=dict)
    radar_matched_total: int = 0
    radar_matched_by_rule: dict = field(default_factory=dict)
    radar_matched_names: list = field(default_factory=list)
    local_hour: int = 0
    local_minute: int = 0
    local_weekday: int = 0  # 0=周一 .. 6=周日

    def recent_speech_seconds(self, minutes: float) -> float:
        if callable(self.recent_speech_fn):
            try:
                return float(self.recent_speech_fn(minutes))
            except Exception:
                return 0.0
        return 0.0

    @property
    def local_time_str(self) -> str:
        return "%02d:%02d" % (self.local_hour, self.local_minute)


# =====================================================================
# 条件注册表（支持未来扩展新条件类型）
# =====================================================================

CONDITION_REGISTRY: Dict[str, dict] = {}


def register_condition(cond_type: str, label: str, category: str, defaults: dict,
                       evaluator: Callable[[dict, EvaluationContext], Tuple[bool, str]],
                       summarizer: Callable[[dict, Optional[List[dict]]], str]):
    CONDITION_REGISTRY[cond_type] = {
        "type": cond_type,
        "label": label,
        "category": category,
        "defaults": dict(defaults),
        "evaluator": evaluator,
        "summarizer": summarizer,
    }


def get_condition_spec(cond_type: str) -> Optional[dict]:
    return CONDITION_REGISTRY.get(cond_type)


def list_condition_specs() -> List[dict]:
    return list(CONDITION_REGISTRY.values())


def new_condition(cond_type: str) -> dict:
    spec = get_condition_spec(cond_type)
    if not spec:
        return {"type": cond_type}
    out = {"type": cond_type}
    for k, v in spec["defaults"].items():
        out[k] = json.loads(json.dumps(v))
    return out


def evaluate_condition(cond: dict, ctx: EvaluationContext) -> Tuple[bool, str]:
    ctype = (cond or {}).get("type", "")
    spec = get_condition_spec(ctype)
    if not spec:
        return False, "未知条件(%s)" % ctype
    try:
        return spec["evaluator"](cond, ctx)
    except Exception as exc:
        return False, "评估异常: %s" % exc


def summarize_condition(cond: dict, radar_rules: Optional[List[dict]] = None) -> str:
    ctype = (cond or {}).get("type", "")
    spec = get_condition_spec(ctype)
    if not spec:
        return "未知条件(%s)" % ctype
    try:
        return spec["summarizer"](cond, radar_rules)
    except Exception:
        return spec["label"]


# ---- 14 种条件实现 ----

def _eval_speech_idle(cond, ctx: EvaluationContext):
    if not getattr(ctx, "voice_received", False):
        return False, "未收到 Voice"
    op = cond.get("operator", ">=")
    try:
        target_min = float(cond.get("minutes", 10))
    except (TypeError, ValueError):
        target_min = 10.0
    actual_min = max(0.0, ctx.idle_seconds) / 60.0
    return compare_num(op, actual_min, target_min), "%.1f 分钟" % actual_min


def _sum_speech_idle(cond, _radar=None):
    op = OPERATOR_DISPLAY.get(cond.get("operator", ">="), "≥")
    return "距上次开口 %s %s 分钟" % (op, cond.get("minutes", 10))


def _eval_speech_recent(cond, ctx: EvaluationContext):
    if not getattr(ctx, "voice_received", False):
        return False, "未收到 Voice"
    try:
        minutes = float(cond.get("minutes", 3))
    except (TypeError, ValueError):
        minutes = 3.0
    op = cond.get("operator", ">=")
    try:
        target_sec = float(cond.get("seconds", 5))
    except (TypeError, ValueError):
        target_sec = 5.0
    actual_sec = max(0.0, ctx.recent_speech_seconds(minutes))
    return compare_num(op, actual_sec, target_sec), "%.1f 秒" % actual_sec


def _sum_speech_recent(cond, _radar=None):
    op = OPERATOR_DISPLAY.get(cond.get("operator", ">="), "≥")
    return "最近 %s 分钟说话 %s %s 秒" % (cond.get("minutes", 3), op, cond.get("seconds", 5))


def _eval_afk(cond, ctx: EvaluationContext):
    expected = bool(cond.get("value", True))
    if ctx.afk is None:
        actual = False
        disp = "未收到(视为否)"
    else:
        actual = bool(ctx.afk)
        disp = "是" if actual else "否"
    return actual is expected, disp


def _sum_afk(cond, _radar=None):
    return "AFK 是" if bool(cond.get("value", True)) else "AFK 否"


def _eval_mute_self(cond, ctx: EvaluationContext):
    expected = bool(cond.get("value", False))
    if ctx.mute_self is None:
        actual = False
        disp = "未收到(视为否)"
    else:
        actual = bool(ctx.mute_self)
        disp = "是" if actual else "否"
    return actual is expected, disp


def _sum_mute_self(cond, _radar=None):
    return "闭麦 是" if bool(cond.get("value", False)) else "闭麦 否"


def _eval_osc_online(cond, ctx: EvaluationContext):
    expected = bool(cond.get("value", True))
    actual = bool(ctx.osc_online)
    return actual is expected, "在线" if actual else "离线"


def _sum_osc_online(cond, _radar=None):
    return "OSC 在线" if bool(cond.get("value", True)) else "OSC 离线"


def _eval_players_count(cond, ctx: EvaluationContext):
    op = cond.get("operator", ">=")
    try:
        target = int(cond.get("value", 2))
    except (TypeError, ValueError):
        target = 2
    return compare_num(op, ctx.players_count, target), "%d 人" % ctx.players_count


def _sum_players_count(cond, _radar=None):
    op = OPERATOR_DISPLAY.get(cond.get("operator", ">="), "≥")
    return "房间人数 %s %s" % (op, cond.get("value", 2))


def _eval_instance_type(cond, ctx: EvaluationContext):
    expected = str(cond.get("value", "public"))
    actual = ctx.instance_type or "未知"
    return actual == expected, INSTANCE_TYPE_LABELS.get(actual, actual)


def _sum_instance_type(cond, _radar=None):
    val = str(cond.get("value", "public"))
    return "实例类型 = %s" % val


def _eval_world_name_contains(cond, ctx: EvaluationContext):
    kw = str(cond.get("keyword", "")).strip()
    world = ctx.world_name or ""
    disp = world if world else "(未知世界)"
    if not kw:
        return False, disp
    return kw.casefold() in world.casefold(), disp


def _sum_world_name_contains(cond, _radar=None):
    kw = str(cond.get("keyword", "")).strip() or "(空)"
    return "世界名含「%s」" % kw


def _eval_room_duration(cond, ctx: EvaluationContext):
    op = cond.get("operator", ">=")
    try:
        target_min = float(cond.get("minutes", 5))
    except (TypeError, ValueError):
        target_min = 5.0
    if not ctx.in_room:
        return False, "未在房间"
    actual = max(0.0, ctx.room_duration_minutes)
    return compare_num(op, actual, target_min), "%.1f 分钟" % actual


def _sum_room_duration(cond, _radar=None):
    op = OPERATOR_DISPLAY.get(cond.get("operator", ">="), "≥")
    return "在房间时长 %s %s 分钟" % (op, cond.get("minutes", 5))


def _eval_friends_in_room(cond, ctx: EvaluationContext):
    op = cond.get("operator", ">=")
    try:
        target = int(cond.get("value", 1))
    except (TypeError, ValueError):
        target = 1
    return compare_num(op, ctx.friends_in_room, target), "%d 位好友" % ctx.friends_in_room


def _sum_friends_in_room(cond, _radar=None):
    op = OPERATOR_DISPLAY.get(cond.get("operator", ">="), "≥")
    return "房间好友数 %s %s" % (op, cond.get("value", 1))


def _eval_specific_users_in_room(cond, ctx: EvaluationContext):
    users = cond.get("users") or []
    target_ids = [u.get("user_id") for u in users if isinstance(u, dict) and u.get("user_id")]
    if not target_ids:
        return False, "未指定人"
    present = []
    for u in users:
        uid = u.get("user_id") if isinstance(u, dict) else None
        if uid and uid in ctx.room_user_ids:
            present.append(ctx.room_user_names.get(uid) or u.get("name") or uid)
    mode = cond.get("mode", "any")
    matched = (len(present) == len(target_ids)) if mode == "all" else (len(present) > 0)
    disp = ("在场: " + "、".join(present[:3])) if present else "无人在场"
    return matched, disp


def _sum_specific_users_in_room(cond, _radar=None):
    users = cond.get("users") or []
    mode_txt = "全部" if cond.get("mode") == "all" else "任一"
    return "指定玩家在场(%s, %d人)" % (mode_txt, len(users))


def _eval_radar_matches_count(cond, ctx: EvaluationContext):
    rule_id = str(cond.get("rule_id") or "")
    op = cond.get("operator", ">=")
    try:
        target = int(cond.get("value", 1))
    except (TypeError, ValueError):
        target = 1
    if not rule_id or rule_id == "*":
        actual = int(ctx.radar_matched_total)
    else:
        actual = int(ctx.radar_matched_by_rule.get(rule_id, 0))
    return compare_num(op, actual, target), "%d 人" % actual


def _sum_radar_matches_count(cond, radar_rules=None):
    op = OPERATOR_DISPLAY.get(cond.get("operator", ">="), "≥")
    rid = str(cond.get("rule_id") or "")
    rname = "任一雷达规则"
    if rid and rid != "*":
        rname = rid
        for r in (radar_rules or []):
            if isinstance(r, dict) and r.get("id") == rid:
                rname = r.get("name") or rid
                break
    return "命中「%s」人数 %s %s" % (rname, op, cond.get("value", 1))


def _eval_time_range(cond, ctx: EvaluationContext):
    start_m = _parse_hhmm(cond.get("start", "22:00"))
    end_m = _parse_hhmm(cond.get("end", "06:00"))
    cur_m = int(ctx.local_hour) * 60 + int(ctx.local_minute)
    disp = ctx.local_time_str
    if start_m is None or end_m is None:
        return False, disp + "（时间格式无效）"
    if start_m == end_m:
        matched = True
    elif start_m < end_m:
        matched = start_m <= cur_m < end_m
    else:
        # 跨午夜，例如 22:00 ~ 06:00
        matched = (cur_m >= start_m) or (cur_m < end_m)
    return matched, disp


def _sum_time_range(cond, _radar=None):
    return "时间段 %s~%s" % (cond.get("start", "22:00"), cond.get("end", "06:00"))


def _eval_weekdays(cond, ctx: EvaluationContext):
    days = cond.get("days")
    if not isinstance(days, list):
        days = []
    days_set = {int(d) for d in days if isinstance(d, int) or (isinstance(d, str) and d.isdigit())}
    cur_day = int(ctx.local_weekday) % 7
    return cur_day in days_set, WEEKDAY_NAMES[cur_day]


def _sum_weekdays(cond, _radar=None):
    days = cond.get("days") or []
    names = [WEEKDAY_NAMES[d].replace("周", "") for d in sorted(set(days)) if isinstance(d, int) and 0 <= d <= 6]
    return "星期：" + ("/".join(names) if names else "未选")


register_condition(
    "speech_idle", "距上次开口时长", "说话",
    {"operator": ">=", "minutes": 10},
    _eval_speech_idle, _sum_speech_idle,
)
register_condition(
    "speech_recent", "最近 N 分钟累计说话", "说话",
    {"minutes": 3, "operator": ">=", "seconds": 5},
    _eval_speech_recent, _sum_speech_recent,
)
register_condition(
    "afk", "AFK 状态", "游戏",
    {"value": True},
    _eval_afk, _sum_afk,
)
register_condition(
    "mute_self", "游戏内闭麦", "游戏",
    {"value": False},
    _eval_mute_self, _sum_mute_self,
)
register_condition(
    "osc_online", "OSC 在线", "游戏",
    {"value": True},
    _eval_osc_online, _sum_osc_online,
)
register_condition(
    "players_count", "房间人数", "房间",
    {"operator": ">=", "value": 2},
    _eval_players_count, _sum_players_count,
)
register_condition(
    "instance_type", "实例类型", "房间",
    {"value": "public"},
    _eval_instance_type, _sum_instance_type,
)
register_condition(
    "world_name_contains", "世界名包含关键词", "房间",
    {"keyword": ""},
    _eval_world_name_contains, _sum_world_name_contains,
)
register_condition(
    "room_duration", "进入当前房间时长", "房间",
    {"operator": ">=", "minutes": 5},
    _eval_room_duration, _sum_room_duration,
)
register_condition(
    "friends_in_room", "房间里好友数", "好友",
    {"operator": ">=", "value": 1},
    _eval_friends_in_room, _sum_friends_in_room,
)
register_condition(
    "specific_users_in_room", "房间里有指定的人", "好友",
    {"users": [], "mode": "any"},
    _eval_specific_users_in_room, _sum_specific_users_in_room,
)
register_condition(
    "radar_matches_count", "雷达命中人数", "雷达联动",
    {"rule_id": "", "operator": ">=", "value": 1},
    _eval_radar_matches_count, _sum_radar_matches_count,
)
register_condition(
    "time_range", "时间段", "时间",
    {"start": "22:00", "end": "06:00"},
    _eval_time_range, _sum_time_range,
)
register_condition(
    "weekdays", "星期几", "时间",
    {"days": [0, 1, 2, 3, 4, 5, 6]},
    _eval_weekdays, _sum_weekdays,
)


# =====================================================================
# 占位符替换与默认规则
# =====================================================================

def format_presence_text(template: str, ctx: EvaluationContext, rule_name: str = "",
                         append_radar: bool = False) -> str:
    """替换状态文字/悬浮窗文字/提醒文字中的占位符。

    支持: {idle_min}, {players}, {friends}, {rule}, {radar_matches}
    """
    text = str(template or "")
    idle_min = str(int(max(0.0, ctx.idle_seconds) // 60))
    radar_names = [str(n) for n in (ctx.radar_matched_names or []) if n][:3]
    radar_str = "、".join(radar_names)

    had_radar_ph = "{radar_matches}" in text
    text = text.replace("{idle_min}", idle_min)
    text = text.replace("{players}", str(int(ctx.players_count)))
    text = text.replace("{friends}", str(int(ctx.friends_in_room)))
    text = text.replace("{rule}", str(rule_name or ""))
    text = text.replace("{radar_matches}", radar_str)

    if append_radar and radar_str and not had_radar_ph:
        text += " · 房间里有 %s 符合规则" % radar_str
    return text


def default_status_rules() -> List[dict]:
    return [
        {
            "id": "status-afk",
            "name": "AFK",
            "enabled": True,
            "conditions": [{"type": "afk", "value": True}],
            "status": STATUS_KEEP,
            "status_text": "",
            "overlay_text": "AFK",
            "hold_seconds": 0,
            "is_fallback": False,
        },
        {
            "id": "status-chatting",
            "name": "聊天中",
            "enabled": True,
            "conditions": [{"type": "speech_recent", "minutes": 3, "operator": ">=", "seconds": 5}],
            "status": "ask me",
            "status_text": "聊天中",
            "overlay_text": "聊天中",
            "hold_seconds": 60,
            "is_fallback": False,
        },
        {
            "id": "status-fallback",
            "name": "兜底（闲着）",
            "enabled": True,
            "conditions": [],
            "status": "join me",
            "status_text": "闲着，来找我玩",
            "overlay_text": "闲着 · {idle_min} 分钟没开口",
            "hold_seconds": 0,
            "is_fallback": True,
        },
    ]


def default_reminder_rules() -> List[dict]:
    return [
        {
            "id": "remind-idle-talk",
            "name": "长时间未开口",
            "enabled": True,
            "conditions": [
                {"type": "speech_idle", "operator": ">=", "minutes": 10},
                {"type": "afk", "value": False},
                {"type": "players_count", "operator": ">=", "value": 2},
            ],
            "text": "{idle_min} 分钟没开口了",
            "append_radar_matches": False,
            "play_sound": False,
            "cooldown_minutes": 10,
        },
        {
            "id": "remind-alone",
            "name": "单人实例提醒",
            "enabled": True,
            "conditions": [
                {"type": "players_count", "operator": "<=", "value": 1},
                {"type": "room_duration", "operator": ">=", "minutes": 5},
            ],
            "text": "这里只有你，考虑换个实例",
            "append_radar_matches": False,
            "play_sound": False,
            "cooldown_minutes": 15,
        },
    ]


def new_presence_rule_id(prefix="prule") -> str:
    return "%s-%s" % (prefix, uuid.uuid4().hex[:8])


def normalize_status_rule(raw: dict) -> dict:
    d = dict(raw or {})
    is_fb = bool(d.get("is_fallback", False))
    status = str(d.get("status", "join me"))
    if status not in VALID_TARGET_STATUSES:
        status = "join me"
    try:
        hold = max(0, int(d.get("hold_seconds", 0)))
    except (TypeError, ValueError):
        hold = 0
    conds = [] if is_fb else [dict(c) for c in (d.get("conditions") or []) if isinstance(c, dict) and c.get("type")]
    return {
        "id": str(d.get("id") or new_presence_rule_id("srule")),
        "name": str(d.get("name") or ("兜底" if is_fb else "未命名状态规则")),
        "enabled": True if is_fb else bool(d.get("enabled", True)),
        "conditions": conds,
        "status": status,
        "status_text": str(d.get("status_text") or ""),
        "overlay_text": str(d.get("overlay_text") or ""),
        "hold_seconds": hold,
        "is_fallback": is_fb,
    }


def normalize_status_rules(rules: Optional[List[dict]]) -> List[dict]:
    if not isinstance(rules, list) or not rules:
        return default_status_rules()
    normal = []
    fallbacks = []
    for item in rules:
        if not isinstance(item, dict):
            continue
        nr = normalize_status_rule(item)
        if nr["is_fallback"]:
            fallbacks.append(nr)
        else:
            normal.append(nr)
    if not fallbacks:
        fb = default_status_rules()[-1]
    else:
        fb = fallbacks[0]
        fb["conditions"] = []
        fb["is_fallback"] = True
        fb["enabled"] = True
    return normal + [fb]


def normalize_reminder_rule(raw: dict) -> dict:
    d = dict(raw or {})
    try:
        cooldown = max(0.0, float(d.get("cooldown_minutes", 10)))
    except (TypeError, ValueError):
        cooldown = 10.0
    conds = [dict(c) for c in (d.get("conditions") or []) if isinstance(c, dict) and c.get("type")]
    return {
        "id": str(d.get("id") or new_presence_rule_id("rrule")),
        "name": str(d.get("name") or "未命名提醒规则"),
        "enabled": bool(d.get("enabled", True)),
        "conditions": conds,
        "text": str(d.get("text") or ""),
        "append_radar_matches": bool(d.get("append_radar_matches", False)),
        "play_sound": bool(d.get("play_sound", False)),
        "cooldown_minutes": cooldown,
    }


def normalize_reminder_rules(rules: Optional[List[dict]]) -> List[dict]:
    if not isinstance(rules, list):
        return default_reminder_rules()
    return [normalize_reminder_rule(item) for item in rules if isinstance(item, dict)]


def rules_require_friends(status_rules: List[dict], reminder_rules: List[dict]) -> bool:
    """只要任一启用的状态规则或提醒规则包含好友数条件，就返回 True。"""
    for r in list(status_rules or []) + list(reminder_rules or []):
        if not isinstance(r, dict) or not r.get("enabled", True):
            continue
        for c in (r.get("conditions") or []):
            if isinstance(c, dict) and c.get("type") == "friends_in_room":
                return True
    return False


def status_rule_signature(rule: dict) -> str:
    nr = normalize_status_rule(rule)
    return json.dumps({
        "name": nr["name"],
        "conditions": nr["conditions"],
        "status": nr["status"],
        "status_text": nr["status_text"],
        "overlay_text": nr["overlay_text"],
        "hold_seconds": nr["hold_seconds"],
        "is_fallback": nr["is_fallback"],
    }, ensure_ascii=False, sort_keys=True)


def reminder_rule_signature(rule: dict) -> str:
    nr = normalize_reminder_rule(rule)
    return json.dumps({
        "name": nr["name"],
        "conditions": nr["conditions"],
        "text": nr["text"],
        "append_radar_matches": nr["append_radar_matches"],
        "play_sound": nr["play_sound"],
        "cooldown_minutes": nr["cooldown_minutes"],
    }, ensure_ascii=False, sort_keys=True)


def presence_rules_payload(status_rules: List[dict], reminder_rules: List[dict]) -> dict:
    s_list = [normalize_status_rule(r) for r in (status_rules or [])]
    r_list = [normalize_reminder_rule(r) for r in (reminder_rules or [])]
    return {
        "app": "vrc-social-assistant",
        "kind": "presence_rules",
        "version": 1,
        "status_rules": s_list,
        "reminder_rules": r_list,
    }


def status_rules_payload(status_rules: List[dict]) -> dict:
    return {
        "app": "vrc-social-assistant",
        "kind": "presence_rules",
        "version": 1,
        "status_rules": [normalize_status_rule(r) for r in (status_rules or [])],
    }


def reminder_rules_payload(reminder_rules: List[dict]) -> dict:
    return {
        "app": "vrc-social-assistant",
        "kind": "presence_rules",
        "version": 1,
        "reminder_rules": [normalize_reminder_rule(r) for r in (reminder_rules or [])],
    }


def load_presence_rules_payload(data: Any) -> Tuple[List[dict], List[dict], int]:
    """解析导入的状态切换规则文件。返回 (status_rules, reminder_rules, skipped_count)。"""
    if not isinstance(data, dict):
        return [], [], 0
    raw_s = data.get("status_rules")
    raw_r = data.get("reminder_rules")
    if raw_s is None and raw_r is None:
        return [], [], 0
    s_out, r_out, skipped = [], [], 0
    for item in (raw_s or []):
        if not isinstance(item, dict) or not item.get("name"):
            skipped += 1
            continue
        nr = normalize_status_rule(item)
        if not nr["is_fallback"] and not nr["conditions"]:
            skipped += 1
            continue
        s_out.append(nr)
    for item in (raw_r or []):
        if not isinstance(item, dict) or not item.get("name") or not item.get("text"):
            skipped += 1
            continue
        nr = normalize_reminder_rule(item)
        if not nr["conditions"]:
            skipped += 1
            continue
        r_out.append(nr)
    return s_out, r_out, skipped
