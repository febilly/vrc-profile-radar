"""Automatic GitHub stable release checker with mirror fallbacks for mainland China.

Checks GitHub directly first, then falls back to public mirrors / CDNs when GitHub is
unreachable. Completely silent on network/parse failures and only reports strictly newer
stable (non-draft, non-prerelease) SemVer releases.
"""
import re
import threading

import requests

from version import GITHUB_OWNER, GITHUB_REPO, GITHUB_RELEASES_URL, __version__

SEMVER_RE = re.compile(
    r"^v?(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)

_TAG_IN_URL_RE = re.compile(r"/releases/tag/([^/?#]+)")


def parse_semver(raw):
    """Parse SemVer into a comparable tuple: (major, minor, patch, is_final, pre_key).

    Raises ValueError if invalid.
    """
    text = str(raw or "").strip()
    m = SEMVER_RE.match(text)
    if not m:
        raise ValueError("Invalid SemVer: %r" % (raw,))
    major = int(m.group("major"))
    minor = int(m.group("minor"))
    patch = int(m.group("patch"))
    pre = m.group("prerelease")
    if not pre:
        return (major, minor, patch, 1, ())
    pre_parts = []
    for part in pre.split("."):
        if part.isdigit():
            pre_parts.append((0, int(part), ""))
        else:
            pre_parts.append((1, 0, part))
    return (major, minor, patch, 0, tuple(pre_parts))


def is_stable_semver(raw):
    """Return normalized 'X.Y.Z' if raw is a valid stable (non-prerelease) SemVer, else None."""
    try:
        parsed = parse_semver(raw)
    except ValueError:
        return None
    if parsed[3] != 1:
        return None
    return "%d.%d.%d" % (parsed[0], parsed[1], parsed[2])


def is_newer_stable_version(candidate, current=__version__):
    """Return True iff `candidate` is a valid stable SemVer strictly newer than `current`."""
    stable = is_stable_semver(candidate)
    if not stable:
        return False
    try:
        return parse_semver(stable) > parse_semver(current)
    except ValueError:
        return False


def release_tag_url(tag, owner=GITHUB_OWNER, repo=GITHUB_REPO):
    clean = str(tag or "").strip()
    if not clean:
        return "https://github.com/%s/%s/releases" % (owner, repo)
    return "https://github.com/%s/%s/releases/tag/%s" % (owner, repo, clean)


def _headers(accept="application/vnd.github+json"):
    return {
        "Accept": accept,
        "User-Agent": "VRCSocialAssistant/%s" % __version__,
    }


def _parse_github_release_json(data, owner=GITHUB_OWNER, repo=GITHUB_REPO):
    if not isinstance(data, dict):
        return None
    if data.get("draft") or data.get("prerelease"):
        return None
    tag = str(data.get("tag_name") or "").strip()
    stable = is_stable_semver(tag)
    if not stable:
        return None
    html_url = str(data.get("html_url") or "").strip()
    if not html_url.startswith("https://github.com/"):
        html_url = release_tag_url(tag, owner=owner, repo=repo)
    return {"version": stable, "tag": tag, "url": html_url}


def _fetch_github_api_latest(http_get, url, owner, repo, timeout):
    resp = http_get(url, headers=_headers("application/vnd.github+json"), timeout=timeout)
    if getattr(resp, "status_code", 0) != 200:
        return None
    try:
        data = resp.json()
    except Exception:
        return None
    return _parse_github_release_json(data, owner=owner, repo=repo)


def _fetch_github_web_latest(http_get, url, owner, repo, timeout):
    resp = http_get(
        url,
        headers=_headers("application/json"),
        timeout=timeout,
        allow_redirects=True,
    )
    if getattr(resp, "status_code", 0) != 200:
        return None
    # GitHub web endpoint returns JSON when Accept: application/json is honored
    try:
        data = resp.json()
        parsed = _parse_github_release_json(data, owner=owner, repo=repo)
        if parsed:
            return parsed
    except Exception:
        pass
    # Fallback: parse redirected URL .../releases/tag/vX.Y.Z
    final_url = str(getattr(resp, "url", "") or "")
    m = _TAG_IN_URL_RE.search(final_url)
    if not m:
        return None
    tag = m.group(1).strip()
    stable = is_stable_semver(tag)
    if not stable:
        return None
    return {
        "version": stable,
        "tag": tag,
        "url": release_tag_url(tag, owner=owner, repo=repo),
    }


def _fetch_jsdelivr_tags(http_get, url, owner, repo, timeout):
    """Query jsDelivr GitHub metadata CDN (accessible globally and in mainland China)."""
    resp = http_get(url, headers=_headers("application/json"), timeout=timeout)
    if getattr(resp, "status_code", 0) != 200:
        return None
    try:
        data = resp.json()
    except Exception:
        return None
    if not isinstance(data, dict):
        return None

    candidates = []
    versions = data.get("versions")
    if isinstance(versions, list):
        for entry in versions:
            raw_ver = entry.get("version") if isinstance(entry, dict) else entry
            stable = is_stable_semver(raw_ver)
            if stable:
                candidates.append((parse_semver(stable), stable))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    latest_ver = candidates[-1][1]
    tag = "v%s" % latest_ver
    return {
        "version": latest_ver,
        "tag": tag,
        "url": release_tag_url(tag, owner=owner, repo=repo),
    }


def build_sources(owner=GITHUB_OWNER, repo=GITHUB_REPO):
    """Ordered list of (source_name, fetcher, url): direct GitHub first, then CN-friendly mirrors."""
    api_url = "https://api.github.com/repos/%s/%s/releases/latest" % (owner, repo)
    web_url = "https://github.com/%s/%s/releases/latest" % (owner, repo)
    jsdelivr_url = "https://data.jsdelivr.com/v1/packages/gh/%s/%s" % (owner, repo)
    return [
        ("github_api", _fetch_github_api_latest, api_url),
        ("github_web", _fetch_github_web_latest, web_url),
        ("jsdelivr", _fetch_jsdelivr_tags, jsdelivr_url),
        ("gh_proxy", _fetch_github_api_latest, "https://gh-proxy.com/" + api_url),
        ("ghfast", _fetch_github_api_latest, "https://ghfast.top/" + api_url),
    ]


def check_for_update(
    current_version=__version__,
    owner=GITHUB_OWNER,
    repo=GITHUB_REPO,
    timeout=(4, 6),
    http_get=None,
    sources=None,
):
    """Synchronously check for a newer stable GitHub release.

    Returns a dict:
      {"version": "1.2.0", "tag": "v1.2.0", "url": "https://github.com/.../releases/tag/v1.2.0", "source": "..."}
    when a strictly newer stable version is confirmed, or None if already up to date or all
    sources fail. Never raises.
    """
    getter = http_get or requests.get
    source_list = sources if sources is not None else build_sources(owner=owner, repo=repo)

    for source_name, fetcher, url in source_list:
        try:
            result = fetcher(getter, url, owner, repo, timeout)
        except Exception:
            result = None
        if not result or not result.get("version"):
            continue
        latest_ver = result["version"]
        if is_newer_stable_version(latest_ver, current_version):
            return {
                "version": latest_ver,
                "tag": result.get("tag") or ("v%s" % latest_ver),
                "url": result.get("url") or GITHUB_RELEASES_URL,
                "source": source_name,
            }
        # Reached a valid source and confirmed current version is up-to-date (or newer)
        return None
    return None


def check_for_update_async(on_update, current_version=__version__, **kwargs):
    """Run check_for_update() on a daemon thread and invoke on_update(info) only if an update exists."""
    def _worker():
        try:
            info = check_for_update(current_version=current_version, **kwargs)
        except Exception:
            info = None
        if info and callable(on_update):
            try:
                on_update(info)
            except Exception:
                pass

    th = threading.Thread(target=_worker, daemon=True, name="UpdateChecker")
    th.start()
    return th
