"""Entity resolution helpers: company-name normalization and fuzzy matching."""

from __future__ import annotations

import re
import unicodedata

from rapidfuzz import fuzz

FUZZY_MIN_SCORE = 92

_SUFFIXES = [
    "private limited", "pte. ltd.", "pte ltd", "pte. ltd", "pte", "sdn bhd",
    "fz-llc", "fz llc", "fzllc", "fz-co", "fzco", "fze", "dmcc", "llc", "l.l.c.",
    "limited", "ltd.", "ltd", "inc.", "inc", "corp.", "corp", "co.", "gmbh", "plc",
]
_SUFFIX_RE = re.compile(
    r"(?:[\s,]+(?:" + "|".join(re.escape(s) for s in _SUFFIXES) + r"))+\s*$", re.IGNORECASE
)


_PAREN_RE = re.compile(r"\s*\([^)]*\)")
_KEEP_UPPER = {"AI", "AR", "VR", "HR", "IT", "UK", "US", "UAE", "SG", "MENA", "APAC", "SEA"}


def _base_name(name: str) -> str:
    """Drop parentheticals ('(Singapore)', '(S)') and legal suffixes."""
    text = _PAREN_RE.sub("", name).strip()
    return _SUFFIX_RE.sub("", text).strip(" ,.")


def normalize_company_name(name: str) -> str:
    """'Acme Pay Pte. Ltd.' -> 'acmepay'; 'AIRWALLEX (SINGAPORE) PTE. LTD.' -> 'airwallex'."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", _base_name(text).lower())


def display_company_name(name: str) -> str:
    """A registry-style name made readable: 'OPH HEALTH PTE. LTD.' -> 'OPH Health'.

    Names that are not all upper case are kept as written, minus legal suffixes."""
    base = _base_name(name) or name.strip()
    if base != base.upper():
        return base
    words = []
    for w in base.split():
        letters = re.sub(r"[^A-Za-z]", "", w)
        keep = len(letters) <= 3 or letters in _KEEP_UPPER
        words.append(w if keep else w.capitalize())
    return " ".join(words)


def same_company(a: str, b: str) -> bool:
    na, nb = normalize_company_name(a), normalize_company_name(b)
    if not na or not nb:
        return False
    return na == nb or fuzz.ratio(na, nb) >= FUZZY_MIN_SCORE
