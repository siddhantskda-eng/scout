"""The email rule: every founder email is first_name@domain. Pure functions, no network."""

from __future__ import annotations

import re
import unicodedata

from scout.connectors.web.extract import registrable_domain

RULE = "first_name@domain"

_HONORIFICS = {"dr", "mr", "mrs", "ms", "miss", "prof", "sir", "dato", "datuk", "tan sri",
               "sheikh", "eng"}


def normalize_token(text: str) -> str:
    """NFKD, drop accents, lowercase, keep [a-z0-9]: 'José' -> 'jose', 'Jean-Luc' -> 'jeanluc'."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", ascii_text.lower())


def _tokens(name: str) -> list[str]:
    words = [w for w in re.split(r"\s+", name.strip()) if w]
    while words and normalize_token(words[0]) in _HONORIFICS:
        words = words[1:]
    return words


def first_name(full_name: str, given_name: str | None = None) -> str:
    """The local part of the address.

    The given name wins when every one of its words appears in the full name: this covers
    family-name-first names ('Tan Wei Ming', given 'Wei Ming' -> 'weiming') and multi-part
    given names ('Wei Ling Tan', given 'Wei Ling' -> 'weiling'). Otherwise the first word
    of the full name is used, so a given name not backed by the full name is ignored.
    """
    full = _tokens(full_name)
    full_norm = [normalize_token(w) for w in full]
    if given_name:
        given = [normalize_token(w) for w in _tokens(given_name)]
        given = [g for g in given if g]
        if given and all(g in full_norm for g in given):
            return "".join(given)
    for tok in full_norm:
        if tok:
            return tok
    return ""


def email_domain(company_domain: str) -> str | None:
    """Registrable domain of the company website: 'www.acme.sg' -> 'acme.sg'."""
    return registrable_domain(company_domain)


def address(
    full_name: str, given_name: str | None, company_domain: str, *, local: str | None = None
) -> str | None:
    """`local` is a first name already computed by `first_name` (stored on the person)."""
    local = normalize_token(local) if local else first_name(full_name, given_name)
    domain = email_domain(company_domain)
    if not local or not domain:
        return None
    return f"{local}@{domain}"
