# Project Agent Rules

## Version Bump & Release Notes (Required)

1. **Single source of truth**: The application version is defined in `version.py` as `__version__ = "X.Y.Z"` (SemVer, without a leading `v`).
2. **Always include release notes in `CHANGELOG.md` when bumping the version**:
   - Whenever you upgrade `__version__` in `version.py`, you **MUST** add a matching release notes section for that exact version at the top of `CHANGELOG.md` (above previous versions) in the same change/commit.
   - Use the exact heading format `## [X.Y.Z] - YYYY-MM-DD`:

     ```markdown
     ## [1.1.0] - 2026-12-15

     ### Added
     - Short, user-facing description of new features.

     ### Fixed
     - Short, user-facing description of bug fixes.
     ```

3. **How CI consumes release notes**:
   - When a commit upgrading `version.py` (higher SemVer than existing `v*` tags) is pushed to `main`, `.github/workflows/release.yml` automatically triggers.
   - The workflow runs `scripts/release_tools.py notes --version <X.Y.Z>` to extract the exact `## [X.Y.Z]` section from `CHANGELOG.md` as the GitHub Release body, builds the standalone Windows `.exe` via `scripts/build_exe.py`, and publishes tag `vX.Y.Z` with the `.exe` and `SHA256SUMS.txt`.
4. **Validation before finishing a version bump**:
   - Run `python scripts/release_tools.py check` and ensure it exits `0` (verifies `version.py` SemVer format and a matching non-empty `CHANGELOG.md` section).

## Localization & Verification

- Keep `locales/en.json`, `locales/zh.json`, `locales/ja.json`, and `locales/ko.json` in sync whenever adding or modifying UI strings, and run `python scripts/check_i18n.py`.
- Run `python selfcheck.py` after modifying Python code.
