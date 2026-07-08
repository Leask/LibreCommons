from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, Optional

from lib.retrieval import MAX_AUTHORS_AND_ORGS


DisclosureProfile = Literal['compact', 'full']

DEFAULT_COMPACT_ITEMS = 5
DEFAULT_COMPACT_TEXT_CHARS = 1200
DEFAULT_MARKDOWN_MAX_CHARS = 12000
MAX_COMPACT_ITEMS = 20
MAX_COMPACT_TEXT_CHARS = 4000
MAX_MARKDOWN_CHARS = 50000
MIN_TEXT_CHARS = 256

SEARCH_TOOL_NAMES = {
    'query_arxiv_tool',
    'query_pubmed_tool',
    'query_policy_tool',
}
TOOL_SOURCE_MAP = {
    'query_arxiv_tool': 'arxiv',
    'query_pubmed_tool': 'pubmed',
    'query_policy_tool': 'policy',
}

ARXIV_DEFAULT_COMPACT_FIELDS = (
    'id',
    'title',
    'abstract',
    'authors',
    'organizations',
    'categories',
    'publish_date',
    'citation_count',
    'doi',
    'url',
    'url_source',
    'url_markdown',
)
ARXIV_ALLOWED_COMPACT_FIELDS = ARXIV_DEFAULT_COMPACT_FIELDS + (
    'introduction',
    'license',
)

PUBMED_DEFAULT_COMPACT_FIELDS = (
    'id',
    'title',
    'abstract',
    'authors',
    'journal',
    'doi',
    'categories',
    'publish_date',
    'citation_count',
    'extended',
    'url',
    'url_source',
    'url_markdown',
)
PUBMED_ALLOWED_COMPACT_FIELDS = PUBMED_DEFAULT_COMPACT_FIELDS + (
    'introduction',
    'organizations',
    'license',
)

POLICY_DEFAULT_COMPACT_FIELDS = (
    'id',
    'title',
    'abstract',
    'publish_date',
    'journal',
    'extended',
    'url',
    'url_source',
    'url_markdown',
)
POLICY_ALLOWED_COMPACT_FIELDS = POLICY_DEFAULT_COMPACT_FIELDS + (
    'introduction',
    'authors',
    'organizations',
    'categories',
    'license',
)

REQUIRED_COMPACT_FIELDS = ('id', 'title')
COMPACT_TEXT_FIELDS = {'abstract', 'introduction'}


class SearchToolDocuments(list[Any]):
    def __init__(
        self,
        documents: list[Any],
        *,
        fields: Optional[list[str]] = None,
    ) -> None:
        super().__init__(documents)
        self.fields = fields


def normalize_profile(profile: Optional[str], default: DisclosureProfile) -> DisclosureProfile:
    if profile is None:
        return default
    normalized = str(profile).strip().lower()
    if normalized == 'compact':
        return 'compact'
    if normalized == 'full':
        return 'full'
    raise ValueError(f'Unsupported disclosure profile: {profile}')


def normalize_limit(value: Optional[int], default: int, maximum: int) -> int:
    if value is None:
        return default
    return min(max(1, int(value)), maximum)


def normalize_text_chars(value: Optional[int], default: int) -> int:
    if value is None:
        return default
    return min(max(MIN_TEXT_CHARS, int(value)), MAX_COMPACT_TEXT_CHARS)


def normalize_markdown_chars(value: Optional[int], default: int) -> int:
    if value is None:
        return default
    return min(max(1, int(value)), MAX_MARKDOWN_CHARS)


def has_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return True


def truncate_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return f'{value[:limit].rstrip()}\n...[truncated]'


def _compact_list_field(key: str, value: list[Any]) -> list[Any]:
    if key in {'authors', 'organizations'}:
        return value[:MAX_AUTHORS_AND_ORGS + 1]
    if key == 'categories':
        return value[:8]
    return value


def _compact_field_value(key: str, value: Any, text_chars: int) -> Any:
    if isinstance(value, str) and key in COMPACT_TEXT_FIELDS:
        return truncate_text(value, text_chars)
    if isinstance(value, list):
        return _compact_list_field(key, value)
    return value


def compact_extended_field(value: Any, source: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    if source == 'policy':
        keep_keys = {
            'issuing_body',
            'jurisdiction_code',
            'jurisdiction_name',
            'instrument',
            'bindingness',
            'binding_scope',
            'doc_status',
        }
    elif source == 'pubmed':
        keep_keys = {
            'citation_score',
            'impact_score',
            'pmid',
        }
    else:
        keep_keys = set()
    return {
        key: value.get(key)
        for key in keep_keys
        if has_value(value.get(key))
    }


def source_from_tool_name(tool_name: str) -> str:
    try:
        return TOOL_SOURCE_MAP[tool_name]
    except KeyError as exc:
        raise ValueError(f'Unsupported search tool: {tool_name}') from exc


def compact_keys_for_source(source: str) -> tuple[str, ...]:
    if source == 'pubmed':
        return PUBMED_DEFAULT_COMPACT_FIELDS
    if source == 'policy':
        return POLICY_DEFAULT_COMPACT_FIELDS
    if source == 'arxiv':
        return ARXIV_DEFAULT_COMPACT_FIELDS
    raise ValueError(f'Unsupported disclosure source: {source}')


def allowed_compact_fields_for_source(source: str) -> tuple[str, ...]:
    if source == 'pubmed':
        return PUBMED_ALLOWED_COMPACT_FIELDS
    if source == 'policy':
        return POLICY_ALLOWED_COMPACT_FIELDS
    if source == 'arxiv':
        return ARXIV_ALLOWED_COMPACT_FIELDS
    raise ValueError(f'Unsupported disclosure source: {source}')


def compact_fields_for_source(
    source: str,
    fields: Optional[list[str]] = None,
) -> tuple[str, ...]:
    if fields is None:
        return compact_keys_for_source(source)

    allowed = allowed_compact_fields_for_source(source)
    allowed_set = set(allowed)
    selected: list[str] = []
    invalid: list[str] = []
    for raw_field in fields:
        field = str(raw_field).strip()
        if not field:
            continue
        if field not in allowed_set:
            invalid.append(field)
            continue
        if field not in selected:
            selected.append(field)

    if invalid:
        invalid_text = ', '.join(sorted(set(invalid)))
        raise ValueError(
            f'Unsupported compact fields for {source}: {invalid_text}'
        )

    for required in reversed(REQUIRED_COMPACT_FIELDS):
        if required in allowed_set and required not in selected:
            selected.insert(0, required)
    return tuple(selected)


def compact_search_result_entry(
    result: Mapping[str, Any],
    *,
    source: str,
    text_chars: int = DEFAULT_COMPACT_TEXT_CHARS,
    fields: Optional[list[str]] = None,
    truncated_fields: Optional[set[str]] = None,
) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key in compact_fields_for_source(source, fields):
        if key not in result:
            continue
        value = result[key]
        if truncated_fields is not None:
            if (
                key in COMPACT_TEXT_FIELDS
                and isinstance(value, str)
                and len(value) > text_chars
            ):
                truncated_fields.add(key)
            if key in {'authors', 'organizations'} and isinstance(value, list):
                if len(value) > MAX_AUTHORS_AND_ORGS + 1:
                    truncated_fields.add(key)
            if key == 'categories' and isinstance(value, list) and len(value) > 8:
                truncated_fields.add(key)
        if key == 'extended':
            value = compact_extended_field(value, source)
        else:
            value = _compact_field_value(key, value, text_chars)
        if not has_value(value):
            continue
        compact[key] = value
    return compact


def compact_search_documents(
    documents: list[Any],
    *,
    source: str,
    max_items: Optional[int] = None,
    text_chars: Optional[int] = None,
    fields: Optional[list[str]] = None,
    include_context: bool = True,
) -> dict[str, Any] | list[Any]:
    item_limit = normalize_limit(
        max_items,
        DEFAULT_COMPACT_ITEMS,
        MAX_COMPACT_ITEMS,
    )
    char_limit = normalize_text_chars(text_chars, DEFAULT_COMPACT_TEXT_CHARS)
    selected_fields = compact_fields_for_source(source, fields)
    available_fields = allowed_compact_fields_for_source(source)
    compact_documents: list[Any] = []
    truncated_fields: set[str] = set()
    for item in documents[:item_limit]:
        if isinstance(item, Mapping):
            compact_documents.append(
                compact_search_result_entry(
                    item,
                    source=source,
                    text_chars=char_limit,
                    fields=list(selected_fields),
                    truncated_fields=truncated_fields,
                )
            )
        else:
            compact_documents.append(item)

    if not include_context:
        return compact_documents

    truncated = len(documents) > item_limit or bool(truncated_fields)
    omitted_fields = [
        field for field in available_fields if field not in selected_fields
    ]
    return {
        'documents': compact_documents,
        '_context': {
            'profile': 'compact',
            'truncated': truncated,
            'truncated_fields': sorted(truncated_fields),
            'returned_fields': list(selected_fields),
            'available_fields': list(available_fields),
            'omitted_fields': omitted_fields,
            'full_available': True,
            'budget': {
                'max_items': item_limit,
                'abstract_chars': char_limit,
                'text_chars': char_limit,
            },
            'next_steps': [
                'Use /api/meta/{identifier} for complete metadata.',
                'Use query_chunks_in_document for relevant chunks in a known document.',
                'Use markdown with full=true only when complete markdown is required.',
            ],
        },
    }


def bounded_markdown_response(
    markdown: str,
    *,
    start_char: int = 0,
    max_chars: Optional[int] = DEFAULT_MARKDOWN_MAX_CHARS,
    profile: DisclosureProfile = 'compact',
) -> dict[str, Any]:
    safe_start = max(0, int(start_char or 0))
    if profile == 'full':
        return {
            'markdown': markdown,
            '_context': {
                'profile': 'full',
                'truncated': False,
                'full_available': True,
            },
        }

    char_limit = normalize_markdown_chars(max_chars, DEFAULT_MARKDOWN_MAX_CHARS)
    end_char = min(len(markdown), safe_start + char_limit)
    content = markdown[safe_start:end_char]
    truncated = end_char < len(markdown)
    return {
        'markdown': content,
        'start_char': safe_start,
        'end_char': end_char,
        'truncated': truncated,
        'next_start_char': end_char if truncated else None,
        '_context': {
            'profile': 'compact',
            'truncated': truncated,
            'full_available': True,
            'budget': {
                'start_char': safe_start,
                'max_chars': char_limit,
            },
            'next_steps': [
                'Request the next range with start_char=next_start_char.',
                'Use full=true only when complete markdown is required.',
                'Use query_chunks_in_document for query-focused evidence.',
            ],
        },
    }
