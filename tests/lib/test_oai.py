import asyncio
import logging
from datetime import date

from lib.oai import BaseOAIHarvester, HarvestTask, RequestRateLimiter


class FakeResponse:
    status_code = 200
    text = '<ok />'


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
        return 0, 0


def test_request_rate_limiter_waits_between_requests(monkeypatch):
    clock = {'now': 0.0}
    sleep_calls = []
    request_calls = []

    def fake_monotonic():
        return clock['now']

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)
        clock['now'] += seconds

    async def fake_to_thread(func, *args, **kwargs):
        del func
        request_calls.append((args, kwargs))
        return FakeResponse()

    monkeypatch.setattr('lib.oai.time.monotonic', fake_monotonic)
    monkeypatch.setattr('lib.oai.asyncio.sleep', fake_sleep)
    monkeypatch.setattr('lib.oai.asyncio.to_thread', fake_to_thread)

    limiter = RequestRateLimiter(3.1)
    asyncio.run(limiter.get(
        'https://oaipmh.arxiv.org/oai',
        params={'verb': 'Identify'},
        headers={},
        timeout=(1, 1),
    ))
    clock['now'] += 1.0
    asyncio.run(limiter.get(
        'https://oaipmh.arxiv.org/oai',
        params={'verb': 'Identify'},
        headers={},
        timeout=(1, 1),
    ))

    assert len(request_calls) == 2
    assert sleep_calls == [2.1]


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
    )
    assert (
        pmc.request_rate_limiter.min_interval_seconds
        >= PUBMED_OAI_MIN_INTERVAL_SECONDS
    )
