<p align="center">
  <strong>English</strong> · <a href="./README.zh.md">中文</a> · <a href="./README.ja.md">日本語</a> · <a href="./README.ko.md">한국어</a>
</p>

# VRC Social Assistant

A desktop social companion for VRChat players (**no packet sniffing or memory tampering** — uses only official VRChat logs, OSCQuery, and the VRChat Web API):

1. **Radar (Profile Radar)**: Automatically scans player profiles in your current VRChat instance (bio, external links, languages, trust rank, mutual friends, encounter history, etc.), matches them against your rules and plugins, and displays matching players in a **compact dark in-game overlay**.
2. **Status & Reminders (Auto Status Light & Speaking Reminders)**: Listens to your microphone voice activity, MuteSelf, and AFK parameters via OSCQuery, combines them with room population, friends in room, and radar matches to automatically switch your VRChat status and status text (e.g., *set to `join me` when idle so friends can join, switch to `ask me` when actively chatting*), and flashes subtle reminders when you've been silent for too long or alone in an instance.

> **Safe defaults**: **Auto-switch status is OFF by default** (enable it manually in the *Status* tab) so your VRChat status is never changed unexpectedly on first launch; **Reminders** are enabled by default.

Log parsing format references [VRCX](https://github.com/vrcx-team/VRCX) (`Dotnet/LogWatcher.cs`).

<p align="center">
  <img src="./docs/images/screenshot-en.png" alt="VRC Social Assistant (English)" width="820" />
</p>

## Interface Overview

- **Overlay (In-game HUD)**: Frameless dark window that auto-resizes to its content:
  - **Title bar**: Draggable; click `–` to collapse into a thin status-colored bar, `⚙` to open the main window.
  - **Radar match list** (hidden when *Enable Radar* is turned off in *Radar Settings*): Avatar + display name + colored rule tags (hover for match reasons, click for full bio, profile languages, encounter counts, and mutual friends).
  - **Status / Reminder footer** (auto-hidden when both Auto-switch and Reminders are off): Displays the active status color and rule text; **flashes amber for 30 seconds when a reminder triggers**; click to jump directly to the *Status* or *Reminders* tab.
  - **Right-click menu**: Open Main Window / Collapse / Pause Auto-Switch 30 min / Resume Auto-Switch / Always on Top / Opacity (100%–70%) / Quit.
  - Anchors to the top-right corner by default and remembers your position after dragging.
- **Main Window (Configuration)**: **Closing the main window exits the entire app** (along with the overlay). All edits **apply immediately and auto-save** with no Save button:
  - **Radar**: Four sub-tabs — *Rules* (visual rule editor with live preview), *Room* (all players in the current instance, status, encounters), *Plugins* (built-in & external plugin management), and *Radar Settings* (master toggle, LLM API, rate limits, cache clearing, rule import/export).
  - **Status**: Live status overview (status light, matched rule, hold timer, VRChat/OSC/Voice/Cookie indicators, Pause/Resume, Auto-switch toggle, minimum switch interval, import/export) plus *Status Rules* and *History* (last 50 transitions).
  - **Reminders**: Dedicated top-level tab with reminder master toggle, enabled rule counter, VRChat/OSC/Voice indicators, import/export, and live condition evaluation.
  - **Profiles**: Manage multiple rule presets (Radar / Status / Reminders) without affecting Cookies, Overlay appearance, or LLM settings.
  - **General**: VRChat Cookie (with one-click test), Overlay appearance (opacity, avatars, topmost, max rows per column, tag lines per user), OSC voice threshold, data folder shortcut, and manual backup.
  - **Multi-language Switcher**: Top-right globe icon + dropdown supporting **English / 中文 / 日本語 / 한국어**. On first launch, the app automatically matches your OS display language (falling back to English if unsupported) and initializes built-in default rules in that language. Switching languages later updates the entire UI immediately without overwriting your saved rules.

**High-DPI Ready**: Automatically declares Per-Monitor DPI awareness on Windows and scales all UI widgets and icons cleanly.

## How It Works

```
VRChat Output Log ──► LogTailer (thread) ──► Matcher (thread) ──┬─► Overlay (Radar matches)
                                                                │
VRChat OSCQuery   ──► PresenceOSC        ──► PresenceEngine   ──┴─► Overlay Footer / VRChat Status API
```

1. **Radar Pipeline**: Automatically discovers VRChat logs (`%USERPROFILE%\AppData\LocalLow\VRChat\VRChat\output_log_*.txt` and the legacy `Output Log\` subfolder), tracks instance/player events, and fetches profiles via `/profile/{userId}` (default rate limit of 8 req/s, 4-hour profile cache, batched LLM calls cached by `rule + uid + bio hash`).
2. **OSCQuery Voice & State Sensing (Coexists with Yakutan, etc.)**:
   - Registers an independent `VRCSocialAssistant` service via `vrchat_oscquery` + `zeroconf` — **never hard-binds UDP port 9001**, so it runs smoothly alongside other OSCQuery apps.
   - Listens to built-in VRChat avatar parameters: `/avatar/parameters/Voice`, `/avatar/parameters/MuteSelf`, `/avatar/parameters/AFK`.
   - **Prerequisite**: Make sure OSC is enabled in VRChat (*Action Menu → Options → OSC → Enabled*). Clear warnings are shown in both the main window and overlay if VRChat is running without OSC/Voice traffic.
3. **Anti-Flicker & Manual Override Protection**:
   - **Hold time (`hold_seconds`)**: e.g., *Chatting* holds for 60 seconds by default; only a higher-priority rule above it (such as *AFK*) can preempt immediately.
   - **Minimum switch interval**: Defaults to 60 seconds between `PUT /users/{userId}` updates; `statusDescription` is automatically truncated to VRChat's 32-character limit.
   - **Manual override detection**: Polls `GET /auth/user` before switching and every ~2 minutes. If you manually change your status in-game or on the web, auto-switching pauses automatically until the remote status matches again or you click *Resume Auto-Switch*.
   - **One-click pause**: Pause auto-switching for 30 minutes from either the main window or the overlay context menu.

## Radar Rule Types (6 Built-in + Plugins)

| Type | Key Fields | Description |
| --- | --- | --- |
| Keyword | `keywords`, `mode`, `fields` | Match any / match all (case-insensitive) across Bio, Links, Name, Pronouns, Status Text, or Tags |
| Regex | `pattern`, `fields` | Case-insensitive regex with built-in live test box |
| Language | `languages`, `mode` | Filter by profile spoken languages (match any / match all); language list syncs from public `GET /api/1/config` |
| AI | `prompt` | Natural-language criteria evaluated via any OpenAI-compatible LLM |
| Exclude | `exclude_self`, `exclude_friends`, `users` | Hide matched players from overlay results (with player search picker) |
| Mutuals | `operator`, `count`, `limit_users` | Match by mutual friend count (cached 24h); supports `{count}` placeholder in rule name |

## Status & Reminder Conditions (14 Built-in)

All conditions inside a single rule must match (logical AND):

| Category | Condition | Description |
| --- | --- | --- |
| Speech | Silence duration | `>= / > / = / <= / <` minutes since last speech (`0` while speaking) |
| Speech | Speech in last N min | Cumulative speaking seconds in the last N minutes (`Voice > threshold` and unmuted) |
| Game | AFK state | `Yes / No` (defaults to `No` if unreceived) |
| Game | Muted in-game (`MuteSelf`) | `Yes / No` |
| Game | OSC online | Whether VRChat OSC messages are being received |
| Room | Players in room | Total players in the instance (including yourself) |
| Room | Instance type | `public / friends+ / friends / invite+ / invite / group / unknown` |
| Room | World name contains | Case-insensitive substring match |
| Room | Time in room | Minutes spent in the current instance |
| Friends | Friends in room | Number of your VRChat friends in the instance |
| Friends | Specific players in room | Any / all selected players present (via player search dialog) |
| Radar | Radar matches | Count of players matching any rule or a specific radar rule |
| Time | Time range | `HH:MM ~ HH:MM` (supports overnight ranges like `22:00 ~ 06:00`) |
| Time | Days of week | Select any combination of Mon–Sun |

**Text Placeholders**: `{idle_min}`, `{players}`, `{friends}`, `{rule}`, `{radar_matches}`.

## Installation & Usage

```bash
pip install -r requirements.txt   # requests + Pillow + python-osc + zeroconf + vrchat_oscquery
python main.py                    # Overlay + Main Window
python main.py --demo             # Demo mode with mock data (no Cookie or VRChat required)
python main.py --console          # Headless console mode
python main.py --check            # Run offline self-check test suite
python main.py --clear-llm-cache  # Clear cached LLM results
```

Run VRChat in **Borderless Windowed** mode so the overlay can stay on top.

## Configuration & Cookie Setup

- Default data directory: `%LOCALAPPDATA%\VRCSocialAssistant\` (`config.json`, `cache.db`, avatar cache, and `backups/`).
- **Automatic backup & recovery**: Every save mirrors to `backups/config-latest.json` and keeps 7 daily snapshots, automatically recovering if `config.json` is deleted or corrupted.
- **VRChat Cookie**: Log in at [vrchat.com](https://vrchat.com), press `F12 → Application → Cookies → https://vrchat.com`, copy `auth` (required) and `twoFactorAuth` (optional if 2FA is enabled) into *General* settings, then click *Test Cookie*. **Treat your Cookie like a password — never share it.**

## Contributing & i18n Check Hook

This repository includes a Git pre-commit hook that verifies translation completeness and placeholder consistency across `locales/{en,zh,ja,ko}.json` and all Python `t("...")` calls:

```bash
git config core.hooksPath .githooks
python scripts/check_i18n.py
```

## Notes

- Intended for personal use and study. Please follow VRChat's [Terms of Service](https://hello.vrchat.com/) and keep API rate limits conservative.
- All match results are shown locally on your overlay only; no messages are ever sent to other players.
