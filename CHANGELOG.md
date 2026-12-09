# Changelog

All notable changes to VRC Social Assistant will be documented in this file.

The format follows `## [X.Y.Z] - YYYY-MM-DD`, which the release CI reads automatically when `version.py` is bumped.

## [1.0.0] - 2026-12-09

### Added
- Initial release of **VRC Social Assistant**:
  - **Profile Radar**: real-time VRChat room scanning with Keyword, Regex, Language, Mutual Friends, AI (LLM), Exclude, and external Plugin rules, plus an in-game always-on-top overlay.
  - **Auto Status Switcher**: rule-based VRChat status & status description automation driven by OSCQuery voice/mute/AFK signals, room occupancy, friends, and radar hits.
  - **Reminders**: configurable sound and overlay alerts for speaking/room/radar events.
  - **Profiles**: multi-profile management for switching sets of radar rules.
  - **Localization**: full UI & live runtime localization (overlay, status history, plugin/API/config errors, and console output) in English, 中文, 日本語, and 한국어 with instant language switching and adaptive multi-language layouts.
  - **Resilience**: SQLite profile cache with lock detection / in-memory fallback and automatic daily config backups.
