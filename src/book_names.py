# SPDX-License-Identifier: GPL-2.0-only
"""Offline book display names, keyed by stable GetBible book number."""

import json
from pathlib import Path


def _language_key(tag: str) -> str:
    # Keep script and region subtags intact when matching edition languages.
    return tag.strip().replace("_", "-").casefold()


class BookNameCatalog:
    """Read the curated tables once and select names per book for each module."""

    def __init__(self, conf_dir: str | Path | None):
        self._editions: dict[str, dict[str, str]] = {}
        self._languages: dict[str, dict[str, str]] = {}
        if conf_dir is None:
            return

        root = Path(conf_dir)
        for path in root.glob("books_*.json"):
            edition = path.stem.removeprefix("books_")
            names = json.loads(path.read_text(encoding="utf-8"))
            self._editions[edition] = {
                number: name for number, name in names.items()
                if isinstance(name, str) and name.strip()
            }

        sources = root / "bookNameSources.json"
        if sources.is_file():
            for tag, edition in json.loads(sources.read_text(encoding="utf-8")).items():
                if not isinstance(edition, str) or not edition.strip():
                    raise ValueError(f"{sources}: {tag!r} must name a book-name table")
                if edition not in self._editions:
                    raise ValueError(f"{sources}: {tag!r} refers to missing books_{edition}.json")
                self._languages[_language_key(tag)] = self._editions[edition]

    def for_translation(
        self, edition: str, source_language: str, corrected_language: str,
    ) -> dict[str, str]:
        """Edition spellings take precedence over source and corrected language tables."""
        return (
            self._languages.get(_language_key(corrected_language), {})
            | self._languages.get(_language_key(source_language), {})
            | self._editions.get(edition, {})
        )
