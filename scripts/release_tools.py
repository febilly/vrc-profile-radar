#!/usr/bin/env python3
"""Release helper utilities for version detection, changelog parsing, and CI checks.

Subcommands:
  check   Validate version.py SemVer format and matching non-empty CHANGELOG.md section.
  detect  Compare version.py against existing git v* tags to decide whether to publish.
  notes   Extract the Markdown release notes for a version from CHANGELOG.md.
"""
import argparse
import ast
import json
import os
import re
import subprocess
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_VERSION_FILE = os.path.join(ROOT_DIR, "version.py")
DEFAULT_CHANGELOG_FILE = os.path.join(ROOT_DIR, "CHANGELOG.md")

SEMVER_RE = re.compile(
    r"^v?(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)

CHANGELOG_HEADING_RE = re.compile(
    r"^##\s+\[?v?(?P<version>\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\]?(?:\s+.*)?$"
)


def parse_version(raw):
    """Parse a SemVer string into a comparable tuple following SemVer 2.0.0 precedence.

    Returns (major, minor, patch, is_final, prerelease_key) where is_final is 1 for
    stable releases and 0 for pre-releases so 1.0.0 > 1.0.0-rc.1.
    Raises ValueError if raw is not valid SemVer.
    """
    text = str(raw or "").strip()
    m = SEMVER_RE.match(text)
    if not m:
        raise ValueError("Invalid SemVer version: %r" % (raw,))
    major = int(m.group("major"))
    minor = int(m.group("minor"))
    patch = int(m.group("patch"))
    pre = m.group("prerelease")
    if not pre:
        return (major, minor, patch, 1, ())
    pre_parts = []
    for part in pre.split("."):
        if part.isdigit():
            # Numeric identifiers always have lower precedence than non-numeric (SemVer 11.4.3)
            pre_parts.append((0, int(part), ""))
        else:
            pre_parts.append((1, 0, part))
    return (major, minor, patch, 0, tuple(pre_parts))


def is_prerelease(raw):
    return parse_version(raw)[3] == 0


def read_version(version_file=DEFAULT_VERSION_FILE):
    """Read __version__ string from version.py via AST (no side effects)."""
    with open(version_file, "r", encoding="utf-8") as f:
        source = f.read()
    tree = ast.parse(source, filename=version_file)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__version__":
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        ver = node.value.value.strip()
                        parse_version(ver)  # validate SemVer
                        if ver.startswith("v"):
                            raise ValueError("__version__ in version.py must not include leading 'v': %r" % ver)
                        return ver
    raise ValueError("Could not find string assignment __version__ in %s" % version_file)


def extract_release_notes(version, changelog_file=DEFAULT_CHANGELOG_FILE):
    """Extract the Markdown body for `version` (e.g. '1.0.0') from CHANGELOG.md.

    Returns the trimmed section text, or None if the heading is not found.
    """
    target = str(version or "").strip().lstrip("v")
    if not os.path.isfile(changelog_file):
        return None
    with open(changelog_file, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()

    capturing = False
    collected = []
    for line in lines:
        if line.startswith("## "):
            m = CHANGELOG_HEADING_RE.match(line.strip())
            if capturing:
                break
            if m and m.group("version") == target:
                capturing = True
                continue
        elif capturing:
            collected.append(line)

    if not capturing:
        return None
    body = "\n".join(collected).strip()
    return body


def list_git_version_tags(repo_dir=ROOT_DIR):
    """Return all git tags matching v* in the repository."""
    proc = subprocess.run(
        ["git", "tag", "-l", "v*"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def detect_upgrade(current_version, tags, force=False):
    """Determine whether `current_version` represents a version upgrade over `tags`.

    Returns a dict with keys:
      should_release (bool), version (str), tag (str), is_prerelease (bool),
      latest_tag (str), reason (str)
    """
    cur_key = parse_version(current_version)
    tag_name = "v%s" % current_version
    pre = cur_key[3] == 0

    valid_tags = []
    for t in tags:
        try:
            valid_tags.append((parse_version(t), t))
        except ValueError:
            continue
    valid_tags.sort(key=lambda item: item[0])
    latest_key, latest_tag = valid_tags[-1] if valid_tags else (None, "")

    if tag_name in set(tags):
        if force:
            return {
                "should_release": True,
                "version": current_version,
                "tag": tag_name,
                "is_prerelease": pre,
                "latest_tag": latest_tag,
                "reason": "Forced release for existing tag %s" % tag_name,
            }
        return {
            "should_release": False,
            "version": current_version,
            "tag": tag_name,
            "is_prerelease": pre,
            "latest_tag": latest_tag,
            "reason": "Tag %s already exists; skipping release" % tag_name,
        }

    if latest_key is None:
        return {
            "should_release": True,
            "version": current_version,
            "tag": tag_name,
            "is_prerelease": pre,
            "latest_tag": "",
            "reason": "Initial release %s (no previous version tags found)" % tag_name,
        }

    if cur_key > latest_key:
        return {
            "should_release": True,
            "version": current_version,
            "tag": tag_name,
            "is_prerelease": pre,
            "latest_tag": latest_tag,
            "reason": "Version upgraded from %s to %s" % (latest_tag, tag_name),
        }

    if force:
        return {
            "should_release": True,
            "version": current_version,
            "tag": tag_name,
            "is_prerelease": pre,
            "latest_tag": latest_tag,
            "reason": "Forced release for %s (latest tag is %s)" % (tag_name, latest_tag),
        }

    return {
        "should_release": False,
        "version": current_version,
        "tag": tag_name,
        "is_prerelease": pre,
        "latest_tag": latest_tag,
        "reason": "Version %s is not newer than latest tag %s; skipping release" % (tag_name, latest_tag),
    }


def _write_github_output(path, mapping):
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        for k, v in mapping.items():
            if isinstance(v, bool):
                val = "true" if v else "false"
            else:
                val = str(v).replace("\r", " ").replace("\n", " ")
            f.write("%s=%s\n" % (k, val))


def cmd_check(args):
    try:
        ver = read_version(args.version_file)
    except Exception as exc:
        print("[release check FAILED] %s" % exc, file=sys.stderr)
        return 1

    notes = extract_release_notes(ver, args.changelog)
    if notes is None:
        print(
            "[release check FAILED] CHANGELOG.md is missing section '## [%s] - YYYY-MM-DD'." % ver,
            file=sys.stderr,
        )
        return 1
    if not notes.strip():
        print(
            "[release check FAILED] CHANGELOG.md section for %s is empty." % ver,
            file=sys.stderr,
        )
        return 1

    print("[release check OK] version=%s, CHANGELOG.md section found (%d chars)." % (ver, len(notes)))
    return 0


def cmd_detect(args):
    ver = read_version(args.version_file)
    tags = list_git_version_tags(args.repo_dir)
    info = detect_upgrade(ver, tags, force=args.force)
    _write_github_output(args.github_output, info)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def cmd_notes(args):
    ver = args.version or read_version(args.version_file)
    notes = extract_release_notes(ver, args.changelog)
    has_notes = bool(notes and notes.strip())
    if not has_notes:
        if args.strict:
            print(
                "[release notes FAILED] Missing or empty CHANGELOG.md section for version %s" % ver,
                file=sys.stderr,
            )
            return 1
        print(
            "[release notes WARN] No CHANGELOG.md entry found for %s; caller may fall back to auto-generated notes."
            % ver,
            file=sys.stderr,
        )
        body = ""
    else:
        body = notes.strip() + "\n"

    _write_github_output(args.github_output, {"has_notes": has_notes})
    if args.output:
        parent = os.path.dirname(os.path.abspath(args.output))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(body)
    elif body:
        sys.stdout.write(body)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Version & release notes helper for CI.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Validate version.py and CHANGELOG.md consistency.")
    p_check.add_argument("--version-file", default=DEFAULT_VERSION_FILE)
    p_check.add_argument("--changelog", default=DEFAULT_CHANGELOG_FILE)
    p_check.set_defaults(func=cmd_check)

    p_detect = sub.add_parser("detect", help="Detect whether version.py was upgraded beyond git v* tags.")
    p_detect.add_argument("--version-file", default=DEFAULT_VERSION_FILE)
    p_detect.add_argument("--repo-dir", default=ROOT_DIR)
    p_detect.add_argument("--force", action="store_true")
    p_detect.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT", ""))
    p_detect.set_defaults(func=cmd_detect)

    p_notes = sub.add_parser("notes", help="Extract release notes for a version from CHANGELOG.md.")
    p_notes.add_argument("--version", default="")
    p_notes.add_argument("--version-file", default=DEFAULT_VERSION_FILE)
    p_notes.add_argument("--changelog", default=DEFAULT_CHANGELOG_FILE)
    p_notes.add_argument("--output", default="")
    p_notes.add_argument("--strict", action="store_true")
    p_notes.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT", ""))
    p_notes.set_defaults(func=cmd_notes)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
