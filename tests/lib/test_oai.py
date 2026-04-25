import asyncio
import logging
from datetime import date

import pytest
import requests

from lib.oai import BaseOAIHarvester, HarvestTask, RequestRateLimiter
from lib.upstream import BACKGROUND_PRIORITY


class FakeResponse:
    status_code = 200
    text = '<ok />'

    def raise_for_status(self):
        return None


class TooManyRequestsResponse:
    status_code = 429
    text = 'Too Many Requests'

    def raise_for_status(self):
        raise requests.HTTPError('429 Too Many Requests')


class DummyHarvester(BaseOAIHarvester[dict]):
    def __init__(self) -> None:
        super().__init__(
            dataset_name='dummy_oai',
            oai_endpoint='https://example.test/oai',
            harvest_start_date=date(2025, 1, 1),
            metadata_prefix='dummy',
            request_timeout=(1, 1),
            sleep_seconds=0,
            logger=logging.getLogger(__name__),
            debug_prefix='DummyOAI',
        )

    def parse_oai_response(self, xml_text):
        del xml_text
        return [], None

    async def persist_records(self, records, operations=None):
        del records, operations
        return 0, 0, 0


def test_request_rate_limiter_uses_shared_upstream_gate(monkeypatch):
    gate_calls = []

    async def fake_run_upstream_operation(spec, operation, *, priority=None):
        gate_calls.append((spec, priority))
        result = operation()
        if asyncio.iscoroutine(result):
            return await result
        return result

    async def fake_to_thread(func, *args, **kwargs):
        del func, args, kwargs
        return FakeResponse()

    monkeypatch.setattr(
        'lib.oai.run_upstream_operation',
        fake_run_upstream_operation,
    )
    monkeypatch.setattr('lib.oai.asyncio.to_thread', fake_to_thread)

    limiter = RequestRateLimiter(
        'test_oai',
        3.1,
        priority=BACKGROUND_PRIORITY,
    )
    response = asyncio.run(limiter.get(
        'https://oaipmh.arxiv.org/oai',
        params={'verb': 'Identify'},
        headers={},
        timeout=(1, 1),
    ))

    assert response.status_code == 200
    assert len(gate_calls) == 1
    assert gate_calls[0][0].key == 'test_oai'
    assert gate_calls[0][0].min_interval_seconds == 3.1
    assert gate_calls[0][1] == BACKGROUND_PRIORITY


def test_oai_cursor_selects_start_resume_and_next_dates():
    harvester = DummyHarvester()
    cutoff = date(2025, 1, 3)

    first = harvester._task_from_cursor(
        cursor_date=None,
        resumption_token=None,
        completed=False,
        cutoff_date=cutoff,
    )
    assert first == HarvestTask(date(2025, 1, 1), None, False)

    resume = harvester._task_from_cursor(
        cursor_date=date(2025, 1, 2),
        resumption_token='next-page',
        completed=False,
        cutoff_date=cutoff,
    )
    assert resume == HarvestTask(date(2025, 1, 2), 'next-page', False)

    next_day = harvester._task_from_cursor(
        cursor_date=date(2025, 1, 2),
        resumption_token=None,
        completed=True,
        cutoff_date=cutoff,
    )
    assert next_day == HarvestTask(date(2025, 1, 3), None, False)

    assert harvester._task_from_cursor(
        cursor_date=date(2025, 1, 3),
        resumption_token=None,
        completed=True,
        cutoff_date=cutoff,
    ) is None


def test_oai_params_use_date_window_or_resumption_token():
    harvester = DummyHarvester()

    first_page = harvester.build_oai_params(
        HarvestTask(date(2025, 1, 1), None, False)
    )
    assert first_page == {
        'verb': 'ListRecords',
        'from': '2025-01-01',
        'until': '2025-01-01',
        'metadataPrefix': 'dummy',
    }

    next_page = harvester.build_oai_params(
        HarvestTask(date(2025, 1, 1), 'next-page', False)
    )
    assert next_page == {
        'verb': 'ListRecords',
        'resumptionToken': 'next-page',
    }


def test_oai_process_task_tracks_updated_separately():
    class CountingHarvester(DummyHarvester):
        def parse_oai_response(self, xml_text):
            del xml_text
            return [{'id': 1}, {'id': 2}, {'id': 3}], None

        async def persist_records(self, records, operations=None):
            del records, operations
            return 1, 2, 0

    harvester = CountingHarvester()

    async def no_op(*args, **kwargs):
        del args, kwargs

    async def fake_fetch(task):
        del task
        return '<ok />'

    harvester.record_attempt = no_op
    harvester.mark_completed = no_op
    harvester.save_resumption_token = no_op
    harvester.fetch_oai_response = fake_fetch

    stats = asyncio.run(
        harvester.process_task(HarvestTask(date(2025, 1, 1), None, False))
    )

    assert stats['fetched'] == 3
    assert stats['inserted'] == 1
    assert stats['updated'] == 2
    assert stats['skipped'] == 0


def test_oai_429_extends_upstream_gate(monkeypatch):
    calls = []
    harvester = DummyHarvester()

    async def fake_get(*args, **kwargs):
        del args, kwargs
        return TooManyRequestsResponse()

    async def fake_delay(lock_key, delay_seconds, *, message=''):
        calls.append((lock_key, delay_seconds, message))

    monkeypatch.setattr(harvester.request_rate_limiter, 'get', fake_get)
    monkeypatch.setattr('lib.oai.delay_upstream_start_slot', fake_delay)

    async def run_fetch():
        await harvester.fetch_oai_response(
            HarvestTask(date(2025, 1, 1), None, False)
        )

    with pytest.raises(requests.HTTPError):
        asyncio.run(run_fetch())

    assert len(calls) == 1
    assert calls[0][0] == harvester.request_rate_limiter.key
    assert calls[0][1] == harvester.too_many_requests_backoff_seconds
    assert '429' in calls[0][2]


def test_arxiv_oai_payload_keeps_first_clean_doi():
    from lib.arxiv import ArxivOAIHarvester, build_record_payload

    xml = """
    <OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">
      <ListRecords>
        <record>
          <header>
            <identifier>oai:arXiv.org:2501.01234</identifier>
          </header>
          <metadata>
            <arXiv xmlns="http://arxiv.org/OAI/arXiv/">
              <id>2501.01234</id>
              <created>2025-01-01</created>
              <updated>2025-01-02</updated>
              <authors>
                <author>
                  <forenames>Alice</forenames>
                  <keyname>Example</keyname>
                </author>
              </authors>
              <title>Example paper</title>
              <categories>cs.AI</categories>
              <abstract>Example abstract.</abstract>
              <doi>
                https://doi.org/10.1007/JHEP02(2024)023,
                10.9999/second
              </doi>
            </arXiv>
          </metadata>
        </record>
      </ListRecords>
    </OAI-PMH>
    """

    records, token = ArxivOAIHarvester().parse_oai_response(xml)
    payload = build_record_payload(records[0])

    assert token is None
    assert payload['doi'] == '10.1007/JHEP02(2024)023'


def test_pubmed_oai_open_access_is_observed_explicitly():
    from lib.pubmed import PubMedPMCFMOAIHarvester

    def record_xml(pmcid, set_specs):
        specs = ''.join(
            f'<setSpec>{set_spec}</setSpec>'
            for set_spec in set_specs
        )
        return f'''
            <record>
                <header>
                    <identifier>oai:pubmedcentral.nih.gov:{pmcid}</identifier>
                    {specs}
                </header>
                <metadata>
                    <article xmlns="http://jats.nlm.nih.gov/ns/archiving/1.4/">
                        <front>
                            <journal-meta />
                            <article-meta>
                                <article-id pub-id-type="pmc">PMC{pmcid}</article-id>
                                <title-group>
                                    <article-title>Title {pmcid}</article-title>
                                </title-group>
                            </article-meta>
                        </front>
                    </article>
                </metadata>
            </record>
        '''

    xml = f'''
        <OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">
            <ListRecords>
                {record_xml(1, ['pmc-open'])}
                {record_xml(2, ['jrsocmed'])}
                {record_xml(3, [])}
            </ListRecords>
        </OAI-PMH>
    '''

    records, token = PubMedPMCFMOAIHarvester().parse_oai_response(xml)

    assert token is None
    assert [record.open_access for record in records] == [True, False, None]


def test_pubmed_pmc_oai_captures_raw_article_xml_when_body_exists():
    from lib.pubmed import PubMedPMCOAIHarvester

    xml = '''
        <OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">
            <ListRecords>
                <record>
                    <header>
                        <identifier>oai:pubmedcentral.nih.gov:1</identifier>
                    </header>
                    <metadata>
                        <article xmlns="http://jats.nlm.nih.gov/ns/archiving/1.4/">
                            <front>
                                <journal-meta />
                                <article-meta>
                                    <article-id pub-id-type="pmc">PMC1</article-id>
                                    <title-group>
                                        <article-title>Title 1</article-title>
                                    </title-group>
                                </article-meta>
                            </front>
                            <body>
                                <sec id="s1">
                                    <title>Introduction</title>
                                    <p>Body text.</p>
                                </sec>
                            </body>
                        </article>
                    </metadata>
                </record>
            </ListRecords>
        </OAI-PMH>
    '''

    records, token = PubMedPMCOAIHarvester().parse_oai_response(xml)

    assert token is None
    assert len(records) == 1
    assert records[0].raw_article_xml is not None
    assert '<ns0:body>' in records[0].raw_article_xml


def test_pubmed_oai_harvester_uses_pmc_rate_limit():
    from lib.pubmed import (
        PMC_FM_METADATA_PREFIX,
        PMC_METADATA_PREFIX,
        PUBMED_OAI_MIN_INTERVAL_SECONDS,
        PUBMED_OAI_RATE_LIMIT_KEY,
        PUBMED_PMC_DATASET,
        PUBMED_PMC_FM_DATASET,
        PubMedPMCFMOAIHarvester,
        PubMedPMCOAIHarvester,
    )
    from lib.oai import get_request_rate_limiter

    pmc = PubMedPMCOAIHarvester()
    pmc_fm = PubMedPMCFMOAIHarvester()

    assert pmc.dataset_name == PUBMED_PMC_DATASET
    assert pmc.metadata_prefix == PMC_METADATA_PREFIX
    assert pmc_fm.dataset_name == PUBMED_PMC_FM_DATASET
    assert pmc_fm.metadata_prefix == PMC_FM_METADATA_PREFIX
    assert pmc.request_rate_limiter is pmc_fm.request_rate_limiter
    assert pmc.request_rate_limiter is get_request_rate_limiter(
        PUBMED_OAI_RATE_LIMIT_KEY,
        0.0,
        priority=BACKGROUND_PRIORITY,
    )
    assert pmc.request_rate_limiter.key == PUBMED_OAI_RATE_LIMIT_KEY
    assert pmc.request_rate_limiter.priority == BACKGROUND_PRIORITY
    assert (
        pmc.request_rate_limiter.min_interval_seconds
        >= PUBMED_OAI_MIN_INTERVAL_SECONDS
    )
