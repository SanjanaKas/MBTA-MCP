"""Turning how people say things ("park st", "the B line", "inbound") into API ids.

This is the part of the server that lets the model pass through a user's words
verbatim instead of having to know that Park Street is ``place-pktrm``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from difflib import SequenceMatcher
from typing import TypeVar

from .models import Route

T = TypeVar("T")

# Token-level expansions applied to both the query and the candidate names.
_ABBREVIATIONS = {
    "st": "street",
    "sq": "square",
    "ave": "avenue",
    "av": "avenue",
    "ctr": "center",
    "cntr": "center",
    "ctre": "center",
    "sta": "station",
    "stn": "station",
    "rd": "road",
    "hwy": "highway",
    "pkwy": "parkway",
    "blvd": "boulevard",
    "pl": "place",
    "hts": "heights",
    "govt": "government",
    "gov": "government",
    "univ": "university",
    "mass": "massachusetts",
    "comm": "commonwealth",
    "opp": "opposite",
}

# Whole-phrase nicknames Bostonians actually use.
_ALIASES = {
    "dtx": "downtown crossing",
    "dtc": "downtown crossing",
    "gc": "government center",
    "bc": "boston college",
    "bu": "boston university",
    "mit": "kendall mit",
    "mgh": "charles mgh",
    "jfk": "jfk umass",
    "umass": "jfk umass",
    "logan": "airport",
    "southie": "broadway",
    "nubian square": "nubian",
    "dudley": "nubian",
}

_FILLER = {"the", "stop", "station", "t", "mbta"}


def normalize(text: str) -> str:
    text = text.lower().replace("&", " and ").replace("@", " at ")
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    if text in _ALIASES:
        text = _ALIASES[text]
    tokens = [_ABBREVIATIONS.get(t, t) for t in text.split()]
    return " ".join(tokens)


def _core(text: str) -> str:
    """Normalized text with filler words removed, for comparison."""
    tokens = [t for t in normalize(text).split() if t not in _FILLER]
    return " ".join(tokens) or normalize(text)


def score(query: str, name: str) -> float:
    """0-100 similarity between what the user typed and a candidate name.

    Scored on both the full normalized text and with filler words ("station") removed,
    so "south sta" and "south staton" both find South Station.
    """
    return max(_score(_core(query), _core(name)), _score(normalize(query), normalize(name)))


def _score(q: str, n: str) -> float:
    if not q or not n:
        return 0.0
    if q == n:
        return 100.0
    if n.startswith(q + " ") or n.startswith(q):
        return 90.0 - min(len(n) - len(q), 20) * 0.25
    q_tokens, n_tokens = q.split(), n.split()
    if all(any(nt.startswith(qt) for nt in n_tokens) for qt in q_tokens):
        return 80.0 - min(len(n_tokens) - len(q_tokens), 10)
    if q in n:
        return 70.0
    return SequenceMatcher(None, q, n).ratio() * 65.0


def best_matches(
    query: str,
    items: Iterable[T],
    key: Callable[[T], str | Iterable[str]],
    limit: int = 5,
    min_score: float = 40.0,
) -> list[tuple[T, float]]:
    """Rank ``items`` by how well any of their names match ``query``."""
    scored = []
    for item in items:
        names = key(item)
        if isinstance(names, str):
            names = [names]
        s = max((score(query, n) for n in names), default=0.0)
        if s >= min_score:
            scored.append((item, s))
    scored.sort(key=lambda pair: -pair[1])
    return scored[:limit]


# ---------------------------------------------------------------------- routes


def route_aliases(route: Route) -> set[str]:
    names = {route.id, route.display_name, route.long_name, route.short_name}
    if route.id.startswith("Green-"):
        b = route.short_name or route.id.removeprefix("Green-")
        names |= {f"green {b}", f"{b} line", f"{b} branch", f"green line {b} branch"}
    if route.type == 3:
        names |= {f"bus {route.short_name}", f"route {route.short_name}"}
        if route.short_name.startswith("SL"):
            names |= {f"silver line {route.short_name[2:]}", f"silver {route.short_name[2:]}"}
    if route.id.startswith("CR-"):
        base = route.long_name.removesuffix(" Line")
        names |= {base, route.id.removeprefix("CR-"), *base.split("/")}
    if route.id.startswith("Boat-"):
        names |= {route.id.removeprefix("Boat-"), f"ferry {route.id.removeprefix('Boat-')}"}
    return {normalize(n) for n in names if n}


# Generic names that mean "every route in this family".
_FAMILIES: dict[str, Callable[[Route], bool]] = {
    "green": lambda r: r.id.startswith("Green-"),
    "green line": lambda r: r.id.startswith("Green-"),
    "silver": lambda r: r.short_name.startswith("SL"),
    "silver line": lambda r: r.short_name.startswith("SL"),
    "sl": lambda r: r.short_name.startswith("SL"),
    "commuter rail": lambda r: r.type == 2,
    "ferry": lambda r: r.type == 4,
    "subway": lambda r: r.type in (0, 1),
}


def resolve_routes(query: str, routes: Iterable[Route]) -> list[Route]:
    """Map 'Red', 'red line', 'B', 'Green', 'bus 1', 'Worcester' → matching routes.

    Exact alias hits win (so '1' is Bus 1, never 'SL1'); family names like 'Green'
    expand to every branch; otherwise fall back to the best fuzzy match.
    """
    routes = list(routes)
    q = normalize(query)
    q_core = re.sub(r"\b(line|route|train)\b", "", q).strip() or q
    for key in (q, q_core):
        if key in _FAMILIES:
            return [r for r in routes if _FAMILIES[key](r)]
    exact = [r for r in routes if q in route_aliases(r) or q_core in route_aliases(r)]
    if exact:
        return exact
    ranked = best_matches(query, routes, key=lambda r: route_aliases(r), limit=3, min_score=60)
    if not ranked:
        return []
    top = ranked[0][1]
    return [r for r, s in ranked if s >= top - 0.01]


# ---------------------------------------------------------------------- directions

_DIRECTION_WORDS = {
    "north": "north",
    "northbound": "north",
    "south": "south",
    "southbound": "south",
    "east": "east",
    "eastbound": "east",
    "west": "west",
    "westbound": "west",
    "inbound": "inbound",
    "in": "inbound",
    "outbound": "outbound",
    "out": "outbound",
}


# Lines whose GTFS directions are compass points but riders still say in/outbound
# (toward or away from downtown). Red and Orange run through downtown, so "inbound"
# there depends on where you are; we don't guess.
_INBOUND_COMPASS = {"Green-": ("east", "west"), "Blue": ("west", "east")}


def resolve_direction(text: str, route: Route) -> int | None:
    """Map 'northbound', 'inbound', 'to Alewife', 'Braintree' → a direction_id for ``route``."""
    q = normalize(text)
    q = re.sub(r"^(to|toward|towards|heading|going)\s+", "", q).strip()
    word = _DIRECTION_WORDS.get(q)
    if word:
        names = [normalize(n) for n in route.direction_names]
        if word in ("inbound", "outbound") and word not in names:
            for prefix, (inbound, outbound) in _INBOUND_COMPASS.items():
                if route.id.startswith(prefix):
                    word = inbound if word == "inbound" else outbound
        if word in names:
            return names.index(word)
    for i, dest in enumerate(route.direction_destinations):
        if not dest:
            continue
        parts = [dest, *re.split(r"[/,]| or ", dest)]
        if any(score(q, p) >= 80 for p in parts if p.strip()):
            return i
    return None
