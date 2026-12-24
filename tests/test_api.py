import hashlib
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

sys.argv = ['ebiodiv']  # ebiodiv.server reads the command line when it is imported

from ebiodiv import app as app_module  # noqa: E402


REF = {'key': 1, 'datasetKey': 'd', 'institutionKey': 'i', 'scientificName': 'Aglaé', 'decimalLatitude': 0.00001}
RELATED = {'key': 2, 'nested': [{'a': [1, 2.5, None, True]}]}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(app_module.CONFIG['database'], 'url', f'sqlite:///{tmp_path}/db.sqlite')
    with TestClient(app_module.app) as c:
        yield c


def payload(**kwargs):
    return {
        'institutionKey': 'i',
        'datasetKey': 'd',
        'user': {'name': 'Ada', 'orcid': '0000'},
        'refOccurrence': REF,
        'relations': [{'occurrence': RELATED, 'decision': True, 'is_new_decision': True}],
        **kwargs,
    }


def test_store_and_read_back(client):
    assert client.post('/newOcurrenceRelations', json=payload()).json() == {'ok': True}

    result = client.get('/occurrenceRelations', params={'withOccurrence': True}).json()
    event, = result['events']
    assert event['user'] == {'name': 'Ada', 'orcid': '0000'}
    assert event['refOccurrenceKey'] == 1
    assert [(r['decision'], r['is_new_decision']) for r in event['relations']] == [(True, True)]
    assert result['occurrences'] == {
        str(event['refOccurrenceId']): REF,
        str(event['relations'][0]['relatedOccurrenceId']): RELATED,
    }
    ids = [event['refOccurrenceId']]
    assert client.post('/occurrences', json=ids).json() == {str(ids[0]): REF}


def test_filters(client):
    client.post('/newOcurrenceRelations', json=payload())
    for params, count in (({'occurrenceKey': 1}, 1), ({'occurrenceKey': 9}, 0), ({'datasetKey': 'd'}, 1),
                          ({'institutionKey': 'x'}, 0), ({'eventId': 1}, 1)):
        assert len(client.get('/occurrenceRelations', params=params).json()['events']) == count


def test_same_occurrence_is_stored_once(client):
    client.post('/newOcurrenceRelations', json=payload())
    client.post('/newOcurrenceRelations', json=payload())
    events = client.get('/occurrenceRelations').json()['events']
    assert len(events) == 2
    assert events[0]['refOccurrenceId'] == events[1]['refOccurrenceId']


def test_hash_is_the_one_of_the_stored_occurrences(client):
    """Databases contain hashes of the bytes written by orjson 3.8.0: they must not change."""
    client.post('/newOcurrenceRelations', json=payload())
    session = app_module.storage.getSession()
    occurrence = session.query(app_module.storage.Occurrence).where(app_module.storage.Occurrence.gbifKey == 1).one()
    expected = '{"key":1,"datasetKey":"d","institutionKey":"i","scientificName":"Aglaé","decimalLatitude":0.00001}'
    assert occurrence.data == expected
    assert occurrence.dataHash == hashlib.sha256(expected.encode()).hexdigest()
    session.close()


def test_optional_fields_and_numbers(client):
    """What pydantic 1 accepted: missing optional fields, numbers in text fields."""
    response = client.post('/newOcurrenceRelations', json=payload(
        institutionKey=12, user={'name': 'Ada'}, relations=[{'occurrence': RELATED, 'is_new_decision': False}]))
    assert response.status_code == 200
    event, = client.get('/occurrenceRelations').json()['events']
    assert event['user']['orcid'] is None
    assert event['relations'][0]['decision'] is None


def test_error_is_returned_as_json(client):
    response = client.post('/newOcurrenceRelations', json=payload(refOccurrence={'no': 'key'}))
    assert response.status_code == 500
    assert response.json()['error'] == 'builtins.KeyError'


def test_many_simultaneous_requests(client):
    """With a connection pool, about 20 simultaneous requests block the event loop."""
    client.post('/newOcurrenceRelations', json=payload())
    with ThreadPoolExecutor(60) as executor:
        codes = list(executor.map(lambda _: client.get('/occurrenceRelations').status_code, range(300)))
    assert codes == [200] * 300


def test_requests_accepted_before_the_update(client):
    assert client.post('/occurrences', content=b'[1]').json() == {}  # no Content-Type
    assert client.post('/occurrences', content=b'null').status_code == 422
