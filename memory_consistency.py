"""A cheap, repeatable check for contradictions between a character's initial memories.

Card #398 writes the 30 initial memories in pieces, all following one shared life
outline. Master Frank's rule: if contradictions between memories rise compared
with the single long answer, go back to it (REALITAS_INITIAL_MEMORY_PIECES=1).
This module counts them without any AI call, so the same memories always give the
same count. It looks for three kinds:

- one person, two names: a role a character has only one of (mother, father,
  wife, husband) is given different first names in different places;
- an only child with a brother or sister;
- two different places named as where the character grew up or was born.

It is a heuristic: it finds the plain cases, and misses contradictions it has no
pattern for. Compare counts over several starts of each kind, not one start.

    python3 -m memory_consistency created_memories.json [more.json ...]

reads JSON shaped like the memories (category -> list of {"content": ...}), or a
list of memories, and prints the count for each file.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List

# Roles a person has only one of, and the words that name them.
SINGLE_ROLES = {
    "mother": "mother", "mom": "mother", "mum": "mother", "mama": "mother",
    "father": "father", "dad": "father", "papa": "father",
    "wife": "wife", "husband": "husband",
}
_OWNERS = r"(?:[Mm]y|[Oo]ur|[Yy]our)"
_ROLE_WORDS = "|".join(sorted(SINGLE_ROLES, key=len, reverse=True))
_NAME = r"([A-Z][a-z'\-]+(?:\s+[A-Z][a-z'\-]+)?)"
# "my mother Hana", "your father, Josef"
_ROLE_THEN_NAME = re.compile(rf"\b{_OWNERS}\s+(?:late\s+)?({_ROLE_WORDS})\b,?\s+{_NAME}")
# "Hana, my mother", "Josef, your late father"
_NAME_THEN_ROLE = re.compile(rf"{_NAME},\s+{_OWNERS}\s+(?:late\s+)?({_ROLE_WORDS})\b")
_ONLY_CHILD = re.compile(r"\bonly\s+child\b", re.IGNORECASE)
_SIBLING = re.compile(rf"\b{_OWNERS}\s+(?:(?:older|younger|little|big|elder|baby|twin)\s+)?(?:brothers?|sisters?|siblings?)\b",
                      re.IGNORECASE)
_GREW_UP = re.compile(r"\b(?:grew\s+up|was\s+born|were\s+born|born\s+and\s+raised)\s+in\s+(?:the\s+)?"
                      r"([A-Z][\w'\-]+(?:\s+[A-Z][\w'\-]+)*)")
# Capitalised words that are not names (sentence starters and the like).
_NOT_NAMES = {"The", "A", "An", "And", "But", "When", "After", "Before", "That", "This", "She", "He",
              "They", "It", "Her", "His", "Their", "Our", "My", "Your", "We", "You", "I", "Who", "Whose",
              "Then", "There", "Once", "Every", "Even", "Still", "Now", "Years", "Later"}


def memory_texts(memories: Any) -> List[str]:
    """The text of every memory in a {category: [memory, ...]} dict, a list, or a single string."""
    if memories is None:
        return []
    if isinstance(memories, str):
        return [memories] if memories.strip() else []
    if isinstance(memories, dict):
        if "content" in memories or "description" in memories:
            text = memories.get("content") or memories.get("description") or ""
            return [str(text)] if str(text).strip() else []
        out: List[str] = []
        for value in memories.values():
            out.extend(memory_texts(value))
        return out
    if isinstance(memories, (list, tuple)):
        out = []
        for value in memories:
            out.extend(memory_texts(value))
        return out
    return []


def _first_name(name: str) -> str:
    """The first word of a name that is not a sentence starter ("Then Hana" -> "Hana"); "" if none."""
    for word in name.split():
        if word not in _NOT_NAMES:
            return word
    return ""


def find_contradictions(memories: Any) -> List[str]:
    """One short line per contradiction found between the memories; empty when none is found."""
    texts = memory_texts(memories)
    found: List[str] = []

    names: Dict[str, Dict[str, str]] = {}
    for text in texts:
        pairs = [(m.group(1), m.group(2)) for m in _ROLE_THEN_NAME.finditer(text)]
        pairs += [(m.group(2), m.group(1)) for m in _NAME_THEN_ROLE.finditer(text)]
        for role_word, name in pairs:
            first = _first_name(name)
            if not first:
                continue
            role = SINGLE_ROLES[role_word.lower()]
            names.setdefault(role, {}).setdefault(first.lower(), first)
    for role in sorted(names):
        if len(names[role]) > 1:
            found.append(f"{role} has more than one name: {', '.join(sorted(names[role].values()))}")

    if any(_ONLY_CHILD.search(t) for t in texts) and any(_SIBLING.search(t) for t in texts):
        found.append("an only child, but a brother or sister is mentioned")

    places: Dict[str, str] = {}
    for text in texts:
        for match in _GREW_UP.finditer(text):
            place = match.group(1).strip()
            if place.split()[0] in _NOT_NAMES:
                continue
            places.setdefault(place.lower(), place)
    if len(places) > 1:
        found.append(f"grew up or was born in more than one place: {', '.join(sorted(places.values()))}")

    return found


def count_contradictions(memories: Any) -> int:
    return len(find_contradictions(memories))


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: Iterable[str] = None) -> int:
    paths = list(sys.argv[1:] if argv is None else argv)
    if not paths:
        print("usage: python3 -m memory_consistency <memories.json> [more.json ...]")
        return 2
    for name in paths:
        found = find_contradictions(_load(Path(name)))
        print(f"{name}: {len(found)} possible contradiction(s)")
        for line in found:
            print(f"  - {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
