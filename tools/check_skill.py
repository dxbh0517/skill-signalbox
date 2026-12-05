#!/usr/bin/env python3
"""Validate a dxbh skill repo. Vendored verbatim into every skill-<name> repo.

Usage: python3 tools/check_skill.py [repo_dir]
Exit 0 when clean, 1 with one line per problem.
"""
import json
import re
import sys
from pathlib import Path

CATEGORIES = {"orchestration", "pr-flow", "review", "design", "qa", "setup", "ops", "content", "meta"}
HARNESSES = {"claude-code", "codex", "cursor", "t3-code"}
UNPUBLISHED = ["file-pr", "babysit-pr", "leaving-pr-comments", "full-stop", "full-send", "sol-loop", "conductor"]
MACHINE_PATHS = re.compile(r"(/home/[a-z]|/run/media/|/Users/[A-Za-z]|~/work/)")
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        return None
    out, key = {}, None
    for line in m.group(1).splitlines():
        kv = re.match(r"^([A-Za-z_-]+):\s*(.*)$", line)
        if kv:
            key, val = kv.group(1), kv.group(2).strip()
            out[key] = "" if val in (">-", ">", "|", "|-") else val.strip("'\"")
        elif key and line.startswith((" ", "\t")):
            out[key] = (out[key] + " " + line.strip()).strip()
    return out


def check(repo):
    problems = []
    add = problems.append
    skills = sorted(p for p in (repo / "skills").glob("*/SKILL.md"))
    if len(skills) != 1:
        add(f"expected exactly one skills/<name>/SKILL.md, found {len(skills)}")
        return problems
    skill_md = skills[0]
    name = skill_md.parent.name
    text = skill_md.read_text()
    fm = frontmatter(text)
    if fm is None:
        add(f"{skill_md}: missing YAML frontmatter")
    else:
        if fm.get("name") != name:
            add(f"{skill_md}: frontmatter name {fm.get('name')!r} != folder {name!r}")
        desc = fm.get("description", "")
        if not desc:
            add(f"{skill_md}: empty description")
        elif len(desc) > 1024:
            add(f"{skill_md}: description is {len(desc)} chars (max 1024)")

    # Links inside the skill folder must resolve.
    for md in skill_md.parent.rglob("*.md"):
        body = md.read_text()
        for target in LINK.findall(body):
            if re.match(r"^[a-z]+:", target):
                continue
            if not (md.parent / target).exists():
                add(f"{md.relative_to(repo)}: broken link {target}")
        for i, line in enumerate(body.splitlines(), 1):
            if MACHINE_PATHS.search(line):
                add(f"{md.relative_to(repo)}:{i}: machine-specific path")
            for dep in UNPUBLISHED:
                if re.search(rf"(?<![\w-])`{re.escape(dep)}`(?![\w-])", line) and "unpublished" not in line:
                    add(f"{md.relative_to(repo)}:{i}: references unpublished skill `{dep}`; inline it")

    meta_path = repo / "skill.json"
    if not meta_path.exists():
        add("skill.json missing")
    else:
        try:
            meta = json.loads(meta_path.read_text())
        except ValueError as e:
            add(f"skill.json: invalid JSON ({e})")
            meta = {}
        for key in ("name", "title", "tagline", "category", "version", "harnesses", "requires", "triggers"):
            if key not in meta:
                add(f"skill.json: missing {key}")
        if meta.get("name") not in (None, name):
            add(f"skill.json: name {meta.get('name')!r} != {name!r}")
        if len(meta.get("tagline", "")) > 100:
            add("skill.json: tagline over 100 chars")
        if meta.get("category") and meta["category"] not in CATEGORIES:
            add(f"skill.json: unknown category {meta['category']!r}")
        bad = set(meta.get("harnesses", [])) - HARNESSES
        if bad:
            add(f"skill.json: unknown harnesses {sorted(bad)}")
        if not re.match(r"^\d+\.\d+\.\d+$", str(meta.get("version", ""))):
            add("skill.json: version must be semver x.y.z")
        if not 2 <= len(meta.get("triggers", [])) <= 6:
            add("skill.json: triggers must list 2-6 phrases")

    evals = repo / "evals" / "triggers.json"
    if not evals.exists():
        add("evals/triggers.json missing")
    else:
        try:
            ev = json.loads(evals.read_text())
            for key in ("should_trigger", "should_not_trigger"):
                if len(ev.get(key, [])) < 8:
                    add(f"evals/triggers.json: {key} needs at least 8 prompts")
            overlap = set(ev.get("should_trigger", [])) & set(ev.get("should_not_trigger", []))
            if overlap:
                add(f"evals/triggers.json: prompts in both lists: {sorted(overlap)}")
        except ValueError as e:
            add(f"evals/triggers.json: invalid JSON ({e})")

    for f in ("README.md", "LICENSE", "CHANGELOG.md", ".github/workflows/ci.yml"):
        if not (repo / f).exists():
            add(f"{f} missing")
    return problems


def main():
    repo = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    problems = check(repo)
    for p in problems:
        print(p)
    if not problems:
        print("ok")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
