"""多语言国际化（i18n）支持：English / 中文 / 日本語 / 한국어。

- 顺序固定为：English (en) -> 中文 (zh) -> 日本語 (ja) -> 한국어 (ko)
- 首次启动（用户未手动指定语言时）自动检测系统语言；不支持的语言回退为 English (en)
- 翻译词条存放在 locales/<lang>.json，由 Git pre-commit 钩子强制校验四语完整性与占位符一致性
"""
import json
import locale
import os
import sys
import threading

SUPPORTED_LANGUAGES = (
    ("en", "English"),
    ("zh", "中文"),
    ("ja", "日本語"),
    ("ko", "한국어"),
)
LANGUAGE_CODES = tuple(code for code, _ in SUPPORTED_LANGUAGES)
LANGUAGE_NAMES = dict(SUPPORTED_LANGUAGES)
LANGUAGE_CODE_BY_NAME = {name: code for code, name in SUPPORTED_LANGUAGES}
DEFAULT_LANGUAGE = "en"

_BASE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
_LOCALES_DIR = os.path.join(_BASE_DIR, "locales")
_LOCK = threading.RLock()
_CACHE = {}
_CURRENT_LANG = DEFAULT_LANGUAGE


def normalize_language(raw):
    """将输入值归一化为受支持的语言代码（'en'/'zh'/'ja'/'ko'），无法识别返回 ''。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    if s in LANGUAGE_CODE_BY_NAME:
        return LANGUAGE_CODE_BY_NAME[s]
    low = s.lower().replace("_", "-")
    if low in LANGUAGE_NAMES:
        return low
    primary = low.split("-", 1)[0]
    if primary in ("zh", "chs", "cht", "chinese"):
        return "zh"
    if primary in ("ja", "jp", "jpn", "japanese"):
        return "ja"
    if primary in ("ko", "kr", "kor", "korean"):
        return "ko"
    if primary in ("en", "eng", "english"):
        return "en"
    return ""


def map_locale_to_language(locale_str):
    """将系统 locale 字符串（如 'zh_CN' / 'ja-JP' / 'fr_FR'）映射到受支持语言，未匹配回退 'en'。"""
    code = normalize_language(locale_str)
    return code if code else DEFAULT_LANGUAGE


def detect_system_language():
    """自动检测当前操作系统 UI 语言；若不在支持列表中则返回默认语言 English ('en')。"""
    # Windows 优先读取当前用户 UI 语言（比 locale.getlocale 更准确反映系统显示语言）
    if sys.platform == "win32":
        try:
            import ctypes
            lcid = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            primary = lcid & 0x03FF
            lcid_map = {
                0x04: "zh",  # Chinese
                0x11: "ja",  # Japanese
                0x12: "ko",  # Korean
                0x09: "en",  # English
            }
            if primary in lcid_map:
                return lcid_map[primary]
            return DEFAULT_LANGUAGE
        except Exception:
            pass

    for env_key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        val = os.environ.get(env_key)
        if val:
            code = normalize_language(val.split(".", 1)[0])
            if code:
                return code

    try:
        loc = locale.getlocale()[0]
        if loc:
            return map_locale_to_language(loc)
    except Exception:
        pass
    return DEFAULT_LANGUAGE


def resolve_startup_language(saved_lang=""):
    """解析启动语言：若用户手动设置过则优先使用，否则按系统语言自动选择，未匹配回退英语。"""
    code = normalize_language(saved_lang)
    if code:
        return code
    return detect_system_language()


def _load_catalog(lang):
    code = normalize_language(lang) or DEFAULT_LANGUAGE
    with _LOCK:
        if code in _CACHE:
            return _CACHE[code]
    path = os.path.join(_LOCALES_DIR, "%s.json" % code)
    data = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
            if isinstance(raw, dict):
                data = {str(k): str(v) for k, v in raw.items()}
    except (OSError, ValueError):
        data = {}
    with _LOCK:
        _CACHE[code] = data
    return data


def get_language():
    with _LOCK:
        return _CURRENT_LANG


def set_language(lang):
    """切换当前运行语言（返回实际生效的语言代码）。"""
    code = normalize_language(lang) or DEFAULT_LANGUAGE
    with _LOCK:
        global _CURRENT_LANG
        _CURRENT_LANG = code
    return code


def t(key, lang=None, **kwargs):
    """按 key 取当前语言（或指定 lang）的本地化文案，缺失时回退英语，再回退 key 本身。"""
    target_lang = normalize_language(lang) if lang else get_language()
    catalog = _load_catalog(target_lang)
    text = catalog.get(key)
    if text is None and target_lang != DEFAULT_LANGUAGE:
        text = _load_catalog(DEFAULT_LANGUAGE).get(key)
    if text is None:
        text = key
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text


def list_sep(lang=None):
    """各语言的并列项分隔符。"""
    return t("common.list_sep", lang=lang)


def spec(key, **kwargs):
    """构造可延迟/重新渲染的本地化消息规格，供语言切换时动态重渲染。"""
    return {"_i18n_key": str(key), "kwargs": kwargs}


def is_spec(obj):
    """判断对象是否为 spec() 构造的本地化消息规格。"""
    return isinstance(obj, dict) and isinstance(obj.get("_i18n_key"), str)


def resolve_i18n_map(mapping, fallback="", lang=None):
    """从 {lang_code: text} 字典中按当前语言取文本，缺失时回退英语与 fallback。"""
    if not isinstance(mapping, dict):
        return str(fallback or "")
    target_lang = normalize_language(lang) if lang else get_language()
    val = mapping.get(target_lang)
    if val:
        return str(val)
    val = mapping.get(DEFAULT_LANGUAGE)
    if val:
        return str(val)
    return str(fallback or "")


def render_spec(obj, lang=None):
    """将 spec（含嵌套 spec 或带 i18n_spec 的异常）按当前语言或指定 lang 渲染为字符串。"""
    if obj is None:
        return ""
    if not is_spec(obj):
        if hasattr(obj, "i18n_spec") and is_spec(getattr(obj, "i18n_spec", None)):
            return render_spec(obj.i18n_spec, lang=lang)
        return str(obj)
    raw_kwargs = obj.get("kwargs") or {}
    resolved = {}
    for k, v in raw_kwargs.items():
        if is_spec(v):
            resolved[k] = render_spec(v, lang=lang)
        elif hasattr(v, "i18n_spec") and is_spec(getattr(v, "i18n_spec", None)):
            resolved[k] = render_spec(v.i18n_spec, lang=lang)
        else:
            resolved[k] = v
    return t(obj["_i18n_key"], lang=lang, **resolved)
