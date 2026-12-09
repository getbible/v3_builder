"""The checked-in book tables: one stable number for every book a module can carry."""

import collections
import json
from pathlib import Path

import pytest

from book_identity import MAX_BOOK_NUMBER, OSIS_NUMBERS
from book_names import BookNameCatalog

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
CONF = REPOSITORY_ROOT / "conf"


def _load(name):
    return json.loads((CONF / name).read_text(encoding="utf-8"))


def test_book_numbers_cover_one_to_eighty_nine_without_gaps():
    numbers = _load("bookNumbers.json")
    by_number = collections.defaultdict(list)
    for name, number in numbers.items():
        assert isinstance(number, int) and number >= 1, name
        by_number[number].append(name)
    assert sorted(by_number) == list(range(1, 90))
    # Only explicitly supported source-name aliases share fixed numbers.
    shared = {number: names for number, names in by_number.items() if len(names) > 1}
    assert shared == {
        71: ["Additions to Esther", "Esther (Greek)"],
        87: ["1 Enoch", "I Enoch"],
    }


def test_the_additional_books_continue_after_four_maccabees():
    numbers = _load("bookNumbers.json")
    assert numbers["IV Maccabees"] == 83
    assert {name: numbers[name] for name in (
        "Epistle of Jeremiah", "Psalms of Solomon", "Odes", "1 Enoch",
        "Additions to Daniel", "Laodiceans",
    )} == {
        "Epistle of Jeremiah": 84, "Psalms of Solomon": 85, "Odes": 86,
        "1 Enoch": 87, "Additions to Daniel": 88, "Laodiceans": 89,
    }


def test_the_complete_list_names_every_number():
    numbers = _load("bookNumbers.json")
    complete = _load("complete_list_of_books.json")
    assert sorted(int(key) for key in complete) == list(range(1, 90))
    assert sorted(int(key) for key in complete) == sorted(set(numbers.values()))
    for name in (
        "Epistle of Jeremiah", "Psalms of Solomon", "Odes", "1 Enoch",
        "Additions to Daniel", "Laodiceans",
    ):
        assert complete[str(numbers[name])] == name


def test_the_description_and_schemas_reach_the_last_book_number():
    numbers = _load("bookNumbers.json")
    assert max(numbers.values()) == 89
    last = MAX_BOOK_NUMBER
    for name in ("chapter", "book", "books-index", "chapters-index"):
        schema = json.dumps(json.loads((REPOSITORY_ROOT / "schema" / f"{name}.schema.json").read_text(encoding="utf-8")))
        assert f'"maximum": {last}' in schema, name
        assert '"maximum": 83' not in schema, name


def test_native_enoch_name_and_osis_identity_keep_existing_number():
    numbers = _load("bookNumbers.json")
    names = _load("bookNames.json")
    assert numbers["I Enoch"] == numbers["1 Enoch"] == 87
    assert names["I Enoch"] == "1 Enoch"
    assert OSIS_NUMBERS["1En"] == 87


def test_language_tables_fill_only_missing_names_without_guessing_subtags(tmp_path):
    for filename, content in {
        "bookNameSources.json": {"lzh": "classical", "zh-Hant": "traditional"},
        "books_classical.json": {"1": "創世記", "2": "出埃及記"},
        "books_traditional.json": {"1": "創世紀", "2": "出谷紀", "3": "肋未紀"},
        "books_edition.json": {"1": None, "2": "出谷記", "3": "   ", "4": False},
    }.items():
        (tmp_path / filename).write_text(json.dumps(content), encoding="utf-8")

    catalog = BookNameCatalog(tmp_path)
    assert catalog.for_translation("edition", "lzh", "zh-Hant") == {
        "1": "創世記", "2": "出谷記", "3": "肋未紀",
    }
    assert catalog.for_translation("other", "zh_HANT", "zh_HANT")["1"] == "創世紀"
    assert catalog.for_translation("other", "zh-Hans", "zh-Hans") == {}
    assert catalog.for_translation("other", "zh", "zh") == {}


@pytest.mark.parametrize(("source", "message"), [
    (None, "must name"), (" ", "must name"), ("absent", "missing books_absent"),
])
def test_invalid_language_source_identifies_the_registry_entry(tmp_path, source, message):
    (tmp_path / "bookNameSources.json").write_text(json.dumps({"de": source}), encoding="utf-8")
    with pytest.raises(ValueError, match=f"bookNameSources.json: 'de' .*{message}"):
        BookNameCatalog(tmp_path)
