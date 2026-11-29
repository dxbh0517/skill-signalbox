# Changelog

All notable changes to this project are documented here. Format:
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[SemVer](https://semver.org/).

## [0.2.0] - 2026-11-28

### Added
- `skill.json` hub metadata, `evals/triggers.json` trigger evals and the
  vendored `tools/check_skill.py` validator, run in CI.
- Harness notes table in SKILL.md with Claude Code, Codex and Cursor
  fallbacks for every T3 Code tool.
- Inlined "full send" / "full stop" meanings, PR description and
  declined-review-reply rules, so the skill runs on its own.
- Optional hand-offs to `ship`, `pr-triage` and `council` when installed.

### Changed
- Repository renamed to `dxbh0517/skill-signalbox`; all URLs updated.
- Description sharpened with should/should-not trigger cues; keeps the
  "orchestrate", "conduct" and "conductor" triggers (formerly conductor).
- Brief files go to the scratchpad or `${TMPDIR:-/tmp}/signalbox/`.

## [0.1.0] - 2026-11-26

### Added
- First release: `usage`, `route`, `delegate`, `mark`, `install`, `doctor`
  and `config` commands; agent skill; PyPI release workflow.
