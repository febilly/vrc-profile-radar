# Changelog

All notable changes to VRC Social Assistant will be documented in this file.

The format follows `## [X.Y.Z] - YYYY-MM-DD`, which the release CI reads automatically when `version.py` is bumped.

## [1.1.0] - 2026-12-11

### Added
- **Auto Update Check**: Automatically checks GitHub for newer stable releases with mirror fallbacks for mainland China, silently ignores network errors, and displays a clickable release badge next to the language switcher when an update is available.
- **SteamVR Auto-Launch**: Added an opt-in "Auto-launch with SteamVR" setting under General Settings (disabled by default) using standard OpenVR manifest/appconfig registration, with automatic executable path syncing on startup.
- **GitHub Link & Usage Star Prompt**: Upgraded the General Settings version footer into a clickable `GitHub · Version vX.Y.Z` link, and added cumulative active-day tracking with a non-intrusive bottom-right GitHub Star prompt every 7 active days ("I've Starred" with tooltip from the 2nd prompt onward, plus an immediately fading "Thanks!" mini-popup).
- **Default Radar Rules**: Added a high-precision **Japanese Learner** regex rule (avoiding false positives on native Japanese speakers) and a **Special Languages** language rule (American Sign Language & toki pona).

### Fixed
- **High-DPI Controls**: Replaced fixed-size Spinbox arrows with crisp DPI-aware anti-aliased arrow buttons and scaled horizontal sliders (`Horizontal.TScale`) cleanly on high-DPI displays.
- **Modern Auto-Hiding Scrollbars & Overflow Clamping**: Replaced default scrollbars across all lists and settings pages with sleek dark auto-hiding capsule scrollbars, and fixed non-scrollable panels (such as General Settings) being draggable into empty blank space.
- **Modal Dialogs & Overlay Dragging**: Switched modal sub-dialogs (New/Rename Profile, Rule Picker, User Search) to center over the main window and lock only their parent window instead of using an app-wide grab, so the standalone overlay remains freely draggable while dialogs are open.

## [1.0.0] - 2026-12-09

### Added
- Initial release of **VRC Social Assistant**:
  - **Profile Radar**: real-time VRChat room scanning with Keyword, Regex, Language, Mutual Friends, AI (LLM), Exclude, and external Plugin rules, plus an in-game always-on-top overlay.
  - **Auto Status Switcher**: rule-based VRChat status & status description automation driven by OSCQuery voice/mute/AFK signals, room occupancy, friends, and radar hits.
  - **Reminders**: configurable sound and overlay alerts for speaking/room/radar events.
  - **Profiles**: multi-profile management for switching sets of radar rules.
  - **Localization**: full UI & live runtime localization (overlay, status history, plugin/API/config errors, and console output) in English, 中文, 日本語, and 한국어 with instant language switching and adaptive multi-language layouts.
  - **Resilience**: SQLite profile cache with lock detection / in-memory fallback and automatic daily config backups.
