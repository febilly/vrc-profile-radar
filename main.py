"""VRC 社交助手（VRC Social Assistant）—— 入口。

用法:
  python main.py                  # 悬浮窗 + 主面板
  python main.py --console        # 无界面，结果打印到控制台
  python main.py --demo           # 演示模式：假数据跑完整流程（可不填 Cookie）
  python main.py --demo --console # 演示模式 + 控制台输出
  python main.py --check          # 运行自检测试
  python main.py --clear-llm-cache / --clear-profile-cache
"""
import argparse
import sys
import time

import config as config_mod
from i18n import t
from cache_store import CacheStore
from matcher import Matcher
from presence_engine import PresenceEngine
from presence_osc import PresenceOSC
from vrchat_api import VRChatAPI
from vrchat_log import LogTailer


def build_api(cfg):
    return VRChatAPI(
        cfg.auth_cookie,
        cfg.two_factor_cookie,
        requests_per_second=cfg.get("api", "requests_per_second", default=8.0) or 8.0,
    )


def run_console(matcher, presence_engine=None, osc=None):
    last = {}
    last_pres = {"key": None}

    def sink(event):
        etype = event.get("type")
        if etype == "status":
            text = event.get("text") or ""
            if text:
                print("[状态] %s" % text)
        elif etype == "matches":
            current = {}
            for match in event.get("matches", []):
                key = tuple((r["id"], r.get("reason", "")) for r in match.get("rules", []))
                current[match["user_id"]] = (match.get("name", ""), key)
            for uid, (name, _key) in current.items():
                if last.get(uid) != (name, _key):
                    rules = "、".join(
                        "%s(%s)" % (r["name"], r.get("reason", ""))
                        for m in event.get("matches", []) if m["user_id"] == uid
                        for r in m.get("rules", [])
                    )
                    print("[匹配] %-20s ← %s" % (name, rules))
            for uid, (name, _key) in last.items():
                if uid not in current:
                    print("[离开] %s" % name)
            last.clear()
            last.update(current)
        elif etype == "presence_state":
            p_key = (event.get("active_rule_id"), event.get("effective_status"), event.get("effective_overlay_text"))
            if p_key != last_pres["key"]:
                last_pres["key"] = p_key
                print("[状态切换] %s → %s | %s" % (
                    event.get("active_rule_name") or "-",
                    event.get("effective_status_label") or "-",
                    event.get("effective_overlay_text") or "",
                ))
        elif etype == "presence_reminder":
            print("[提醒] %s" % (event.get("text") or event.get("rule_name") or ""))

    matcher.sinks.append(sink)
    db_lock_state = {"warned_at": 0.0, "was_locked": False}

    def on_db_lock(ev):
        path = ev.get("path") or ""
        if ev.get("locked"):
            now = time.monotonic()
            if not db_lock_state["was_locked"] or now - db_lock_state["warned_at"] >= 30.0:
                db_lock_state["was_locked"] = True
                db_lock_state["warned_at"] = now
                print(t("db_lock.console_warn", path=path), flush=True)
        elif db_lock_state["was_locked"]:
            db_lock_state["was_locked"] = False
            print(t("db_lock.console_recovered", path=path), flush=True)

    cache_obj = getattr(matcher, "cache", None)
    if cache_obj is not None and hasattr(cache_obj, "add_lock_listener"):
        cache_obj.add_lock_listener(on_db_lock)
        if getattr(cache_obj, "is_locked", False):
            on_db_lock(cache_obj.get_lock_status())

    if presence_engine is not None:
        presence_engine.sinks.append(sink)
        presence_engine.start()
    matcher.start()
    print("控制台模式运行中，Ctrl+C 退出。")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        matcher.stop()
        if presence_engine is not None:
            presence_engine.stop()
        if osc is not None:
            osc.stop()
        if cache_obj is not None and hasattr(cache_obj, "close"):
            cache_obj.close()
        print("已退出。")


def run_gui(cfg, cache, matcher, demo, presence_engine=None, osc=None):
    import tkinter as tk
    import theme
    from overlay import Overlay
    from main_window import MainWindow

    theme.enable_high_dpi()          # 必须在创建任何窗口之前
    root = tk.Tk()
    root.withdraw()
    root._demo = demo
    theme.init_scaling(root)
    theme.apply_dark_style(root)

    def rebuild_api():
        if demo:
            return
        new_api = build_api(cfg)
        matcher.set_api(new_api)
        if presence_engine is not None:
            presence_engine.set_api(new_api)

    def quit_app():
        root.destroy()               # 悬浮窗/主面板都是它的子窗口，一并关闭

    overlay = Overlay(
        root, cfg, matcher,
        open_main=lambda tab=None: window.show(tab=tab),
        on_quit=quit_app,
        presence_engine=presence_engine,
    )
    hooks = [
        rebuild_api,
        matcher.reload_settings,
    ]
    if presence_engine is not None:
        hooks.append(presence_engine.reload_settings)
    hooks.append(overlay.apply_settings)

    window = MainWindow(
        root, cfg, matcher,
        apply_hooks=hooks,
        overlay=overlay,
        on_quit=quit_app,
        presence_engine=presence_engine,
    )
    matcher.start()
    if presence_engine is not None:
        presence_engine.start()
    try:
        root.mainloop()
    finally:
        matcher.stop()
        if presence_engine is not None:
            presence_engine.stop()
        if osc is not None:
            osc.stop()
        if cache is not None and hasattr(cache, "close"):
            cache.close()


def main():
    parser = argparse.ArgumentParser(description="VRC 社交助手 (VRC Social Assistant)")
    parser.add_argument("--demo", action="store_true", help="演示模式（假数据）")
    parser.add_argument("--console", action="store_true", help="无界面控制台模式")
    parser.add_argument("--check", action="store_true", help="运行自检测试")
    parser.add_argument("--config", help="config.json 路径")
    parser.add_argument("--log-dir", help="覆盖 VRChat 日志目录")
    parser.add_argument("--clear-llm-cache", action="store_true")
    parser.add_argument("--clear-profile-cache", action="store_true")
    args = parser.parse_args()

    if args.check:
        import selfcheck
        sys.exit(0 if selfcheck.run() else 1)

    try:
        cfg = config_mod.Config(args.config)
    except config_mod.DataMigrationError as exc:
        print("错误：%s" % exc, file=sys.stderr)
        if not args.console:
            try:
                import tkinter as tk
                from tkinter import messagebox
                err_root = tk.Tk()
                err_root.withdraw()
                messagebox.showerror(t("app.migration_error_title"), str(exc))
                err_root.destroy()
            except Exception:
                pass
        sys.exit(1)
    cache = CacheStore(cfg.cache_path)
    if args.clear_llm_cache:
        cache.clear_llm()
        print("LLM 缓存已清空")
    if args.clear_profile_cache:
        cache.clear_profiles()
        print("资料缓存已清空")

    api = build_api(cfg)
    matcher = Matcher(cfg, cache, api=api)
    voice_th = cfg.get("presence", "voice_threshold", default=0.05) or 0.05
    osc = PresenceOSC(voice_threshold=voice_th)
    presence_engine = PresenceEngine(cfg, osc, matcher=matcher, api=api, demo_mode=args.demo)

    if args.demo:
        import demo
        demo.setup(matcher, cfg, console=args.console, include_plugin_demo=True)
        demo.setup_presence(presence_engine, osc, config=cfg, matcher=matcher, console=args.console)
    else:
        # log_dir 留空 = 自动搜索新版/旧版两个日志位置
        log_dir = args.log_dir or cfg.get("log_dir", default="") or None
        tailer = LogTailer(matcher.handle_log_event, log_dir=log_dir)
        tailer.start()
        osc.start()
        if not args.console:
            print("监控日志位置: 自动（新版 VRChat 根目录 + 旧版 Output Log 子目录）")

    if args.console:
        run_console(matcher, presence_engine=presence_engine, osc=osc)
        return

    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("未安装 tkinter，退回控制台模式。")
        run_console(matcher, presence_engine=presence_engine, osc=osc)
        return

    run_gui(cfg, cache, matcher, demo=args.demo, presence_engine=presence_engine, osc=osc)


if __name__ == "__main__":
    main()
