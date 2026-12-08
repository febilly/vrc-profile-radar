"""VRChat 个人资料语言定义与 API 获取。

VRChat 官方公开接口 `GET https://api.vrchat.cloud/api/1/config`（无需 Cookie）
会在 `constants.LANGUAGE.SPOKEN_LANGUAGE_OPTIONS` 返回所有支持的语言代码（ISO 639-3）
与展示名称的映射；玩家资料（`/profile/{userId}` 的 `languages` 字段，以及 `/users/{userId}`
的 `tags` 中的 `language_xxx` 标签）均以这些 3 字母代码标识。

本模块内置一份完整的默认语言表作为离线兜底，并在联网时可从 `/config` 动态同步最新列表。
"""
import threading

import requests

import i18n

# 默认内置语言表（同步自 GET https://api.vrchat.cloud/api/1/config -> constants.LANGUAGE.SPOKEN_LANGUAGE_OPTIONS）
DEFAULT_SPOKEN_LANGUAGES = {
    "afr": "Afrikaans",
    "ara": "العربية",
    "ase": "American Sign Language",
    "asf": "Auslan (Australian Sign Language)",
    "ben": "বাংলা",
    "bfi": "British Sign Language",
    "bul": "български",
    "ces": "Čeština",
    "cmn": "官话",
    "cym": "Cymraeg",
    "dan": "Dansk",
    "deu": "Deutsch",
    "dse": "Nederlandse Gebarentaal",
    "ell": "Ελληνικά",
    "eng": "English",
    "epo": "Esperanto",
    "est": "eesti",
    "fil": "Filipino",
    "fin": "Suomi",
    "fra": "Français",
    "fsl": "langue des signes française",
    "gla": "Gàidhlig",
    "gle": "Gaeilge",
    "gsg": "Deutsche Gebärdensprache",
    "heb": "עברית",
    "hin": "हिन्दी",
    "hmn": "Hmoob",
    "hrv": "hrvatski",
    "hun": "Magyar",
    "hye": "հայերեն",
    "ind": "Bahasa Indonesia",
    "isl": "íslenska",
    "ita": "Italiano",
    "jpn": "日本語",
    "jsl": "日本手話",
    "kor": "한국어",
    "kvk": "한국 수화 언어",
    "lav": "Latviešu",
    "lit": "lietuvių",
    "ltz": "Lëtzebuergesch",
    "mar": "मराठी",
    "mkd": "македонски",
    "mlt": "Malti",
    "mri": "Māori",
    "msa": "Bahasa Melayu",
    "nld": "Nederlands",
    "nor": "Norsk",
    "nzs": "New Zealand Sign Language",
    "pol": "Polski",
    "por": "Português",
    "ron": "Română",
    "rus": "Русский",
    "sco": "Scots",
    "slk": "slovenčina",
    "slv": "slovenščina",
    "spa": "Español",
    "swe": "Svenska",
    "tel": "తెలుగు",
    "tha": "ภาษาไทย",
    "tok": "toki pona",
    "tur": "Türkçe",
    "tws": "潮州話",
    "ukr": "украї́нська",
    "vie": "Tiếng Việt",
    "wuu": "吳語",
    "yue": "廣東話",
    "zho": "中文",
    "zxx": "No linguistic content",
}

# 中文辅助说明（仅用于界面展示提示与中文搜索，不影响匹配逻辑）
LANGUAGE_ZH_HINTS = {
    "afr": "南非荷兰语",
    "ara": "阿拉伯语",
    "ase": "美国手语 (ASL)",
    "asf": "澳大利亚手语 (Auslan)",
    "ben": "孟加拉语",
    "bfi": "英国手语 (BSL)",
    "bul": "保加利亚语",
    "ces": "捷克语",
    "cmn": "普通话 / 官话",
    "cym": "威尔士语",
    "dan": "丹麦语",
    "deu": "德语",
    "dse": "荷兰手语",
    "ell": "希腊语",
    "eng": "英语",
    "epo": "世界语",
    "est": "爱沙尼亚语",
    "fil": "菲律宾语",
    "fin": "芬兰语",
    "fra": "法语",
    "fsl": "法国手语",
    "gla": "苏格兰盖尔语",
    "gle": "爱尔兰语",
    "gsg": "德国手语",
    "heb": "希伯来语",
    "hin": "印地语",
    "hmn": "苗语",
    "hrv": "克罗地亚语",
    "hun": "匈牙利语",
    "hye": "亚美尼亚语",
    "ind": "印度尼西亚语",
    "isl": "冰岛语",
    "ita": "意大利语",
    "jpn": "日语",
    "jsl": "日本手语",
    "kor": "韩语",
    "kvk": "韩国手语",
    "lav": "拉脱维亚语",
    "lit": "立陶宛语",
    "ltz": "卢森堡语",
    "mar": "马拉地语",
    "mkd": "马其顿语",
    "mlt": "马耳他语",
    "mri": "毛利语",
    "msa": "马来语",
    "nld": "荷兰语",
    "nor": "挪威语",
    "nzs": "新西兰手语",
    "pol": "波兰语",
    "por": "葡萄牙语",
    "ron": "罗马尼亚语",
    "rus": "俄语",
    "sco": "苏格兰语",
    "slk": "斯洛伐克语",
    "slv": "斯洛文尼亚语",
    "spa": "西班牙语",
    "swe": "瑞典语",
    "tel": "泰卢固语",
    "tha": "泰语",
    "tok": "道本语",
    "tur": "土耳其语",
    "tws": "潮州话",
    "ukr": "乌克兰语",
    "vie": "越南语",
    "wuu": "吴语",
    "yue": "粤语 / 广东话",
    "zho": "中文",
    "zxx": "无语言内容",
}

# 英文辅助说明（供非中文界面展示提示与多语搜索）
LANGUAGE_EN_HINTS = {
    "afr": "Afrikaans",
    "ara": "Arabic",
    "ase": "American Sign Language",
    "asf": "Auslan",
    "ben": "Bengali",
    "bfi": "British Sign Language",
    "bul": "Bulgarian",
    "ces": "Czech",
    "cmn": "Mandarin Chinese",
    "cym": "Welsh",
    "dan": "Danish",
    "deu": "German",
    "dse": "Dutch Sign Language",
    "ell": "Greek",
    "eng": "English",
    "epo": "Esperanto",
    "est": "Estonian",
    "fil": "Filipino",
    "fin": "Finnish",
    "fra": "French",
    "fsl": "French Sign Language",
    "gla": "Scottish Gaelic",
    "gle": "Irish",
    "gsg": "German Sign Language",
    "heb": "Hebrew",
    "hin": "Hindi",
    "hmn": "Hmong",
    "hrv": "Croatian",
    "hun": "Hungarian",
    "hye": "Armenian",
    "ind": "Indonesian",
    "isl": "Icelandic",
    "ita": "Italian",
    "jpn": "Japanese",
    "jsl": "Japanese Sign Language",
    "kor": "Korean",
    "kvk": "Korean Sign Language",
    "lav": "Latvian",
    "lit": "Lithuanian",
    "ltz": "Luxembourgish",
    "mar": "Marathi",
    "mkd": "Macedonian",
    "mlt": "Maltese",
    "mri": "Maori",
    "msa": "Malay",
    "nld": "Dutch",
    "nor": "Norwegian",
    "nzs": "New Zealand Sign Language",
    "pol": "Polish",
    "por": "Portuguese",
    "ron": "Romanian",
    "rus": "Russian",
    "sco": "Scots",
    "slk": "Slovak",
    "slv": "Slovenian",
    "spa": "Spanish",
    "swe": "Swedish",
    "tel": "Telugu",
    "tha": "Thai",
    "tok": "Toki Pona",
    "tur": "Turkish",
    "tws": "Teochew",
    "ukr": "Ukrainian",
    "vie": "Vietnamese",
    "wuu": "Wu Chinese",
    "yue": "Cantonese",
    "zho": "Chinese",
    "zxx": "No linguistic content",
}

_LOCK = threading.RLock()
_RUNTIME_LANGUAGES = dict(DEFAULT_SPOKEN_LANGUAGES)
_SYNCED_FROM_API = False


def get_spoken_languages():
    """返回当前可用的语言字典 {code: display_name} 副本。"""
    with _LOCK:
        return dict(_RUNTIME_LANGUAGES)


def is_synced_from_api():
    with _LOCK:
        return _SYNCED_FROM_API


def update_spoken_languages(mapping, mark_synced=True):
    """用 API 返回的语言映射合并更新运行时语言表（保留默认内置表作为兜底）。"""
    if not isinstance(mapping, dict):
        return get_spoken_languages()
    cleaned = {}
    for code, name in mapping.items():
        c = str(code or "").strip().lower()
        n = str(name or "").strip()
        if c and n:
            cleaned[c] = n
    if not cleaned:
        return get_spoken_languages()
    with _LOCK:
        merged = dict(DEFAULT_SPOKEN_LANGUAGES)
        merged.update(cleaned)
        _RUNTIME_LANGUAGES.clear()
        _RUNTIME_LANGUAGES.update(merged)
        if mark_synced:
            global _SYNCED_FROM_API
            _SYNCED_FROM_API = True
        return dict(_RUNTIME_LANGUAGES)


def extract_spoken_languages_from_config(config_data):
    """从 VRChat `GET /api/1/config` 响应中提取 `constants.LANGUAGE.SPOKEN_LANGUAGE_OPTIONS`。"""
    if not isinstance(config_data, dict):
        return {}
    constants = config_data.get("constants")
    if not isinstance(constants, dict):
        return {}
    lang_sec = constants.get("LANGUAGE")
    if not isinstance(lang_sec, dict):
        return {}
    opts = lang_sec.get("SPOKEN_LANGUAGE_OPTIONS")
    if not isinstance(opts, dict):
        return {}
    out = {}
    for code, label in opts.items():
        c = str(code or "").strip().lower()
        n = str(label or "").strip()
        if c and n:
            out[c] = n
    return out


def fetch_spoken_languages(api=None, timeout=15):
    """通过 VRChat API (`GET /api/1/config`) 获取最新可选语言列表。

    该端点公开且无需 Cookie：
    - 若传入了 api 且提供 `get_spoken_languages()` / `get_config()`，优先复用它；
    - 否则直接请求 `https://api.vrchat.cloud/api/1/config`。
    返回 `(languages_dict, ok, error_message)`。
    """
    try:
        opts = {}
        if api is not None and callable(getattr(api, "get_spoken_languages", None)):
            opts = api.get_spoken_languages() or {}
        elif api is not None and callable(getattr(api, "get_config", None)):
            opts = extract_spoken_languages_from_config(api.get_config())
        else:
            from vrchat_api import BASE_URL, DEFAULT_UA
            resp = requests.get(
                BASE_URL + "/config",
                headers={"User-Agent": DEFAULT_UA, "Accept": "application/json"},
                timeout=timeout,
            )
            if resp.status_code != 200:
                return get_spoken_languages(), False, "HTTP %s" % resp.status_code
            opts = extract_spoken_languages_from_config(resp.json())
        if not opts:
            return get_spoken_languages(), False, "API 未返回 SPOKEN_LANGUAGE_OPTIONS"
        merged = update_spoken_languages(opts, mark_synced=True)
        return merged, True, ""
    except Exception as exc:
        return get_spoken_languages(), False, str(exc)


def normalize_language_code(raw, catalog=None):
    """将语言标识归一化为 3 字母小写代码（如 'language_jpn' / 'JPN' / '日本語' -> 'jpn'）。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    lower = text.casefold()
    if lower.startswith("language_"):
        text = text[len("language_"):].strip()
        lower = text.casefold()
    if not text:
        return ""
    langs = catalog if isinstance(catalog, dict) else get_spoken_languages()
    if lower in langs:
        return lower
    # 兼容直接传入语言展示名（如 "English"、"官话"、"日本語"）
    for code, name in langs.items():
        if name.casefold() == lower:
            return code
    return lower


def extract_profile_languages(profile_or_full, catalog=None):
    """从玩家资料（/profile/{uid} 或 /users/{uid} 或缓存 dict）中提取去重后的语言代码列表。

    同时兼容：
    - `/profile/{userId}` 返回的 `languages` 数组（可能是 `["eng", "jpn"]` 或 `["language_eng"]`）
    - `/users/{userId}` 或旧数据里的 `tags` 数组中的 `language_xxx` 标签
    """
    if not isinstance(profile_or_full, dict):
        return []
    langs = catalog if isinstance(catalog, dict) else get_spoken_languages()
    out = []
    seen = set()

    raw_langs = profile_or_full.get("languages")
    if isinstance(raw_langs, (list, tuple)):
        for item in raw_langs:
            code = normalize_language_code(item, catalog=langs)
            if code and code not in seen:
                seen.add(code)
                out.append(code)

    raw_tags = profile_or_full.get("tags")
    if isinstance(raw_tags, (list, tuple)):
        for tag in raw_tags:
            s = str(tag or "").strip()
            if s.casefold().startswith("language_"):
                code = normalize_language_code(s, catalog=langs)
                if code and code not in seen:
                    seen.add(code)
                    out.append(code)
    return out


def language_display_name(code, catalog=None):
    """语言代码 -> VRChat 展示名（如 'jpn' -> '日本語'）；未知代码原样返回。"""
    c = normalize_language_code(code, catalog=catalog)
    if not c:
        return ""
    langs = catalog if isinstance(catalog, dict) else get_spoken_languages()
    return langs.get(c, c)


def language_picker_label(code, catalog=None):
    """规则编辑器选择器里的展示文本，如中文下 '日本語 — 日语 (jpn)'、英文下 '日本語 — Japanese (jpn)'。"""
    c = normalize_language_code(code, catalog=catalog)
    if not c:
        return ""
    langs = catalog if isinstance(catalog, dict) else get_spoken_languages()
    native = langs.get(c, c)
    hint_map = LANGUAGE_ZH_HINTS if i18n.get_language() == "zh" else LANGUAGE_EN_HINTS
    hint = hint_map.get(c, "")
    if hint and hint.casefold() != native.casefold():
        return "%s — %s (%s)" % (native, hint, c)
    if native != c:
        return "%s (%s)" % (native, c)
    return c


def language_search_text(code, catalog=None):
    """用于编辑器搜索框匹配的组合文本（原名 + 英文说明 + 中文说明 + 代码）。"""
    c = normalize_language_code(code, catalog=catalog)
    langs = catalog if isinstance(catalog, dict) else get_spoken_languages()
    native = langs.get(c, "")
    en = LANGUAGE_EN_HINTS.get(c, "")
    zh = LANGUAGE_ZH_HINTS.get(c, "")
    return ("%s %s %s %s" % (native, en, zh, c)).casefold()
