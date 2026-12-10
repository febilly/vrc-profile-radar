"""Daily active usage tracking and periodic GitHub Star prompt scheduling.

Rules:
- Only calendar days on which the app is opened/used count toward `active_days`.
- Opening the app multiple times on the same calendar day counts only once.
- Every 7 cumulative active days (7, 14, 21, ...), show an unobtrusive bottom-right
  in-app prompt asking the user to star the GitHub repo.
- The 1st prompt offers "Open GitHub" + close ("×").
- Starting from the 2nd prompt, an "I've Starred" button is added; clicking it
  permanently suppresses future prompts.
"""
import time

PROMPT_INTERVAL_DAYS = 7


def _today_str(now=None):
    if now is None:
        return time.strftime("%Y-%m-%d")
    if isinstance(now, str):
        return now.strip()
    return time.strftime("%Y-%m-%d", time.localtime(now))


def _usage_state(config):
    raw = config.get("usage", default=None)
    if not isinstance(raw, dict):
        raw = {}
    return {
        "active_days": max(0, int(raw.get("active_days", 0) or 0)),
        "last_active_date": str(raw.get("last_active_date", "") or "").strip(),
        "star_prompt_count": max(0, int(raw.get("star_prompt_count", 0) or 0)),
        "last_prompt_day": max(0, int(raw.get("last_prompt_day", 0) or 0)),
        "star_dismissed_forever": bool(raw.get("star_dismissed_forever", False)),
    }


def record_active_day(config, today=None):
    """Record today's usage if not already counted today.

    Returns (incremented: bool, state: dict).
    """
    day = _today_str(today)
    state = _usage_state(config)
    if state["last_active_date"] == day:
        return False, state
    state["active_days"] += 1
    state["last_active_date"] = day
    config.set(state, "usage")
    return True, state


def check_star_prompt(config, interval_days=PROMPT_INTERVAL_DAYS):
    """Determine whether the Star prompt should be shown right now.

    Returns None if not due (or permanently dismissed), or a dict:
      {"prompt_number": int, "show_already_starred": bool, "active_days": int}
    """
    state = _usage_state(config)
    if state["star_dismissed_forever"]:
        return None
    active_days = state["active_days"]
    last_prompt_day = state["last_prompt_day"]
    if active_days < interval_days:
        return None
    if active_days - last_prompt_day < interval_days:
        return None
    prompt_number = state["star_prompt_count"] + 1
    return {
        "prompt_number": prompt_number,
        "show_already_starred": prompt_number >= 2,
        "active_days": active_days,
    }


def mark_star_prompt_shown(config):
    """Record that the Star prompt has been shown for the current active_days milestone."""
    state = _usage_state(config)
    state["star_prompt_count"] += 1
    state["last_prompt_day"] = state["active_days"]
    config.set(state, "usage")
    return state


def mark_starred_forever(config):
    """Permanently suppress future Star prompts after user clicks 'I've Starred'."""
    state = _usage_state(config)
    state["star_dismissed_forever"] = True
    config.set(state, "usage")
    return state
