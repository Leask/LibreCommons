from datetime import datetime, timezone

from lib.cutoff import normalize_knowledge_cutoffs


def test_arxiv_cutoff_uses_eastern_announcement_time_to_utc_date():
    normalized = normalize_knowledge_cutoffs(
        {
            'arxiv_cutoff_date': '2026-01-05',
            'pubmed_cutoff_date': None,
        },
        now_utc=datetime(2026, 1, 6, 12, tzinfo=timezone.utc),
    )

    assert normalized['arxiv_cutoff_date'] == '2026-01-06'
    assert normalized['timezone'] == '+00:00'


def test_arxiv_cutoff_never_reports_future_utc_date():
    normalized = normalize_knowledge_cutoffs(
        {
            'arxiv_cutoff_date': '2026-05-28',
            'pubmed_cutoff_date': None,
        },
        now_utc=datetime(2026, 5, 28, 18, 16, tzinfo=timezone.utc),
    )

    assert normalized['arxiv_cutoff_date'] == '2026-05-28'
    assert normalized['timezone'] == '+00:00'


def test_pubmed_and_policy_date_only_cutoffs_are_utc_dates():
    normalized = normalize_knowledge_cutoffs(
        {
            'arxiv_cutoff_date': None,
            'pubmed_cutoff_date': '2026-05-28',
            'policy_ca_cutoff_date': '2026-01-01',
        },
        now_utc=datetime(2026, 5, 28, 18, 16, tzinfo=timezone.utc),
    )

    assert normalized['pubmed_cutoff_date'] == '2026-05-28'
    assert normalized['policy_ca_cutoff_date'] == '2026-01-01'
    assert normalized['timezone'] == '+00:00'
