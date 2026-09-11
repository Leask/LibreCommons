"""Public policy corpus identities, shared without DB or AI imports."""

from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True)
class PolicyCorpus:
    key: str
    public_code: str
    display_name: str


POLICY_CATALOG = (
    PolicyCorpus('ca', 'US-CA', 'California'),
    PolicyCorpus('tx', 'US-TX', 'Texas'),
    PolicyCorpus('wa', 'US-WA', 'Washington'),
    PolicyCorpus('fl', 'US-FL', 'Florida'),
    PolicyCorpus('miami', 'US-FL-MIAMI', 'Miami'),
    PolicyCorpus('miami_dade', 'US-FL-MIAMI-DADE', 'Miami-Dade County'),
    PolicyCorpus('us', 'US', 'US federal public guidance'),
    PolicyCorpus('sg', 'SG', 'Singapore'),
    PolicyCorpus('uk', 'UK', 'United Kingdom'),
    PolicyCorpus('kz', 'KZ', 'Kazakhstan, including AIFC'),
    PolicyCorpus('eaeu', 'EAEU', 'Eurasian Economic Union'),
    PolicyCorpus('eu', 'EU', 'European Union, EUR-Lex static corpus'),
    PolicyCorpus('unsc', 'UN', 'United Nations Security Council'),
)
POLICY_CODES = frozenset(item.public_code.lower() for item in POLICY_CATALOG)


class PolicyJurisdiction(StrEnum):
    US_CA = 'US-CA'
    US_TX = 'US-TX'
    US_WA = 'US-WA'
    US_FL = 'US-FL'
    US_FL_MIAMI = 'US-FL-MIAMI'
    US_FL_MIAMI_DADE = 'US-FL-MIAMI-DADE'
    US = 'US'
    SG = 'SG'
    UK = 'UK'
    KZ = 'KZ'
    EAEU = 'EAEU'
    EU = 'EU'
    UN = 'UN'

    @classmethod
    def _missing_(cls, value: object):
        raw = str(value or '').strip().lower()
        if raw.startswith('policy:'):
            raw = raw.split(':', 2)[1]
        raw = raw.replace('_', '-')
        for item in POLICY_CATALOG:
            if raw in (item.key.replace('_', '-'), item.public_code.lower()):
                return cls(item.public_code)
        return None
