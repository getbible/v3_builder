"""The online builder may fill a local label gap from its own published v3 edition."""

import io
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from builder import BuildPipeline
from download import download_published_book_names
from hasher import ContentHasher
from test_builder import _config as build_config
from test_getbiblesword_converter import _config, _module_records, _verse_in, bv, write_records


def _respond(monkeypatch, body, status=200):
    response = io.BytesIO(body)
    response.status = status
    opener = Mock(return_value=response)
    monkeypatch.setattr('download.urllib.request.urlopen', opener)
    return opener


def test_reads_only_matching_rows_from_the_versioned_edition_index(monkeypatch):
    edition = 'Greek NT'
    rows = {
        '1': {'abbreviation': edition, 'nr': 1, 'name': 'Γένεσις'},
        '2': {'abbreviation': 'other', 'nr': 2, 'name': 'wrong edition'},
        '3': {'abbreviation': edition, 'nr': 33, 'name': 'wrong number'},
        '4': {'abbreviation': edition, 'nr': 4, 'name': ' '},
        '5': {'abbreviation': edition, 'nr': 5, 'name': '\ud800'},
        '6': None,
        '07': {'abbreviation': edition, 'nr': 7, 'name': 'wrong key'},
    }
    opener = _respond(monkeypatch, json.dumps(rows).encode())
    assert download_published_book_names(edition) == {'1': 'Γένεσις'}
    request, = opener.call_args.args
    assert request.full_url == 'https://api.getbible.net/v3/Greek%20NT/books.json'
    assert opener.call_args.kwargs == {'timeout': 15}


@pytest.mark.parametrize(('body', 'status'), [
    (b'{"error":1}', 404), (b'bad JSON', 200), (b'[]', 200),
    (b' ' * (4 * 1024 * 1024 + 1), 200),
])
def test_unusable_published_index_is_optional(monkeypatch, body, status):
    _respond(monkeypatch, body, status)
    assert download_published_book_names('edition') == {}


def test_unavailable_published_index_is_optional(monkeypatch):
    monkeypatch.setattr('download.urllib.request.urlopen', Mock(side_effect=TimeoutError))
    assert download_published_book_names('edition') == {}


@pytest.mark.parametrize(('online', 'missing_book_has_content', 'index', 'expected_name', 'calls'), [
    (True, True, {'1': 'wrong local override', '2': 'Published Exodus', '75': 'Extra book'}, 'Published Exodus', 1),
    (True, True, {}, 'Exodus', 1),
    (False, True, {'2': 'Unused'}, 'Exodus', 0),
    (True, False, {'2': 'Unused'}, None, 0),
])
def test_builder_requests_once_for_unmapped_publishable_books_only(
    tmp_path, monkeypatch, online, missing_book_has_content, index, expected_name, calls,
):
    config = build_config(tmp_path, download=online)
    conf = Path(config.conf_dir)
    conf.mkdir()
    (conf / 'books_lxx.json').write_text(json.dumps({'1': 'Local Genesis'}))
    monkeypatch.setattr('builder.ConversionConfig.from_files', lambda *_: _config(Genesis=1, Exodus=2))
    fetch = Mock(return_value=index)
    monkeypatch.setattr('builder.download_published_book_names', fetch)
    records = [_verse_in('Genesis', 0, 1, 1, 'Content.', book_index=1, osis_book='Gen')]
    text = 'Exodus 1:1' if missing_book_has_content else ''
    other = _verse_in('Exodus', 1, 1, 1, text, book_index=2, osis_book='Exod')
    if missing_book_has_content:
        other['raw'] = bv('<title type="section">Exodus 1:1</title>Exodus 1:1')
    records.append(other)
    contracts = []
    for i in range(2):
        path = tmp_path / f'fixture-{i}.ndjson'
        write_records(path, _module_records(records))
        contracts.append(('LXX', str(path), None))

    BuildPipeline(config)._convert_contracts(contracts, total=2)
    assert fetch.call_count == calls
    if calls:
        fetch.assert_called_once_with('lxx')
    output = tmp_path / 'v3_scripture'
    ContentHasher(str(output)).hash_all()
    books = json.loads((output / 'lxx.json').read_text())['books']
    listed = json.loads((output / 'lxx/books.json').read_text())
    assert list(listed) == (['1', '2'] if expected_name else ['1'])
    assert [book['name'] for book in books] == (['Local Genesis', expected_name] if expected_name else ['Local Genesis'])
    if expected_name:
        book = json.loads((output / 'lxx/2.json').read_text())
        chapter = json.loads((output / 'lxx/2/1.json').read_text())
        assert book['name'] == listed['2']['name'] == chapter['book_name'] == expected_name
        assert book['chapters'] == books[1]['chapters']
        assert book['chapters'][0]['name'] == chapter['name'] == f'{expected_name} 1'
        verse, = chapter['verses']
        assert verse['name'] == f'{expected_name} 1:1'
        assert verse['text'] == chapter['editorial'][0]['text'] == 'Exodus 1:1'
