"""Versioned prompt files. Each .md starts with a `version:` front-matter line."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

DIR = Path(__file__).parent


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    text: str


@cache
def load(name: str) -> Prompt:
    raw = (DIR / f"{name}.md").read_text(encoding="utf-8")
    m = re.match(r"^---\s*\nversion:\s*(\S+)\s*\n---\s*\n", raw)
    if not m:
        raise ValueError(f"prompt {name}.md is missing its version header")
    return Prompt(name=name, version=m.group(1), text=raw[m.end():].strip())
