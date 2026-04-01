from lib import medpub


class FakeResult:
    def __init__(self, rows=None):
        self._rows = list(rows or [])

    def fetchone(self):
        if not self._rows:
            return None
        return self._rows.pop(0)

    def fetchall(self):
        return list(self._rows)


def make_record(record_id: int):
    return medpub.MedpubRecord(
        id=record_id,
        title=f'Record {record_id}',
        abstract='',
        journal='',
        authors=[],
        isbn='',
        pub_date_year=None,
        language='en',
        country='',
        publication_types=[],
        mesh_headings=[
            {
                'DescriptorName': 'Foo',
                'DescriptorUI': 'D0001',
                'MajorTopicYN': 'N',
                'Qualifiers': [],
            }
        ],
        chemicals=[],
        article_ids=[],
        article_ids_flat={},
    )


def test_mesh_headings_storage_is_ensured_once_per_batch(monkeypatch):
    calls = []

    def fake_execute(sql, values=None, **kwargs):
        calls.append(sql)
        if 'INSERT INTO pubmed.ts_pubmed_articles' in sql:
            return FakeResult([(123,)])
        return FakeResult()

    monkeypatch.setattr(medpub, 'execute', fake_execute)
    monkeypatch.setattr(
        medpub,
        'fetch_existing_identifiers',
        lambda pmc_ids, pm_ids: (set(), set()),
    )
    monkeypatch.setattr(medpub, 'build_article_payload', lambda record: {})
    monkeypatch.setattr(
        medpub,
        'build_ts_pubmed_article_insert_values',
        lambda payload, journal_id: (),
    )
    monkeypatch.setattr(medpub.GlobalConfig, 'DRYRUN', False)
    medpub._mesh_headings_storage_ensured = False

    harvester = medpub.MedpubOAIHarvester()
    inserted, skipped = harvester.persist_records(
        None,
        [make_record(1), make_record(2)],
    )

    assert inserted == 2
    assert skipped == 0
    storage_ddl_calls = [
        sql for sql in calls
        if 'CREATE TABLE IF NOT EXISTS pubmed.ts_pubmed_mesh_headings' in sql
    ]
    assert len(storage_ddl_calls) == 1
