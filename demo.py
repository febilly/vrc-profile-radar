"""演示模式：不连 VRChat、不联网，用假日志事件+假资料走完整流水线，用于体验和自测。"""
import threading
import time

import i18n
from i18n import t
from llm_matcher import LLMMatcher

LOCAL_UID = "usr_11111111-1111-1111-1111-111111111111"

CANNED_PROFILES = [
    {
        "id": "usr_aaaaaaaa-1111-2222-3333-444444444444",
        "displayName": "星野くるみ",
        "bio": "VRChatで日本語を勉強中です！写真取るのが好きです📷 よろしくね",
        "bioLinks": [],
        "pronouns": "she/her",
        "tags": ["system_trust_basic"],
        "languages": ["jpn", "eng"],
        "currentAvatarThumbnailImageUrl": "",
    },
    {
        "id": "usr_bbbbbbbb-1111-2222-3333-444444444444",
        "displayName": "Jack_Miller",
        "bio": "Just chilling in VRChat. I can speak a little Japanese. 日语水平一般，欢迎来聊天",
        "bioLinks": ["https://jack-miller.example.com"],
        "pronouns": "he/him",
        "tags": ["system_trust_known"],
        "languages": ["eng", "jpn"],
        "currentAvatarThumbnailImageUrl": "",
    },
    {
        "id": "usr_cccccccc-1111-2222-3333-444444444444",
        "displayName": "Alice",
        "bio": "hi! follow me on twitter https://x.com/alice_vrc 迷路しやすい",
        "bioLinks": ["https://x.com/alice_vrc", "https://alice.example.com"],
        "pronouns": "",
        "tags": [],
        "languages": ["eng"],
        "currentAvatarThumbnailImageUrl": "",
    },
    {
        "id": "usr_dddddddd-1111-2222-3333-444444444444",
        "displayName": "Bob_Builder",
        "bio": "全职做模型的，Blender/Unity 都会，接过几次 commissions。也写点小工具，算半个开发者。平时喜欢逛世界。",
        "bioLinks": ["https://bobbooth.example.com"],
        "pronouns": "",
        "tags": ["system_trust_veteran"],
        "languages": ["zho", "cmn"],
        "currentAvatarThumbnailImageUrl": "",
    },
    {
        "id": "usr_eeeeeeee-1111-2222-3333-444444444444",
        "displayName": "Charlie",
        "bio": "普通玩家，下班上来瞎逛，偶尔蹦迪",
        "bioLinks": [],
        "pronouns": "",
        "tags": [],
        "languages": ["zho"],
        "currentAvatarThumbnailImageUrl": "",
    },
    {
        "id": "usr_ffffffff-1111-2222-3333-444444444444",
        "displayName": "Diana",
        "bio": "VRChat 摄影 / 视频剪辑，出片请私信。世界打卡爱好者。",
        "bioLinks": ["https://youtube.com/@diana_vrc"],
        "pronouns": "she/her",
        "tags": [],
        "languages": ["zho", "yue", "eng"],
        "currentAvatarThumbnailImageUrl": "",
    },
    {
        "id": "usr_77777777-1111-2222-3333-444444444444",
        "displayName": "Eve",
        "bio": "",
        "bioLinks": [],
        "pronouns": "",
        "tags": [],
        "languages": ["zxx"],
        "currentAvatarThumbnailImageUrl": "",
    },
]

EXTRA_PLUGIN_PROFILES = [
    {
        "id": "usr_88888888-1111-2222-3333-444444444444",
        "displayName": "PluginDemoUser",
        "bio": "插件演示用户，包含示例外部链接",
        "bioLinks": ["https://example.com/?r=demo_code_12345"],
        "pronouns": "",
        "tags": [],
        "currentAvatarThumbnailImageUrl": "",
    },
]


class FakeAPI:
    """代替 VRChatAPI：内存里返回假资料，模拟少量延迟。"""

    configured = True

    def __init__(self, latency=0.15, extra_profiles=None):
        self.latency = latency
        all_profiles = list(CANNED_PROFILES) + list(extra_profiles or [])
        self.by_id = {p["id"]: p for p in all_profiles}
        self.status = "join me"
        self.status_description = t("demo.init_status")

    def get_config(self):
        from languages import DEFAULT_SPOKEN_LANGUAGES
        return {"constants": {"LANGUAGE": {"SPOKEN_LANGUAGE_OPTIONS": dict(DEFAULT_SPOKEN_LANGUAGES)}}}

    def get_spoken_languages(self):
        from languages import DEFAULT_SPOKEN_LANGUAGES
        return dict(DEFAULT_SPOKEN_LANGUAGES)

    def get_me(self):
        return {
            "displayName": "DemoLocalUser",
            "id": LOCAL_UID,
            "status": self.status,
            "statusDescription": self.status_description,
        }

    def update_status(self, user_id, status=None, status_description=None):
        from vrchat_api import truncate_status_description
        if status is not None:
            self.status = str(status)
        if status_description is not None:
            self.status_description = truncate_status_description(status_description)
        return {
            "id": user_id or LOCAL_UID,
            "displayName": "DemoLocalUser",
            "status": self.status,
            "statusDescription": self.status_description,
        }

    def get_friends(self):
        """假好友列表：Alice 是 Cookie 账号（演示里即本机账号）的好友。"""
        return [{"id": "usr_cccccccc-1111-2222-3333-444444444444", "displayName": "Alice"}]

    def get_mutual_counts(self, user_id):
        """假共同好友计数（响应形状与真实 API 一致）：Charlie 10 个，其他人 2 个。"""
        return {"friends": 10 if user_id == "usr_eeeeeeee-1111-2222-3333-444444444444" else 2,
                "groups": 0}

    def get_mutual_friends(self, user_id):
        """假共同好友列表：Charlie 有 Alice 和 Bob 作为共同好友，其他人只有 Alice。"""
        alice = {"id": "usr_cccccccc-1111-2222-3333-444444444444", "displayName": "Alice"}
        bob = {"id": "usr_dddddddd-1111-2222-3333-444444444444", "displayName": "Bob"}
        if user_id == "usr_eeeeeeee-1111-2222-3333-444444444444":
            return [alice, bob]
        return [alice]

    def get_profile(self, user_id):
        time.sleep(self.latency)
        profile = self.by_id.get(user_id)
        if profile is None:
            from vrchat_api import VRChatAPIError
            err_spec = i18n.spec("api.err.not_found")
            raise VRChatAPIError(i18n.render_spec(err_spec), status=404, i18n_spec=err_spec)
        return dict(profile)


class FakeLLM(LLMMatcher):
    """只替换网络调用部分，批量/缓存逻辑与真实 LLMMatcher 完全一致。"""

    @property
    def configured(self):
        return True

    def _match_chunk_with_fallback(self, rule, chunk):
        time.sleep(0.6)
        results = {}
        for user in chunk:
            bio = user.get("bio") or ""
            hit = any(w in bio for w in ("做模型", "开发者", "摄影", "视频"))
            results[user["user_id"]] = {
                "match": hit,
                "reason": t("demo.llm_creator") if hit else t("demo.llm_normal"),
            }
        return results


def setup(matcher, config, console=False, include_plugin_demo=False):
    """把 matcher 换成假数据源并开始播事件脚本。"""
    extra = EXTRA_PLUGIN_PROFILES if include_plugin_demo else None
    matcher.api = FakeAPI(extra_profiles=extra)
    matcher.llm = FakeLLM(config, matcher.cache)
    matcher.debounce = 1.0
    matcher._local_uid = LOCAL_UID

    profiles_to_play = list(CANNED_PROFILES)
    if include_plugin_demo:
        profiles_to_play.extend(EXTRA_PLUGIN_PROFILES)

    def script():
        time.sleep(0.3)
        matcher.handle_log_event({
            "kind": "world", "location": "wrld_4432ea9b-729c-46e3-8eaf-846aa0a37fdd:67646~region(jp)",
            "world_id": "wrld_4432ea9b-729c-46e3-8eaf-846aa0a37fdd", "time": "demo",
        })
        matcher.handle_log_event({"kind": "world_name", "name": t("demo.world_name"), "time": "demo"})
        matcher.handle_log_event({"kind": "local", "name": "DemoLocalUser", "user_id": LOCAL_UID, "time": "demo"})
        for profile in profiles_to_play:
            if profile["id"] == LOCAL_UID:
                continue
            time.sleep(0.4)
            matcher.handle_log_event({
                "kind": "join", "name": profile["displayName"],
                "user_id": profile["id"], "time": "demo",
            })
        time.sleep(9)
        matcher.handle_log_event({
            "kind": "join", "name": "Diana",
            "user_id": "usr_ffffffff-1111-2222-3333-444444444444", "time": "demo",
        })
        time.sleep(6)
        matcher.handle_log_event({
            "kind": "leave", "name": "Eve",
            "user_id": "usr_77777777-1111-2222-3333-444444444444", "time": "demo",
        })

    threading.Thread(target=script, daemon=True, name="DemoScript").start()
    if console:
        print(t("demo.console_radar", count=len(profiles_to_play)))


def setup_presence(engine, osc, config=None, matcher=None, console=False, run_script=True):
    """为状态切换引擎准备演示数据源与时间线（不启动真实 OSCQuery，不改写用户 config.json）。"""
    from presence_osc import PARAM_AFK, PARAM_MUTE, PARAM_VOICE
    from presence_rules import default_reminder_rules

    fake_api = matcher.api if (matcher is not None and isinstance(matcher.api, FakeAPI)) else FakeAPI()
    engine.demo_mode = True
    engine._demo_auto_switch = True
    engine._demo_min_switch_interval = 1.0
    engine._demo_reminder_rules = default_reminder_rules()
    engine._vrc_running_fn = lambda: True
    engine.vrc_running = True
    engine.set_api(fake_api)

    # 注入初始 OSC 参数值
    osc.handle_osc_message(PARAM_MUTE, False)
    osc.handle_osc_message(PARAM_AFK, False)
    osc.handle_osc_message(PARAM_VOICE, 0.01)
    engine.step()

    if not run_script:
        return fake_api

    def presence_script():
        # 1. 等待雷达脚本放人进房并完成首轮匹配 (~4s)
        time.sleep(4.0)
        if engine._stop.is_set():
            return
        # 模拟用户开口聊天 6.5 秒 -> 触发「聊天中」切换为 ask me
        osc.speech.seed_demo_state(recent_duration=6.5, idle_seconds=0.2)
        osc.handle_osc_message(PARAM_VOICE, 0.36)
        engine.step()

        time.sleep(2.5)
        if engine._stop.is_set():
            return
        osc.handle_osc_message(PARAM_VOICE, 0.0)
        engine.step()

        # 2. 再等待 3 秒后模拟 11 分钟没开口 -> 回退 join me 并触发「长时间未开口」提醒
        time.sleep(3.0)
        if engine._stop.is_set():
            return
        osc.speech.seed_demo_state(recent_duration=0.0, idle_seconds=660.0)
        with engine._lock:
            engine.hold_until = 0.0
        engine.step()

    threading.Thread(target=presence_script, daemon=True, name="DemoPresenceScript").start()
    if console:
        print(t("demo.console_presence"))
    return fake_api
