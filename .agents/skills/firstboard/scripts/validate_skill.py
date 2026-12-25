#!/usr/bin/env python3
"""Offline validator for the FirstBoard Agent Skill (standard library only)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SKILL_DIR.parents[2]
SKILL_FILE = SKILL_DIR / "SKILL.md"
EXPECTED_NAME = "firstboard"
REQUIRED_TRIGGERS = [
    "FirstBoard",
    "一板成真",
    "短视频复刻PCB",
    "开源硬件匹配",
    "丝印签名",
    "BOM配单",
]
EXPECTED_COMMANDS = ["doctor", "run", "web"]
REQUIRED_REFERENCES = ["references/COMMANDS.md", "references/WEB_API.md"]
REQUIRED_RUST_FILES = [
    "Cargo.toml",
    "rust/crates/firstboard-core/src/lib.rs",
    "rust/crates/firstboard-eda/src/lib.rs",
    "rust/crates/firstboard-cli/src/main.rs",
    "rust/assets/workbench.html",
    "api/openapi.json",
    "scripts/firstboard_api_client.py",
    "docs/AGENT_API.md",
]


class ValidationError(Exception):
    pass


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def read_frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValidationError("SKILL.md must start with a YAML frontmatter delimiter '---'")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration as exc:
        raise ValidationError("SKILL.md frontmatter is missing its closing '---'") from exc

    data: dict[str, str] = {}
    i = 1
    while i < end:
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        match = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if not match:
            i += 1
            continue
        key, value = match.group(1), match.group(2).strip()
        if value in ("|", ">"):
            block: list[str] = []
            i += 1
            while i < end and (not lines[i].strip() or lines[i][0].isspace()):
                block.append(lines[i].strip())
                i += 1
            joiner = "\n" if value == "|" else " "
            data[key] = joiner.join(part for part in block if part)
            continue
        data[key] = _unquote(value)
        i += 1
    return data


def strip_code(text: str) -> str:
    text = re.sub(r"(?ms)^```.*?^```", "", text)
    return re.sub(r"`[^`\n]*`", "", text)


def extract_relative_links(text: str) -> list[str]:
    links: list[str] = []
    for match in re.finditer(r"!?\[[^\]]*\]\(([^)]+)\)", strip_code(text)):
        target = match.group(1).strip()
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1].strip()
        target = target.split()[0] if target else ""
        if not target or target.startswith("#"):
            continue
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
            continue
        links.append(target.split("#", 1)[0].split("?", 1)[0])
    return [link for link in links if link]


def validate_links(markdown_files: list[Path]) -> tuple[int, list[str]]:
    checked = 0
    skill_links: list[str] = []
    for md_file in markdown_files:
        text = md_file.read_text(encoding="utf-8-sig")
        for link in extract_relative_links(text):
            checked += 1
            if md_file == SKILL_FILE:
                skill_links.append(link.replace("\\", "/"))
            if Path(link).is_absolute() or link.startswith(("/", "\\")):
                raise ValidationError(f"{md_file.name}: absolute Markdown link is not portable: {link}")
            target = (md_file.parent / link).resolve()
            try:
                target.relative_to(SKILL_DIR.resolve())
            except ValueError as exc:
                raise ValidationError(f"{md_file.name}: link escapes skill directory: {link}") from exc
            if not target.exists():
                raise ValidationError(f"{md_file.name}: broken relative link: {link}")
    return checked, skill_links


def validate_command_exists(command: str) -> None:
    firstboard_py = PROJECT_ROOT / "firstboard.py"
    if not firstboard_py.is_file():
        raise ValidationError(f"CLI entry not found: {firstboard_py}")
    proc = subprocess.run(
        [sys.executable, str(firstboard_py), command, "--help"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        raise ValidationError(
            f"CLI command '{command}' is unavailable"
            + (f": {detail[-1]}" if detail else "")
        )


def main() -> int:
    try:
        text = SKILL_FILE.read_text(encoding="utf-8-sig")
        frontmatter = read_frontmatter(text)
        name = frontmatter.get("name", "").strip()
        description = frontmatter.get("description", "").strip()

        if name != EXPECTED_NAME:
            raise ValidationError(f"frontmatter name must be '{EXPECTED_NAME}', got '{name}'")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or len(name) > 64:
            raise ValidationError("frontmatter name must be lowercase hyphen-case, at most 64 characters")
        if not description:
            raise ValidationError("frontmatter description is required")
        if len(description) > 1024:
            raise ValidationError(f"frontmatter description is too long: {len(description)} > 1024")
        if re.match(r"^(?:I|You|We)\b", description, flags=re.I) or "你可以" in description:
            raise ValidationError("frontmatter description must be written in the third person")
        if not any(marker in description for marker in ("用于", "Use when", "This skill")):
            raise ValidationError("frontmatter description should state when the skill is used")

        line_count = len(text.splitlines())
        if line_count > 500:
            raise ValidationError(f"SKILL.md is too long for progressive disclosure: {line_count} lines")

        normalized_skill = re.sub(r"\s+", "", (description + "\n" + text).lower())
        missing_triggers = [
            trigger for trigger in REQUIRED_TRIGGERS if trigger.lower() not in normalized_skill
        ]
        if missing_triggers:
            raise ValidationError("missing trigger coverage: " + ", ".join(missing_triggers))

        markdown_files = sorted(SKILL_DIR.rglob("*.md"))
        link_count, skill_links = validate_links(markdown_files)
        for reference in REQUIRED_REFERENCES:
            ref_path = SKILL_DIR / reference
            if not ref_path.is_file():
                raise ValidationError(f"required reference is missing: {reference}")
            if reference not in skill_links:
                raise ValidationError(f"SKILL.md must link to {reference}")

        for command in EXPECTED_COMMANDS:
            validate_command_exists(command)
        for relative in REQUIRED_RUST_FILES:
            if not (PROJECT_ROOT / relative).is_file():
                raise ValidationError(f"required Rust implementation file is missing: {relative}")

        print("[PASS] frontmatter: name, third-person description, trigger coverage")
        print(f"[PASS] progressive disclosure: SKILL.md has {line_count} lines")
        print(f"[PASS] relative links: {link_count} checked across {len(markdown_files)} Markdown files")
        print(f"[PASS] required references: {', '.join(REQUIRED_REFERENCES)}")
        print(f"[PASS] CLI subcommands available: {', '.join(EXPECTED_COMMANDS)}")
        print("[PASS] Rust workspace and native workbench files present")
        print("FirstBoard skill validation passed.")
        return 0
    except (ValidationError, OSError, subprocess.SubprocessError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
