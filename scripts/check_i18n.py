#!/usr/bin/env python3
"""校验多语言翻译文件完整性与一致性（用于 Git pre-commit 钩子及自检）。

校验项：
1. locales/{en,zh,ja,ko}.json 均存在、UTF-8 编码、合法 JSON 对象、无重复 key、所有值为字符串。
2. 四种语言的 key 集合完全一致，不允许任何一种语言漏掉或多余 key。
3. 除明确允许为空的语法单位后缀外，不允许空翻译。
4. 同一 key 在四种语言中的 format 占位符集合（如 {name} / {count}）必须完全一致。
5. 代码中所有静态可识别的 t("...") / i18n.t("...") 调用所用 key 必须存在于全部四种语言中。
"""
import ast
import json
import os
import string
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCALES_DIR = os.path.join(ROOT_DIR, "locales")
REQUIRED_LOCALES = ("en", "zh", "ja", "ko")

# 某些语言在语法上不需要量词后缀，允许显式为空
ALLOW_EMPTY_KEYS = {
    "en": {
        "rule_editor.mutual.unit",
        "presence.cond_ui.unit_players",
        "presence.cond_ui.unit_friends",
    },
}

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "scripts",
}


def _load_json_no_duplicates(path):
    duplicates = []

    def _hook(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                duplicates.append(k)
            out[k] = v
        return out

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f, object_pairs_hook=_hook)
    return data, duplicates


def _extract_placeholders(text):
    fields = set()
    for _, field_name, _, _ in string.Formatter().parse(text):
        if field_name is not None:
            # 去掉索引或属性修饰，只取字段根名；位置参数保留空串 ""
            root = field_name.split(".", 1)[0].split("[", 1)[0]
            fields.add(root)
    return fields


def _scan_code_t_keys(root_dir):
    """扫描仓库 .py 文件中静态字面量调用 t("key", ...) / i18n.t("key", ...)。"""
    used = {}  # key -> list[(relpath, lineno)]
    for dirpath, dirnames, filenames in os.walk(root_dir):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for fname in sorted(filenames):
            if not fname.endswith(".py"):
                continue
            full = os.path.join(dirpath, fname)
            rel = os.path.relpath(full, root_dir).replace("\\", "/")
            try:
                with open(full, "r", encoding="utf-8") as f:
                    source = f.read()
                tree = ast.parse(source, filename=rel)
            except (OSError, SyntaxError):
                continue

            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                is_t_call = (
                    (isinstance(fn, ast.Name) and fn.id in ("t", "spec"))
                    or (isinstance(fn, ast.Attribute) and fn.attr in ("t", "spec")
                        and isinstance(fn.value, ast.Name) and fn.value.id == "i18n")
                    or (isinstance(fn, ast.Attribute) and fn.attr == "_status_i18n")
                )
                if not is_t_call or not node.args:
                    continue
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    key = first.value
                    used.setdefault(key, []).append((rel, getattr(node, "lineno", 0)))
    return used


def check_i18n(root_dir=ROOT_DIR):
    locales_dir = os.path.join(root_dir, "locales")
    errors = []
    catalogs = {}

    for lang in REQUIRED_LOCALES:
        path = os.path.join(locales_dir, "%s.json" % lang)
        if not os.path.isfile(path):
            errors.append("Missing locale file: locales/%s.json" % lang)
            continue
        try:
            data, duplicates = _load_json_no_duplicates(path)
        except Exception as e:
            errors.append("Invalid JSON in locales/%s.json: %s" % (lang, e))
            continue
        if not isinstance(data, dict):
            errors.append("locales/%s.json must contain a JSON object." % lang)
            continue
        if duplicates:
            errors.append(
                "Duplicate keys in locales/%s.json: %s"
                % (lang, ", ".join(sorted(set(duplicates))))
            )
        for k, v in data.items():
            if not isinstance(k, str) or not isinstance(v, str):
                errors.append(
                    "Non-string entry in locales/%s.json for key %r" % (lang, k)
                )
        catalogs[lang] = data

    if len(catalogs) != len(REQUIRED_LOCALES):
        return errors

    all_keys = set()
    for data in catalogs.values():
        all_keys.update(data.keys())

    # 1. Key 集合完整性
    for lang in REQUIRED_LOCALES:
        missing = sorted(all_keys - set(catalogs[lang].keys()))
        if missing:
            preview = ", ".join(missing[:20])
            more = " (+%d more)" % (len(missing) - 20) if len(missing) > 20 else ""
            errors.append(
                "locales/%s.json is missing %d key(s): %s%s"
                % (lang, len(missing), preview, more)
            )

    # 2. 空值与占位符一致性
    for key in sorted(all_keys):
        placeholder_map = {}
        for lang in REQUIRED_LOCALES:
            if key not in catalogs[lang]:
                continue
            val = catalogs[lang][key]
            if val == "" and key not in ALLOW_EMPTY_KEYS.get(lang, set()):
                errors.append("Empty translation in locales/%s.json: %r" % (lang, key))
            try:
                placeholder_map[lang] = _extract_placeholders(val)
            except ValueError as e:
                errors.append(
                    "Invalid format string in locales/%s.json for %r: %s" % (lang, key, e)
                )
        if len(placeholder_map) == len(REQUIRED_LOCALES):
            base_ph = placeholder_map[REQUIRED_LOCALES[0]]
            for lang in REQUIRED_LOCALES[1:]:
                if placeholder_map[lang] != base_ph:
                    errors.append(
                        "Placeholder mismatch for %r: %s=%s vs %s=%s"
                        % (
                            key,
                            REQUIRED_LOCALES[0],
                            sorted(base_ph),
                            lang,
                            sorted(placeholder_map[lang]),
                        )
                    )

    # 3. 代码中使用的 t("...") key 校验
    used_keys = _scan_code_t_keys(root_dir)
    for key, locs in sorted(used_keys.items()):
        missing_langs = [lang for lang in REQUIRED_LOCALES if key not in catalogs[lang]]
        if missing_langs:
            where = ", ".join("%s:%d" % (p, ln) for p, ln in locs[:5])
            errors.append(
                "Code uses key %r (%s) missing in locale(s): %s"
                % (key, where, ", ".join(missing_langs))
            )

    return errors


def main():
    errors = check_i18n(ROOT_DIR)
    if errors:
        sys.stderr.write(
            "[i18n check FAILED] Translation check failed; commit rejected.\n"
            "Please fix the missing or inconsistent translations across locales/{en,zh,ja,ko}.json:\n"
        )
        for err in errors:
            sys.stderr.write("  - %s\n" % err)
        return 1
    print(
        "[i18n check OK] All %d locales (%s) are complete and consistent."
        % (len(REQUIRED_LOCALES), ", ".join(REQUIRED_LOCALES))
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
