"""SteamVR auto-launch registration via OpenVR .vrmanifest + appconfig.json + vrappconfig.

No external OpenVR native dependency required: writes the exact same manifest and
vrappconfig files used by SteamVR's Startup Overlay Apps manager.
"""
import json
import os
import sys

APP_KEY = "febilly.vrc_social_assistant"
MANIFEST_FILENAME = "vrc-social-assistant.vrmanifest"


def _atomic_write_json(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _read_json_safe(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _norm_path(path):
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def find_steamvr_config_dir(openvrpaths_file=None):
    """Locate SteamVR's config directory (e.g. C:\\Program Files (x86)\\Steam\\config).

    Returns the existing directory path, or None if SteamVR is not installed/configured.
    """
    candidates = []

    if openvrpaths_file is None:
        local_appdata = os.environ.get("LOCALAPPDATA") or ""
        if local_appdata:
            openvrpaths_file = os.path.join(local_appdata, "openvr", "openvrpaths.vrpath")

    if openvrpaths_file:
        data = _read_json_safe(openvrpaths_file)
        if data and isinstance(data.get("config"), list):
            for entry in data["config"]:
                if isinstance(entry, str) and entry.strip():
                    candidates.append(entry.strip())

    # Fallback: Windows registry Steam install path
    if sys.platform == "win32":
        try:
            import winreg

            for root_key, subkey, value_name in (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
            ):
                try:
                    with winreg.OpenKey(root_key, subkey) as k:
                        val, _ = winreg.QueryValueEx(k, value_name)
                        if isinstance(val, str) and val.strip():
                            candidates.append(os.path.join(os.path.normpath(val.strip()), "config"))
                except OSError:
                    continue
        except Exception:
            pass

    for path in candidates:
        if os.path.isdir(path):
            return os.path.abspath(path)
    return None


def resolve_launch_command(frozen=None, executable=None, main_script=None):
    """Return (binary_path, working_dir, arguments) for launching VRC Social Assistant."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    exe = os.path.abspath(executable or sys.executable)

    if is_frozen:
        return exe, os.path.dirname(exe), ""

    # Script mode: prefer pythonw.exe on Windows to avoid opening a console window
    binary = exe
    if sys.platform == "win32" and os.path.basename(exe).lower() == "python.exe":
        pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.isfile(pyw):
            binary = pyw

    script = main_script or os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
    script = os.path.abspath(script)
    return binary, os.path.dirname(script), '"%s"' % script


def build_manifest_payload(binary_path, working_dir, arguments=""):
    return {
        "source": "builtin",
        "applications": [
            {
                "app_key": APP_KEY,
                "launch_type": "binary",
                "binary_path_windows": os.path.normpath(binary_path),
                "working_directory": os.path.normpath(working_dir),
                "arguments": str(arguments or ""),
                "is_dashboard_overlay": True,
                "strings": {
                    "en_us": {
                        "name": "VRC Social Assistant",
                        "description": "VRChat profile radar, auto status switcher, and reminders overlay.",
                    }
                },
            }
        ],
    }


def _manifest_path_for(data_dir):
    return os.path.abspath(os.path.join(data_dir, MANIFEST_FILENAME))


def _vrappconfig_path(steam_config_dir):
    return os.path.join(steam_config_dir, "vrappconfig", "%s.vrappconfig" % APP_KEY)


def get_steamvr_autolaunch_status(data_dir, steam_config_dir=None):
    """Inspect SteamVR config files to check whether auto-launch is currently registered."""
    cfg_dir = steam_config_dir if steam_config_dir is not None else find_steamvr_config_dir()
    if not cfg_dir or not os.path.isdir(cfg_dir):
        return False
    vrapp = _read_json_safe(_vrappconfig_path(cfg_dir))
    if not vrapp or not bool(vrapp.get("autolaunch", False)):
        return False
    appcfg = _read_json_safe(os.path.join(cfg_dir, "appconfig.json"))
    if not appcfg or not isinstance(appcfg.get("manifest_paths"), list):
        return False
    target = _norm_path(_manifest_path_for(data_dir))
    return any(isinstance(p, str) and _norm_path(p) == target for p in appcfg["manifest_paths"])


def set_steamvr_autolaunch(
    enabled,
    data_dir,
    steam_config_dir=None,
    launch_command=None,
):
    """Enable or disable auto-launch with SteamVR.

    Returns (ok: bool, error_code: str) where error_code is "" on success,
    "steamvr_not_found" when SteamVR's config directory could not be located,
    or an exception message string on I/O failure.
    """
    enabled = bool(enabled)
    cfg_dir = steam_config_dir if steam_config_dir is not None else find_steamvr_config_dir()
    if not cfg_dir or not os.path.isdir(cfg_dir):
        if not enabled:
            # Disabling when SteamVR isn't installed is a no-op success
            return True, ""
        return False, "steamvr_not_found"

    manifest_path = _manifest_path_for(data_dir)
    appconfig_path = os.path.join(cfg_dir, "appconfig.json")
    vrapp_path = _vrappconfig_path(cfg_dir)

    try:
        appcfg = _read_json_safe(appconfig_path) or {}
        raw_paths = appcfg.get("manifest_paths")
        manifest_paths = [p for p in raw_paths if isinstance(p, str)] if isinstance(raw_paths, list) else []
        target_norm = _norm_path(manifest_path)

        if enabled:
            binary_path, working_dir, arguments = launch_command or resolve_launch_command()
            payload = build_manifest_payload(binary_path, working_dir, arguments)
            _atomic_write_json(manifest_path, payload)

            # Deduplicate while preserving order of all existing manifests
            filtered = [p for p in manifest_paths if _norm_path(p) != target_norm]
            filtered.append(os.path.normpath(manifest_path))
            appcfg["manifest_paths"] = filtered
            _atomic_write_json(appconfig_path, appcfg)

            vrapp = _read_json_safe(vrapp_path) or {}
            vrapp["autolaunch"] = True
            vrapp.setdefault("last_launch_time", "0")
            _atomic_write_json(vrapp_path, vrapp)
        else:
            filtered = [p for p in manifest_paths if _norm_path(p) != target_norm]
            if len(filtered) != len(manifest_paths) and os.path.isfile(appconfig_path):
                appcfg["manifest_paths"] = filtered
                _atomic_write_json(appconfig_path, appcfg)

            if os.path.isfile(vrapp_path):
                vrapp = _read_json_safe(vrapp_path) or {}
                vrapp["autolaunch"] = False
                vrapp.setdefault("last_launch_time", "0")
                _atomic_write_json(vrapp_path, vrapp)
        return True, ""
    except Exception as exc:
        return False, str(exc)
