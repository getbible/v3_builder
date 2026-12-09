import base64
import gc
import hashlib
import json
import os
import weakref
from types import SimpleNamespace

import pytest

from converter import ConversionConfig
from getbiblesword_converter import ConversionError, GetBibleSwordConverter


def bv_bytes(data):
    value = {
        "base64": base64.b64encode(data).decode(),
        "encoding": "base64",
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
    }
    try:
        value["utf8"] = data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    return value


def bv(text):
    return bv_bytes(text.encode())


def entry(ordinal, chapter, verse, intro_scope, raw, stripped):
    return {
        "type": "entry",
        "ordinal": ordinal,
        "key": bv(f"Genesis {chapter}:{verse}"),
        "scope": {
            "type": "verse_key",
            "testament": 1,
            "book": 1,
            "book_name": bv("Genesis"),
            "book_abbreviation": bv("Gen"),
            "chapter": chapter,
            "verse": verse,
            "intro_scope": intro_scope,
            "osis_reference": bv("Gen.1.1"),
            "index": ordinal,
            "suffix": 0,
            "versification": bv("KJV"),
        },
        "raw": bv(raw),
        "rendered_default": bv(stripped),
        "stripped": bv(stripped),
        "projections_available": True,
        "official_attributes": [],
        "annotation_segments": [{"kind": "markup", "raw": bv("<w>")}],
    }


def write_contract(path):
    records = [
        {
            "type": "header", "command": "extract",
            "contract": "getbiblesword.ndjson/v1", "contract_version": 1,
            "producer": "getBibleSword", "producer_version": "0.1.0",
            "sword_version": "1.9.0",
        },
        {
            "type": "module", "classification": "bible",
            "name": bv("KJV"), "description": bv("King James Version"),
            "language": bv("en"), "driver": bv("zText"),
            "sword_type": bv("Biblical Texts"),
            "direction": {"code": 0, "name": "ltr"},
            "encoding": {"code": 2, "name": "utf8"},
            "markup": {"code": 7, "name": "osis"},
        },
        {
            "type": "config_source", "ordinal": 0,
            "path": bv("mods.d/kjv.conf"), "raw": bv("[KJV]\nLang=en\n"),
        },
        {"type": "config_entry", "ordinal": 0, "name": bv("Lang"), "value": bv("en")},
        {
            "type": "config_entry", "ordinal": 1,
            "name": bv("DistributionLicense"), "value": bv("Public Domain"),
        },
        entry(
            0, 0, 0, "book",
            '<title type="main">Genesis</title>', "Genesis",
        ),
        entry(
            1, 1, 0, "chapter",
            '<title type="chapter">Creation</title>', "Creation",
        ),
        entry(
            2, 1, 1, "verse",
            '<title canonical="true" type="section">The Creation</title>'
            '<milestone marker="¶" type="x-p"/>'
            '<w lemma="strong:H07225">In the beginning</w>',
            "\r\n\nIn the beginning",
        ),
    ]
    write_records(path, records)


def write_records(path, records):
    payload = b""
    counts = {}
    for sequence, record in enumerate(records):
        record = {
            "sequence": sequence,
            **{key: value for key, value in record.items() if key != "sequence"},
        }
        payload += json.dumps(record, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        counts[record["type"]] = counts.get(record["type"], 0) + 1
    footer = {
        "sequence": len(records), "type": "footer", "counts": counts,
        "entries": counts.get("entry", 0), "artifacts": 0, "artifact_bytes": 0,
        "success": True, "stream_sha256": hashlib.sha256(payload).hexdigest(),
    }
    path.write_bytes(payload + json.dumps(footer, sort_keys=True, separators=(",", ":")).encode() + b"\n")


def assert_no_lossless_envelopes(value):
    """Assert recursively that build-time contract records did not leak."""

    if isinstance(value, list):
        for item in value:
            assert_no_lossless_envelopes(item)
        return
    if not isinstance(value, dict):
        return
    assert "source" not in value
    assert "source_contract" not in value
    assert not {"base64", "encoding", "sha256", "size"}.issubset(value)
    for item in value.values():
        assert_no_lossless_envelopes(item)


def test_native_converter_emits_lean_semantic_api_shape(tmp_path):
    contract = tmp_path / "KJV.ndjson"
    output = tmp_path / "output"
    write_contract(contract)
    config = ConversionConfig(
        translation_names={"KJV": "kjv"},
        v1_translations={"kjv": "King James Version"},
        book_numbers={"Genesis": 1},
        book_names={"Genesis": "Genesis"},
        lang_correction={"en": "en"},
        language_names={"en": "English"},
        text_direction={"en": "LTR"},
    )
    result = GetBibleSwordConverter(config, str(output)).convert(str(contract), module_name="KJV")
    document = json.loads(open(result, encoding="utf-8").read())
    verse = document["books"][0]["chapters"][0]["verses"][0]
    assert verse["text"] == "In the beginning"
    assert verse["tokens"][0]["lemma"] == {"strong": ["H07225"]}
    assert verse["paragraph"] is True
    assert document["books"][0]["titles"] == [
        {"type": "main", "text": "Genesis", "attrs": {"type": "main"}}
    ]
    assert "titles" not in document["books"][0]["chapters"][0]
    assert "titles" not in verse
    assert document["books"][0]["chapters"][0]["editorial"] == [
        {
            "order": 0,
            "type": "heading",
            "anchor": {"verse": 1, "edge": "before"},
            "text": "Creation",
            "attrs": {"type": "chapter"},
            "heading_type": "chapter",
            "canonical": False,
        },
        {
            "order": 1,
            "type": "heading",
            "anchor": {"verse": 1, "edge": "before"},
            "text": "The Creation",
            "attrs": {"canonical": "true", "type": "section"},
            "heading_type": "section",
            "canonical": True,
        },
        {
            "order": 2,
            "type": "paragraph",
            "start": 1,
            "end": 1,
        },
        {
            "order": 3,
            "type": "structure",
            "anchor": {"verse": 1, "offset": 0},
            "content": [
                {"tag": "title", "attrs": {"canonical": "true", "type": "section"}, "children": ["The Creation"]},
                {"tag": "milestone", "attrs": {"marker": "¶", "type": "x-p"}, "children": []},
                {"tag": "w", "attrs": {"lemma": "strong:H07225"}, "children": ["In the beginning"]},
            ],
        },
    ]
    assert document["distribution_license"] == "Public Domain"
    assert_no_lossless_envelopes(document)

    chapter_document = json.loads(
        (output / "kjv" / "1" / "1.json").read_text(encoding="utf-8")
    )
    book_document = json.loads(
        (output / "kjv" / "1.json").read_text(encoding="utf-8")
    )
    assert "titles" not in chapter_document
    assert "titles" not in chapter_document["verses"][0]
    assert chapter_document["editorial"] == (
        document["books"][0]["chapters"][0]["editorial"]
    )
    assert book_document["chapters"][0]["editorial"] == chapter_document["editorial"]
    assert book_document["titles"][0]["text"] == "Genesis"
    assert_no_lossless_envelopes(chapter_document)
    assert_no_lossless_envelopes(book_document)


def test_editorial_orders_headings_and_closes_complete_paragraph_ranges(tmp_path):
    contract = tmp_path / "KJV.ndjson"
    output = tmp_path / "output"
    write_contract(contract)
    records = [
        record
        for record in (
            json.loads(line) for line in contract.read_text().splitlines()
        )
        if record["type"] not in {"entry", "footer"}
    ]
    records.extend(
        [
            entry(
                0, 0, 0, "book",
                '<title type="main">Genesis</title>', "Genesis",
            ),
            entry(
                1, 1, 0, "chapter",
                '<title type="chapter">CHAPTER 1.</title>', "CHAPTER 1.",
            ),
            entry(
                2, 1, 1, "verse",
                '<w lemma="strong:H1">One</w>', "One",
            ),
            entry(
                3, 1, 2, "verse",
                '<title type="section">A new section</title>'
                '<milestone marker="¶" type="x-p"/>'
                '<w lemma="strong:H2">Two</w>',
                "Two",
            ),
            entry(
                4, 1, 3, "verse",
                '<w lemma="strong:H3">Three</w>', "Three",
            ),
            entry(
                5, 1, 4, "verse",
                '<milestone marker="¶" type="x-p"/>'
                '<w lemma="strong:H4">Four</w>',
                "Four",
            ),
        ]
    )
    write_records(contract, records)
    config = ConversionConfig(
        translation_names={"KJV": "kjv"},
        v1_translations={"kjv": "King James Version"},
        book_numbers={"Genesis": 1},
        book_names={"Genesis": "Genesis"},
        lang_correction={"en": "en"},
        language_names={"en": "English"},
        text_direction={"en": "LTR"},
    )

    result = GetBibleSwordConverter(config, str(output)).convert(
        str(contract), module_name="KJV"
    )
    document = json.loads(open(result, encoding="utf-8").read())
    editorial = document["books"][0]["chapters"][0]["editorial"]

    assert editorial == [
        {
            "order": 0,
            "type": "heading",
            "anchor": {"verse": 1, "edge": "before"},
            "text": "CHAPTER 1.",
            "attrs": {"type": "chapter"},
            "heading_type": "chapter",
            "canonical": False,
        },
        {
            "order": 1,
            "type": "paragraph",
            "start": 1,
            "end": 1,
        },
        {
            "order": 2,
            "type": "heading",
            "anchor": {"verse": 2, "edge": "before"},
            "text": "A new section",
            "attrs": {"type": "section"},
            "heading_type": "section",
            "canonical": False,
        },
        {
            "order": 3,
            "type": "paragraph",
            "start": 2,
            "end": 3,
        },
        {
            "order": 4,
            "type": "structure",
            "anchor": {"verse": 2, "offset": 0},
            "content": [
                {"tag": "title", "attrs": {"type": "section"}, "children": ["A new section"]},
                {"tag": "milestone", "attrs": {"marker": "¶", "type": "x-p"}, "children": []},
                {"tag": "w", "attrs": {"lemma": "strong:H2"}, "children": ["Two"]},
            ],
        },
        {
            "order": 5,
            "type": "paragraph",
            "start": 4,
            "end": 4,
        },
        {
            "order": 6,
            "type": "structure",
            "anchor": {"verse": 4, "offset": 0},
            "content": [
                {"tag": "milestone", "attrs": {"marker": "¶", "type": "x-p"}, "children": []},
                {"tag": "w", "attrs": {"lemma": "strong:H4"}, "children": ["Four"]},
            ],
        },
    ]
    assert "titles" not in document["books"][0]["chapters"][0]
    assert all(
        "titles" not in verse
        for verse in document["books"][0]["chapters"][0]["verses"]
    )


def test_crosswire_revelation_div_milestones_build_complete_editorial_ranges(
    tmp_path,
):
    """Reproduce the paragraph encodings used by CrossWire Revelation modules."""

    contract = tmp_path / "KJV.ndjson"
    output = tmp_path / "output"
    write_contract(contract)
    records = [
        record
        for record in (
            json.loads(line) for line in contract.read_text().splitlines()
        )
        if record["type"] not in {"entry", "footer"}
    ]

    def revelation_entry(ordinal, verse, raw, stripped):
        record = entry(ordinal, 1, verse, "verse", raw, stripped)
        record["key"] = bv(f"Revelation 1:{verse}")
        record["scope"].update(
            {
                "book": 66,
                "book_name": bv("Revelation"),
                "book_abbreviation": bv("Rev"),
                "osis_reference": bv(f"Rev.1.{verse}"),
            }
        )
        return record

    book_record = entry(
        0,
        0,
        0,
        "book",
        '<title type="main">Revelation</title>',
        "Revelation",
    )
    book_record["key"] = bv("Revelation")
    book_record["scope"].update(
        {
            "book": 66,
            "book_name": bv("Revelation"),
            "book_abbreviation": bv("Rev"),
            "osis_reference": bv("Rev"),
        }
    )
    records.append(book_record)

    chapter_record = entry(
        1,
        1,
        0,
        "chapter",
        '<title type="chapter">REVELATION 1</title>',
        "REVELATION 1",
    )
    chapter_record["key"] = bv("Revelation 1")
    chapter_record["scope"].update(
        {
            "book": 66,
            "book_name": bv("Revelation"),
            "book_abbreviation": bv("Rev"),
            "osis_reference": bv("Rev.1"),
        }
    )
    records.append(chapter_record)

    paragraph_starts = {
        1: '<div sID="rev1p1" type="x-p"/>'
        '<title type="section">Prologue</title>',
        4: '<div sID="rev1p4" type="x-p"/>'
        '<title type="section">Greetings to the Seven Churches</title>',
        7: '<div sID="rev1p7" type="x-p"/>',
        9: '<div sID="rev1p9" type="paragraph"/>'
        '<title type="section">Vision of the Son of Man</title>',
        12: '<div sID="rev1p12" type="paragraph"/>',
    }
    paragraph_ends = {
        3: '<div eID="rev1p1" type="x-p"/>',
        6: '<div eID="rev1p4" type="x-p"/>',
        8: '<div eID="rev1p7" type="x-p"/>',
        11: '<div eID="rev1p9" type="paragraph"/>',
        20: '<div eID="rev1p12" type="paragraph"/>',
    }
    for verse in range(1, 21):
        raw = (
            paragraph_ends.get(verse - 1, "")
            + paragraph_starts.get(verse, "")
            + f'<w lemma="strong:G{verse}">Verse {verse}</w>'
        )
        records.append(
            revelation_entry(verse + 1, verse, raw, f"Verse {verse}")
        )

    write_records(contract, records)
    config = ConversionConfig(
        translation_names={"KJV": "kjv"},
        v1_translations={"kjv": "King James Version"},
        book_numbers={"Revelation": 66},
        book_names={"Revelation": "Revelation"},
        lang_correction={"en": "en"},
        language_names={"en": "English"},
        text_direction={"en": "LTR"},
    )

    result = GetBibleSwordConverter(config, str(output)).convert(
        str(contract), module_name="KJV"
    )
    document = json.loads(open(result, encoding="utf-8").read())
    chapter = document["books"][0]["chapters"][0]
    headings = [
        (
            item["anchor"]["verse"],
            item["text"],
            item["heading_type"],
        )
        for item in chapter["editorial"]
        if item["type"] == "heading"
    ]
    paragraphs = [
        (item["start"], item["end"])
        for item in chapter["editorial"]
        if item["type"] == "paragraph"
    ]

    assert headings == [
        (1, "REVELATION 1", "chapter"),
        (1, "Prologue", "section"),
        (4, "Greetings to the Seven Churches", "section"),
        (9, "Vision of the Son of Man", "section"),
    ]
    assert paragraphs == [(1, 3), (4, 6), (7, 8), (9, 11), (12, 20)]
    assert document["books"][0]["titles"] == [
        {"type": "main", "text": "Revelation", "attrs": {"type": "main"}}
    ]
    assert "titles" not in chapter
    assert all("titles" not in verse for verse in chapter["verses"])

    chapter_document = json.loads(
        (output / "kjv" / "66" / "1.json").read_text(encoding="utf-8")
    )
    book_document = json.loads(
        (output / "kjv" / "66.json").read_text(encoding="utf-8")
    )
    assert chapter_document["editorial"] == chapter["editorial"]
    assert book_document["chapters"][0]["editorial"] == chapter["editorial"]
    assert "titles" not in chapter_document
    assert all(
        "titles" not in verse for verse in chapter_document["verses"]
    )


def test_editorial_is_omitted_without_headings_or_paragraph_markers(
    tmp_path, monkeypatch
):
    module = {
        "type": "module",
        "classification": "bible",
        "name": bv("KJV"),
        "description": bv("King James Version"),
        "language": bv("en"),
        "direction": {"code": 0, "name": "ltr"},
        "encoding": {"code": 2, "name": "utf8"},
        "markup": {"code": 7, "name": "osis"},
    }

    def records(_path):
        yield module
        yield entry(
            0, 1, 1, "verse",
            '<w lemma="strong:H1">One</w>', "One",
        )

    monkeypatch.setattr(
        "getbiblesword_converter.validate_contract",
        lambda *_args, **_kwargs: SimpleNamespace(
            module_name="KJV",
            classification="bible",
            unknown_record_types=(),
            path=str(tmp_path / "unused.ndjson"),
        ),
    )
    monkeypatch.setattr("getbiblesword_converter.iter_contract", records)
    config = ConversionConfig(
        translation_names={"KJV": "kjv"},
        v1_translations={"kjv": "King James Version"},
        book_numbers={"Genesis": 1},
        book_names={"Genesis": "Genesis"},
        lang_correction={"en": "en"},
        language_names={"en": "English"},
        text_direction={"en": "LTR"},
    )

    result = GetBibleSwordConverter(config, str(tmp_path / "output")).convert(
        str(tmp_path / "unused.ndjson"), module_name="KJV"
    )
    document = json.loads(open(result, encoding="utf-8").read())

    assert "editorial" not in document["books"][0]["chapters"][0]


def test_native_converter_recovers_display_text_from_valid_raw_osis(tmp_path):
    contract = tmp_path / "KJV.ndjson"
    output = tmp_path / "output"
    write_contract(contract)

    records = [json.loads(line) for line in contract.read_text().splitlines()]
    verse = next(record for record in records if record.get("ordinal") == 2)
    verse["raw"] = bv(
        '<w lemma="strong:H03068">the '
        '<divineName>Lord’s</divineName></w>.'
    )
    # Reproduce the malformed projection returned by SWORD 1.9 for some KJV
    # curly apostrophes. Raw OSIS still provides a safe display fallback.
    verse["stripped"] = bv_bytes(b"the Lord\xc2\x80\x99s.")

    body = records[:-1]
    payload = b""
    counts = {}
    for sequence, record in enumerate(body):
        record["sequence"] = sequence
        payload += json.dumps(record, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        counts[record["type"]] = counts.get(record["type"], 0) + 1
    footer = records[-1]
    footer.update({
        "sequence": len(body),
        "counts": counts,
        "stream_sha256": hashlib.sha256(payload).hexdigest(),
    })
    contract.write_bytes(
        payload
        + json.dumps(footer, sort_keys=True, separators=(",", ":")).encode()
        + b"\n"
    )

    config = ConversionConfig(
        translation_names={"KJV": "kjv"},
        v1_translations={"kjv": "King James Version"},
        book_numbers={"Genesis": 1},
        book_names={"Genesis": "Genesis"},
        lang_correction={"en": "en"},
        language_names={"en": "English"},
        text_direction={"en": "LTR"},
    )
    result = GetBibleSwordConverter(config, str(output)).convert(
        str(contract), module_name="KJV"
    )
    document = json.loads(open(result, encoding="utf-8").read())
    converted = document["books"][0]["chapters"][0]["verses"][0]

    assert converted["text"] == "the Lord’s."
    assert converted["tokens"][1]["token"] == "Lord’s"
    assert converted["spans"][0]["tag"] == "divineName"
    assert_no_lossless_envelopes(document)


def test_native_converter_fails_on_unmapped_contract_record(tmp_path):
    contract = tmp_path / "KJV.ndjson"
    write_contract(contract)
    records = [json.loads(line) for line in contract.read_text().splitlines()][:-1]
    records.insert(
        4,
        {"type": "future_semantic_record", "value": bv("unmapped")},
    )
    write_records(contract, records)

    config = ConversionConfig(
        translation_names={"KJV": "kjv"},
        v1_translations={"kjv": "King James Version"},
        book_numbers={"Genesis": 1},
        book_names={"Genesis": "Genesis"},
        lang_correction={"en": "en"},
        language_names={"en": "English"},
        text_direction={"en": "LTR"},
    )
    with pytest.raises(ConversionError, match="future_semantic_record"):
        GetBibleSwordConverter(config, str(tmp_path / "output")).convert(
            str(contract), module_name="KJV"
        )


def test_native_converter_releases_each_contract_entry_while_streaming(
    tmp_path, monkeypatch
):
    class WeakRecord(dict):
        pass

    state = {}
    module = {
        "type": "module",
        "classification": "bible",
        "name": bv("KJV"),
        "description": bv("King James Version"),
        "language": bv("en"),
        "direction": {"code": 0, "name": "ltr"},
        "encoding": {"code": 2, "name": "utf8"},
        "markup": {"code": 7, "name": "osis"},
    }

    def records(_path):
        yield module
        first = WeakRecord(
            entry(0, 1, 1, "verse", '<w lemma="strong:H1">One</w>', "One")
        )
        state["first"] = weakref.ref(first)
        yield first
        del first
        yield WeakRecord(
            entry(1, 1, 2, "verse", '<w lemma="strong:H2">Two</w>', "Two")
        )
        gc.collect()
        state["released_before_stream_end"] = state["first"]() is None

    monkeypatch.setattr(
        "getbiblesword_converter.validate_contract",
        lambda *_args, **_kwargs: SimpleNamespace(
            module_name="KJV", unknown_record_types=()
        ),
    )
    monkeypatch.setattr("getbiblesword_converter.iter_contract", records)

    config = ConversionConfig(
        translation_names={"KJV": "kjv"},
        v1_translations={"kjv": "King James Version"},
        book_numbers={"Genesis": 1},
        book_names={"Genesis": "Genesis"},
        lang_correction={"en": "en"},
        language_names={"en": "English"},
        text_direction={"en": "LTR"},
    )
    result = GetBibleSwordConverter(config, str(tmp_path / "output")).convert(
        str(tmp_path / "unused.ndjson"), module_name="KJV"
    )
    document = json.loads(open(result, encoding="utf-8").read())

    assert state["released_before_stream_end"] is True
    assert [
        verse["text"]
        for verse in document["books"][0]["chapters"][0]["verses"]
    ] == ["One", "Two"]


REPOSITORY_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _module_records(entries):
    return [
        {
            "type": "header", "command": "extract",
            "contract": "getbiblesword.ndjson/v1", "contract_version": 1,
            "producer": "getBibleSword", "producer_version": "0.1.0",
            "sword_version": "1.9.0",
        },
        {
            "type": "module", "classification": "bible",
            "name": bv("LXX"), "description": bv("Septuagint"),
            "language": bv("grc"), "driver": bv("zText"),
            "sword_type": bv("Biblical Texts"),
            "direction": {"code": 0, "name": "ltr"},
            "encoding": {"code": 2, "name": "utf8"},
            "markup": bv("osis") and {"code": 7, "name": "osis"},
        },
        {"type": "config_entry", "ordinal": 0, "name": bv("Lang"), "value": bv("grc")},
        *entries,
    ]


def _verse_in(book_name, ordinal, chapter, verse, text, testament=1, book_index=1, osis_book=None):
    record = entry(ordinal, chapter, verse, "verse", text, text)
    record["scope"]["book_name"] = bv(book_name)
    record["scope"]["book_abbreviation"] = bv(book_name[:3])
    record["scope"]["osis_reference"] = bv(
        f"{osis_book}.{chapter}.{verse}" if osis_book else ""
    )
    record["scope"]["testament"] = testament
    record["scope"]["book"] = book_index
    record["key"] = bv(f"{book_name} {chapter}:{verse}")
    return record


def _convert(tmp_path, config, entries):
    contract = tmp_path / "LXX.ndjson"
    write_records(contract, _module_records(entries))
    output = tmp_path / "output"
    result = GetBibleSwordConverter(config, str(output)).convert(str(contract), module_name="LXX")
    return json.loads(open(result, encoding="utf-8").read()), output


def _config(**book_numbers):
    return ConversionConfig(
        translation_names={"LXX": "lxx"},
        v1_translations={},
        book_numbers=book_numbers,
        book_names={},
        lang_correction={},
        language_names={"grc": "Greek"},
        text_direction={},
    )


def test_every_book_is_filed_under_its_number_from_the_table(tmp_path):
    document, output = _convert(
        tmp_path,
        _config(**{"Micah": 33, "Odes": 86}),
        [
            _verse_in("Odes", 0, 1, 1, "Let us sing to the Lord", book_index=57),
            _verse_in("Micah", 1, 1, 1, "The word of the Lord to Micah", book_index=33),
        ],
    )

    assert [(book["nr"], book["name"]) for book in document["books"]] == [
        (86, "Odes"), (33, "Micah"),
    ]
    assert (output / "lxx" / "86" / "1.json").exists()
    assert (output / "lxx" / "33" / "1.json").exists()
    assert "_sword_name" not in document["books"][0]


def test_an_unknown_book_is_published_with_a_stable_source_identity(tmp_path):
    first, output = _convert(
        tmp_path,
        _config(**{"Micah": 33}),
        [_verse_in("A Newly Supplied Book", 0, 1, 1, "Preserved text",
                   book_index=57, osis_book="NewBook")],
    )
    book = first["books"][0]
    assert book["nr"] >= 1_000_000
    assert book["name"] == "A Newly Supplied Book"
    assert book["chapters"][0]["verses"][0]["text"] == "Preserved text"
    assert (output / "lxx" / str(book["nr"]) / "1.json").exists()

    second, _ = _convert(
        tmp_path,
        _config(**{"Micah": 33}),
        [
            _verse_in("Micah", 0, 1, 1, "Another book", book_index=33),
            _verse_in("A Different Display Name", 1, 1, 1, "Preserved text",
                      book_index=58, osis_book="NewBook"),
        ],
    )
    assert second["books"][1]["nr"] == book["nr"]
    assert_no_lossless_envelopes(second)


def test_two_books_sharing_a_number_fail_instead_of_merging(tmp_path):
    with pytest.raises(ConversionError, match="'Psalms of Solomon' and 'Micah' both map to book number 33"):
        _convert(
            tmp_path,
            _config(**{"Micah": 33, "Psalms of Solomon": 33}),
            [
                _verse_in("Psalms of Solomon", 0, 1, 1, "I cried to the Lord", book_index=33),
                _verse_in("Micah", 1, 1, 1, "The word of the Lord to Micah", book_index=34),
            ],
        )


def test_the_checked_in_table_numbers_the_additional_books(tmp_path):
    config = ConversionConfig.from_files(
        os.path.join(REPOSITORY_ROOT, "conf"),
        os.path.join(REPOSITORY_ROOT, "conf", "CrosswireModulesMapTest.json"),
    )
    config.translation_names["LXX"] = "lxx"
    names = [
        "Epistle of Jeremiah", "Psalms of Solomon", "Odes", "I Enoch",
        "Additions to Daniel", "Laodiceans",
    ]
    entries = [
        _verse_in(name, index, 1, 1, f"Text of {name}", book_index=50 + index)
        for index, name in enumerate(names)
    ]

    document, output = _convert(tmp_path, config, entries)

    assert [(book["nr"], book["name"]) for book in document["books"]] == [
        (84, "Epistle of Jeremiah"), (85, "Psalms of Solomon"), (86, "Odes"),
        (87, "1 Enoch"), (88, "Additions to Daniel"), (89, "Laodiceans"),
    ]
    assert sorted(int(path.name) for path in (output / "lxx").iterdir() if path.is_dir()) == list(range(84, 90))


def test_lxx_enoch_empty_introduction_does_not_create_a_phantom_book(tmp_path):
    config = ConversionConfig.from_files(
        os.path.join(REPOSITORY_ROOT, "conf"),
        os.path.join(REPOSITORY_ROOT, "conf", "CrosswireModulesMapTest.json"),
    )
    empty_intro = _verse_in("I Enoch", 1, 0, 0, "", book_index=59, osis_book="1En")
    empty_intro["scope"]["intro_scope"] = "book"
    document, output = _convert(tmp_path, config, [
        _verse_in("Genesis", 0, 1, 1, "Existing LXX text", osis_book="Gen"),
        empty_intro,
        _verse_in("I Enoch", 2, 1, 1, "", book_index=59, osis_book="1En"),
    ])
    assert [book["nr"] for book in document["books"]] == [1]
    assert not (output / "lxx" / "87.json").exists()


def test_lxx_enoch_introduction_and_verses_are_preserved_when_supplied(tmp_path):
    config = ConversionConfig.from_files(
        os.path.join(REPOSITORY_ROOT, "conf"),
        os.path.join(REPOSITORY_ROOT, "conf", "CrosswireModulesMapTest.json"),
    )
    introduction = _verse_in("I Enoch", 0, 0, 0, "The introduction",
                             book_index=59, osis_book="1En")
    introduction["scope"]["intro_scope"] = "book"
    document, output = _convert(tmp_path, config, [
        introduction,
        _verse_in("I Enoch", 1, 1, 1, "The supplied verse",
                  book_index=59, osis_book="1En"),
    ])
    book = document["books"][0]
    assert (book["nr"], book["name"]) == (87, "1 Enoch")
    assert book["introduction"] == [{"text": "The introduction"}]
    assert book["chapters"][0]["verses"][0]["text"] == "The supplied verse"
    assert (output / "lxx" / "87" / "1.json").exists()


def test_unfamiliar_source_name_uses_known_osis_identity(tmp_path):
    document, output = _convert(
        tmp_path, _config(**{"Genesis": 1}),
        [_verse_in("בראשית", 0, 1, 1, "Source content", osis_book="Gen")],
    )
    assert (document["books"][0]["nr"], document["books"][0]["name"]) == (1, "בראשית")
    assert (output / "lxx" / "1" / "1.json").exists()


def test_distinct_source_positions_cannot_silently_merge(tmp_path):
    with pytest.raises(ConversionError, match="source identities or positions disagree"):
        _convert(tmp_path, _config(**{"Genesis": 1}), [
            _verse_in("Genesis", 0, 1, 1, "First source", book_index=1, osis_book="Gen"),
            _verse_in("Genesis", 1, 1, 2, "Second source", book_index=2, osis_book="Gen"),
        ])


def test_empty_verse_heading_is_not_relocated_before_earlier_text(tmp_path):
    document, _ = _convert(tmp_path, _config(Genesis=1), [
        entry(0, 1, 1, "verse", "Earlier verse.", "Earlier verse."),
        entry(1, 1, 2, "verse", '<title type="section">Later section</title>', ""),
        entry(2, 1, 3, "verse",
              '<title type="section">Current section</title>Later verse.',
              "Later verse."),
    ])
    chapter = document["books"][0]["chapters"][0]
    assert [verse["verse"] for verse in chapter["verses"]] == [1, 3]
    assert [item["text"] for item in chapter["editorial"]] == ["Later section", "Current section"]
    assert chapter["editorial"][0]["anchor"] == {"verse": 3, "edge": "before"}


@pytest.mark.parametrize(("module", "abbreviation", "language", "name"), [
    ("GerSch", "schlachter", "de", "Matthäus"),
    ("GerLut1545", "luther1545", "de", "Matthäus"),
    ("DutSVVA", "statenvertalinga", "nl", "Mattheüs"),
    ("KJV", "kjv", "en", "Matthew"),
])
def test_published_book_labels_use_curated_tables(tmp_path, module, abbreviation, language, name):
    from pathlib import Path
    from hasher import hash_all

    conf_dir = Path(REPOSITORY_ROOT) / "conf"
    config = ConversionConfig.from_files(conf_dir, conf_dir / "CrosswireModulesMap.json")
    records = _module_records([_verse_in("Matthew", 0, 1, 1, "Source text.", osis_book="Matt")])
    records[1]["name"] = bv(module)
    records[1]["language"] = bv(language)
    records[2]["value"] = bv(language)
    contract = tmp_path / "fixture.ndjson"
    write_records(contract, records)
    output = tmp_path / "output"
    converter = GetBibleSwordConverter(config, str(output), conf_dir=str(conf_dir))
    translation = json.loads(Path(converter.convert(str(contract), module_name=module)).read_text())
    hash_all(str(output))

    assert translation["abbreviation"] == abbreviation
    book = translation["books"][0]
    assert (book["nr"], book["name"]) == (40, name)
    folder = output / abbreviation
    assert json.loads((folder / "books.json").read_text())["40"]["name"] == name
    assert json.loads((folder / "40.json").read_text())["name"] == name
    chapter = json.loads((folder / "40/1.json").read_text())
    assert chapter["book_name"] == name
    assert chapter["name"] == f"{name} 1"
    assert chapter["verses"][0]["name"] == f"{name} 1:1"
    assert chapter["verses"][0]["text"] == "Source text."
