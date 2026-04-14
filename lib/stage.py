DOCUMENT_STAGE_FAILED = -1
DOCUMENT_STAGE_FETCHED = 0
DOCUMENT_STAGE_PARSED = 1
DOCUMENT_STAGE_EMBEDDED = 2

# Stage semantics:
# -1: processing failed before the document reached a stable parsed state.
#  0: fetched metadata row, pending parse/postprocess.
#  1: parsed/postprocessed and eligible for text retrieval/publication.
#  2: embedding completed; vector retrieval can use the document too.
DOCUMENT_SEARCH_MIN_STAGE = DOCUMENT_STAGE_PARSED


__all__ = [
    'DOCUMENT_SEARCH_MIN_STAGE',
    'DOCUMENT_STAGE_EMBEDDED',
    'DOCUMENT_STAGE_FAILED',
    'DOCUMENT_STAGE_FETCHED',
    'DOCUMENT_STAGE_PARSED',
]
