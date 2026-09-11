"""Offline policy release preparation; never changes serving tables.

Run on Elm with peer authentication, or set PG* connection variables. The
release suffix isolates candidates, dimensions and audit records. No II42 or
vector index is created here. Run a bounded pilot before the full import.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from typing import Iterator
from uuid import UUID, uuid5

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


RELEASE = 'r260908'
SOURCES = (
    'sage_us_fl',
    'sage_us_miami',
    'sage_sg',
    'sage_uk',
    'sage_us_ca',
    'sage_us_wa',
    'sage_kz_full',
    'sage_kz',
)
CORPUS_CODES = {
    'US-CA': 'ca',
    'US-TX': 'tx',
    'US-WA': 'wa',
    'US-FL': 'fl',
    'US-FL-MIAMI': 'miami',
    'US-FL-MIAMI-DADE': 'miami_dade',
    'US': 'us',
    'SG': 'sg',
    'UK': 'uk',
    'GB': 'uk',
    'KZ': 'kz',
    'KZ-AIFC': 'kz',
    'KZ-INTL': 'kz',
    'EAEU': 'eaeu',
    'EU': 'eu',
    'UN': 'unsc',
}
CORPUS_SOURCES = {
    'ca': ('us_ca',),
    'wa': ('us_wa',),
    'fl': ('us_fl',),
    'us': ('us_fl',),
    'miami': ('us_fl', 'us_miami'),
    'miami_dade': ('us_fl', 'us_miami'),
    'sg': ('sg',),
    'uk': ('uk',),
    'kz': ('kz_full', 'kz'),
    'eaeu': ('kz_full', 'kz'),
}
DOC_NAMESPACE = UUID('b2f96701-aa9a-44ae-9608-98d63b73b191')


def normalize_code(code: str) -> str:
    return code.strip().upper().replace(':', '-').replace('_', '-')


def split_text(text: str, limit: int = 1536) -> Iterator[tuple[int, int, str]]:
    """Bounded Unicode chunks with exact, half-open source offsets.

    Paragraph/sentence/word boundaries are preferred. A long token is split
    at the limit; no text is dropped and no language-specific tokenizer or
    model download is required for offline ingestion.
    """
    if limit < 32:
        raise ValueError('Chunk limit must be at least 32 characters')
    start = 0
    while start < len(text):
        end = min(start + limit, len(text))
        if end < len(text):
            lower = start + limit // 2
            for delimiter in ('\n\n', '\n', '. ', ' '):
                boundary = text.rfind(delimiter, lower, end)
                if boundary >= lower:
                    end = boundary + len(delimiter)
                    break
        content = text[start:end]
        if content.strip():
            yield start, end, content
        start = end


def table(name: str) -> sql.Identifier:
    return sql.Identifier('commons', f'{name}_{RELEASE}')


def log(event: str, **values) -> None:
    print(json.dumps({'event': event, **values}, default=str), flush=True)


def initialize(conn) -> None:
    for name in ('jurisdiction', 'issuing_body', 'source'):
        original = sql.Identifier('commons', f'data_policy_{name}')
        target = table(f'data_policy_{name}')
        exists = conn.execute(
            'SELECT to_regclass(%s)', (f'commons.data_policy_{name}_{RELEASE}',)
        ).fetchone()['to_regclass']
        if not exists:
            conn.execute(
                sql.SQL(
                    'CREATE TABLE {} (LIKE {} INCLUDING ALL EXCLUDING INDEXES)'
                ).format(target, original)
            )
            conn.execute(
                sql.SQL('INSERT INTO {} SELECT * FROM {}').format(
                    target,
                    original,
                )
            )
    conn.execute(
        sql.SQL("""
        CREATE TABLE IF NOT EXISTS {} (
            source_schema text PRIMARY KEY,
            imported_at timestamptz NOT NULL DEFAULT now(),
            document_count bigint NOT NULL,
            pilot_limit integer,
            notes jsonb NOT NULL DEFAULT '{{}}'
        )
    """).format(table('policy_release_audit'))
    )


def import_dimensions(conn, schema: str) -> dict[str, dict[str, str]]:
    maps: dict[str, dict[str, str]] = {}
    for name in ('jurisdiction', 'issuing_body', 'source'):
        target = table(f'data_policy_{name}')
        rows = conn.execute(
            sql.SQL('SELECT * FROM {}').format(
                sql.Identifier(schema, name),
            )
        ).fetchall()
        existing = conn.execute(
            sql.SQL('SELECT * FROM {}').format(
                target,
            )
        ).fetchall()
        maps[name] = {}

        def identity(row):
            if name == 'jurisdiction':
                return normalize_code(row['code'])
            if name == 'source':
                return row['slug']
            return (str(row['jurisdiction_id']), row['kind'], row['name'])

        by_key = {identity(row): row for row in existing}
        pending = []
        for source in rows:
            row = dict(source)
            if name != 'jurisdiction':
                row['jurisdiction_id'] = maps['jurisdiction'].get(
                    str(row['jurisdiction_id']),
                )
                if name == 'source' and row['issuing_body_id']:
                    row['issuing_body_id'] = maps['issuing_body'][
                        str(row['issuing_body_id'])
                    ]
            key = identity(row)
            found = by_key.get(key)
            if found:
                if name == 'source':
                    old_url = (found['homepage_url'] or '').rstrip('/')
                    new_url = (row['homepage_url'] or '').rstrip('/')
                    if old_url and new_url and old_url != new_url:
                        if found['name'] != row['name'] or str(
                            found['jurisdiction_id']
                        ) != str(row['jurisdiction_id']):
                            raise ValueError(f'Source identity collision: {key}')
                        # The same publisher can move between official portals.
                        # Keep the preferred source and retain the old endpoint.
                        conn.execute(
                            sql.SQL(
                                'UPDATE {} SET extras=extras || '
                                "jsonb_build_object('release_source_aliases', "
                                "COALESCE(extras->'release_source_aliases','[]') "
                                '|| %s::jsonb) WHERE id=%s'
                            ).format(target),
                            (
                                Jsonb(
                                    [
                                        {
                                            'schema': schema,
                                            'id': str(source['id']),
                                            'homepage_url': row['homepage_url'],
                                        }
                                    ]
                                ),
                                found['id'],
                            ),
                        )
                mapped = str(found['id'])
            else:
                mapped = str(uuid5(DOC_NAMESPACE, f'{name}:{key}'))
                row['id'] = mapped
                if name == 'jurisdiction':
                    row['code'] = key
                    row['code_canonical'] = key
                if name == 'source':
                    row['default_language'] = row['default_language'] or 'und'
                row['extras'] = {
                    **(row.get('extras') or {}),
                    'release_origin': {'schema': schema, 'id': str(source['id'])},
                }
                pending.append(row)
                by_key[key] = row
            maps[name][str(source['id'])] = mapped
        for row in pending:
            if name == 'jurisdiction' and row.get('parent_id'):
                row['parent_id'] = maps[name][str(row['parent_id'])]
            payload = json.loads(json.dumps(row, default=str))
            conn.execute(
                sql.SQL(
                    'INSERT INTO {} SELECT * FROM jsonb_populate_record(NULL::{}, %s)'
                ).format(
                    target,
                    target,
                ),
                (Jsonb(payload),),
            )
        log('dimensions', source=schema, dimension=name, added=len(pending))
    return maps


def import_sage(conn, schema: str, limit: int | None) -> None:
    previous = conn.execute(
        sql.SQL('SELECT * FROM {} WHERE source_schema=%s').format(
            table('policy_release_audit')
        ),
        (schema,),
    ).fetchone()
    if previous:
        raise ValueError(f'{schema} already prepared: {previous}')
    maps = import_dimensions(conn, schema)
    conn.execute(
        'CREATE TEMP TABLE release_id_map '
        '(kind text, old_id uuid, new_id uuid) ON COMMIT DROP'
    )
    with conn.cursor().copy('COPY release_id_map FROM STDIN') as copy:
        for kind, mapping in maps.items():
            for old, new in mapping.items():
                copy.write_row((kind, old, new))
    target = table(f'policy_candidate_{schema.removeprefix("sage_")}')
    conn.execute(
        sql.SQL(
            'CREATE TABLE {} (LIKE commons.data_policy_ca '
            'INCLUDING DEFAULTS INCLUDING CONSTRAINTS)'
        ).format(
            target,
        )
    )
    limit_sql = sql.SQL('LIMIT {}').format(sql.Literal(limit)) if limit else sql.SQL('')
    # Sort only identifiers and small version fields, not full text values.
    statement = sql.SQL("""
        WITH chosen AS MATERIALIZED (
            SELECT DISTINCT ON (w.id) w.id AS work_id, v.id AS version_id,
                   t.id AS text_id
            FROM {s}.doc_work w
            JOIN {s}.doc_version v ON v.doc_work_id=w.id
            JOIN {s}.doc_text t ON t.doc_version_id=v.id
            WHERE length(btrim(t.text_content)) > 0
              AND lower(btrim(t.text_content)) NOT IN ('nan','none','null','n/a','undefined')
              AND (octet_length(t.text_content)>10000
                   OR btrim(left(t.text_content,10000)) IS DISTINCT FROM btrim(w.title))
              AND t.quality->>'rag_indexing_eligible' IS DISTINCT FROM 'false'
              AND t.quality->>'disposition' IS DISTINCT FROM 'store_only'
              AND w.extras->>'relation_stub' IS DISTINCT FROM 'true'
              AND t.extras->>'record_type' IS DISTINCT FROM 'discovered_file'
              AND w.extras->>'record_type' IS DISTINCT FROM 'discovered_file'
            ORDER BY w.id,
                (lower(replace(COALESCE(t.language,'und'), '_', '-')) IN ('en','eng')
                 OR lower(COALESCE(t.language,'und')) LIKE 'en-%%') DESC,
                COALESCE(v.published_at,v.authored_at) DESC NULLS LAST,
                v.created_at DESC, t.extracted_at DESC, t.id
            {limit}
        )
        INSERT INTO {target}
        SELECT w.id, j.new_id, ib.new_id,
               w.instrument::text::commons.instrument_type,
               w.binding::text::commons.bindingness,
               w.binding_scope::text::commons.binding_scope,
               COALESCE(NULLIF(t.extras->>'title',''),
                   CASE WHEN {schema} LIKE 'sage_kz%%'
                        AND t.language='en' AND t.text_content LIKE 'Title: %%'
                        THEN NULLIF(btrim(substr(split_part(t.text_content,E'\\n',1),7)),'')
                   END,w.title),
               w.canonical_citation,w.canonical_key,
               COALESCE(w.language,'und'),w.description,w.created_at,w.extras,
               src.new_id,v.status::text::commons.doc_status,
               v.kind::text::commons.version_kind,
               v.workflow_status::text::commons.workflow_status,
               v.version_label,v.authored_at,v.effective_from,v.effective_to,
               v.as_of_date,v.language,v.is_consolidated,v.is_amendment,
               v.notes,v.created_at,v.extras,t.extractor,t.extractor_version,
               t.extracted_at,COALESCE(t.language,'und'),t.quality,
               sha256(convert_to(t.text_content,'UTF8')),t.text_content,
               COALESCE(t.extras,'{{}}'::jsonb) || jsonb_build_object(
                   'release_origin',jsonb_build_object(
                       'schema',{schema},'work_id',w.id,'version_id',v.id,
                       'text_id',t.id,'selection','english_then_latest_valid',
                       'original_title',w.title,
                       'original_jurisdiction',sj.code,
                       'publication_date_raw',v.published_at)),
               CASE WHEN v.published_at BETWEEN DATE '1700-01-01' AND current_date
                    THEN to_char(v.published_at,'YYYYMMDD')::int END
        FROM chosen c
        JOIN {s}.doc_work w ON w.id=c.work_id
        JOIN {s}.doc_version v ON v.id=c.version_id
        JOIN {s}.doc_text t ON t.id=c.text_id
        JOIN {s}.jurisdiction sj ON sj.id=w.jurisdiction_id
        JOIN release_id_map j ON j.kind='jurisdiction' AND j.old_id=w.jurisdiction_id
        LEFT JOIN release_id_map ib ON ib.kind='issuing_body' AND ib.old_id=w.issuing_body_id
        LEFT JOIN release_id_map src ON src.kind='source' AND src.old_id=v.origin_source_id
    """).format(
        s=sql.Identifier(schema),
        target=target,
        limit=limit_sql,
        schema=sql.Literal(schema),
    )
    count = conn.execute(statement).rowcount
    conn.execute(
        sql.SQL(
            'INSERT INTO {} '
            '(source_schema,document_count,pilot_limit) '
            'VALUES (%s,%s,%s)'
        ).format(table('policy_release_audit')),
        (schema, count, limit),
    )
    log('source_prepared', source=schema, documents=count, pilot_limit=limit)


def chunk_candidate(conn, name: str) -> None:
    """Rechunk a candidate in a separate transaction, with bounded RAM."""
    source = table(name)
    target = table(f'{name}_chunks')
    conn.execute(
        sql.SQL("""
        CREATE TABLE {} (
            id uuid NOT NULL, doc_id uuid NOT NULL, ordinal integer NOT NULL,
            char_start integer NOT NULL, char_end integer NOT NULL,
            heading_path text, content text NOT NULL, extras jsonb NOT NULL,
            source_slug text, content_chars integer NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """).format(target)
    )
    count = 0
    documents = 0
    # COPY owns the writer connection until completion; stream source rows
    # through a separate read-only connection instead of interleaving FETCH.
    with (
        psycopg.connect(conn.info.dsn, row_factory=dict_row) as reader,
        reader.cursor(name='release_chunk_source') as cursor,
    ):
        reader.read_only = True
        cursor.itersize = 20
        cursor.execute(
            sql.SQL(
                'SELECT d.id,d.text_content,s.slug FROM {} d '
                'LEFT JOIN {} s ON s.id=d.origin_source_id'
            ).format(
                source,
                table('data_policy_source'),
            )
        )
        with conn.cursor().copy(
            sql.SQL(
                'COPY {} (id,doc_id,ordinal,char_start,'
                'char_end,heading_path,content,extras,'
                'source_slug,content_chars) FROM STDIN'
            ).format(target)
        ) as copy:
            for row in cursor:
                documents += 1
                for ordinal, (start, end, content) in enumerate(
                    split_text(row['text_content'])
                ):
                    chunk_id = uuid5(
                        row['id'],
                        f'{start}:{end}:{hashlib.sha256(content.encode()).hexdigest()}',
                    )
                    copy.write_row(
                        (
                            chunk_id,
                            row['id'],
                            ordinal,
                            start,
                            end,
                            None,
                            content,
                            Jsonb({}),
                            row['slug'],
                            len(content),
                        )
                    )
                    count += 1
                if documents % 10000 == 0:
                    log('chunk_progress', table=name, documents=documents, chunks=count)
    log('chunks_prepared', table=name, documents=documents, chunks=count)


def finalize_corpus(conn, corpus: str) -> None:
    """Select the released representation while retaining existing public IDs.

    The serving table is read only. All original candidates remain available
    for audit; ranking never destroys a source record or an older public table.
    """
    sources = CORPUS_SOURCES[corpus]
    unions = []
    for source in sources:
        # Full KZ wins a tied version over the known capped legacy capture.
        priority = 10 if source == 'kz' else 100
        unions.append(
            sql.SQL('SELECT d.*, {} AS release_priority FROM {} d').format(
                sql.Literal(priority),
                table(f'policy_candidate_{source}'),
            )
        )
    current = sql.Identifier('commons', f'data_policy_{corpus}')
    has_current = corpus in ('ca', 'wa')
    if has_current:
        # The online WA baseline is the later, cleaned capture. The source
        # named sage_us_wa also includes 2023 WAC archives; a newly imported
        # schema does not establish a newer legal edition. Keep the verified
        # baseline for equal/unknown publication dates, while a demonstrably
        # newer valid publication (or English representation) still wins.
        priority = 200 if corpus == 'wa' else 50
        unions.append(
            sql.SQL('SELECT d.*, {} AS release_priority FROM {} d').format(
                sql.Literal(priority),
                current,
            )
        )
    target = table(f'data_policy_{corpus}')
    conn.execute(
        sql.SQL(
            'CREATE TABLE {} (LIKE commons.data_policy_ca '
            'INCLUDING DEFAULTS INCLUDING CONSTRAINTS)'
        ).format(target)
    )
    columns = [
        row['column_name']
        for row in conn.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_schema='commons' AND table_name='data_policy_ca'
        ORDER BY ordinal_position
    """)
    ]
    projection = []
    for column in columns:
        if column == 'id' and has_current:
            projection.append(sql.SQL('COALESCE(old.id, selected.id)'))
        else:
            projection.append(sql.SQL('selected.{}').format(sql.Identifier(column)))
    existing_join = sql.SQL('')
    if has_current:
        existing_join = sql.SQL(
            'LEFT JOIN {} old ON '
            'old.jurisdiction_id=selected.jurisdiction_id '
            'AND old.canonical_key=selected.canonical_key'
        ).format(current)
    codes = [code for code, key in CORPUS_CODES.items() if key == corpus]
    statement = sql.SQL("""
        WITH candidates AS ({candidates}), selected AS (
            SELECT DISTINCT ON (d.jurisdiction_id,d.canonical_key) d.*
            FROM candidates d
            JOIN {jurisdictions} j ON j.id=d.jurisdiction_id
            WHERE j.code=ANY(%s)
            ORDER BY d.jurisdiction_id,d.canonical_key,
                     (lower(d.language) IN ('en','eng') OR lower(d.language) LIKE 'en-%%') DESC,
                     d.publish_date DESC NULLS LAST,
                     d.release_priority DESC,d.version_created_at DESC,
                     d.extracted_at DESC,d.id
        )
        INSERT INTO {target}
        SELECT {projection} FROM selected {existing_join}
    """).format(
        candidates=sql.SQL(' UNION ALL ').join(unions),
        jurisdictions=table('data_policy_jurisdiction'),
        target=target,
        projection=sql.SQL(',').join(projection),
        existing_join=existing_join,
    )
    count = conn.execute(statement, (codes,)).rowcount
    log('corpus_finalized', corpus=corpus, documents=count)


def legacy_dimensions(conn, corpus: str) -> tuple[str, str, str]:
    code, name, homepage = {
        'eu': ('EU', 'European Union', 'https://eur-lex.europa.eu/'),
        'unsc': (
            'UN',
            'United Nations Security Council',
            'https://digitallibrary.un.org/',
        ),
    }[corpus]
    jid = str(uuid5(DOC_NAMESPACE, f'jurisdiction:{code}'))
    bid = str(uuid5(DOC_NAMESPACE, f'issuing_body:{code}:{name}'))
    sid = str(uuid5(DOC_NAMESPACE, f'source:legacy_{corpus}'))
    conn.execute(
        sql.SQL(
            'INSERT INTO {} '
            '(id,kind,path_label,code,code_canonical,name,jurisdiction_path,extras) '
            "VALUES (%s,'intl_org',%s,%s,%s,%s,%s,'{{}}')"
        ).format(
            table('data_policy_jurisdiction'),
        ),
        (jid, corpus, code, code, name, corpus),
    )
    conn.execute(
        sql.SQL(
            'INSERT INTO {} '
            '(id,jurisdiction_id,kind,name,external_ids,extras) '
            "VALUES (%s,%s,'intl_org_body',%s,'{{}}','{{}}')"
        ).format(
            table('data_policy_issuing_body'),
        ),
        (bid, jid, name),
    )
    conn.execute(
        sql.SQL(
            'INSERT INTO {} '
            '(id,jurisdiction_id,issuing_body_id,name,role,slug,'
            'access_method,homepage_url,default_language,extras) '
            "VALUES (%s,%s,%s,%s,'archive',%s,'other',%s,'en','{{}}')"
        ).format(
            table('data_policy_source'),
        ),
        (sid, jid, bid, name, f'legacy_{corpus}', homepage),
    )
    return jid, bid, sid


def import_legacy(conn, corpus: str) -> None:
    jid, bid, sid = legacy_dimensions(conn, corpus)
    target = table(f'data_policy_{corpus}')
    conn.execute(
        sql.SQL(
            'CREATE TABLE {} (LIKE commons.data_policy_ca '
            'INCLUDING DEFAULTS INCLUDING CONSTRAINTS)'
        ).format(target)
    )
    defaults = {
        'jurisdiction_id': jid,
        'issuing_body_id': bid,
        'origin_source_id': sid,
        'instrument': 'other',
        'binding': 'binding' if corpus == 'eu' else 'unknown',
        'binding_scope': 'unspecified',
        'work_language': 'en',
        'language': 'en',
        'version_language': 'en',
        'work_extras': {},
        'version_extras': {},
        'quality': {},
        'extras': {},
        'status': 'unknown',
        'kind': 'other',
        'is_consolidated': False,
        'is_amendment': False,
        'extractor': f'commons_legacy_{corpus}',
        'extractor_version': '2026-09',
    }
    if corpus == 'eu':
        # Keep CELEX relations and subject names, not only numeric foreign IDs.
        for name, relation in (
            ('citations', 'ts_eurlex_act_citations'),
            ('amendments', 'ts_eurlex_act_amendments'),
            ('legal_bases', 'ts_eurlex_legal_bases'),
        ):
            conn.execute(
                sql.SQL(
                    'CREATE TEMP TABLE {} ON COMMIT DROP AS '
                    "SELECT act_id,jsonb_agg(to_jsonb(r)-'act_id') AS data "
                    'FROM {} r GROUP BY act_id'
                ).format(
                    sql.Identifier(f'release_{name}'),
                    sql.Identifier('eurlex', relation),
                )
            )
            conn.execute(
                sql.SQL('ANALYZE {}').format(
                    sql.Identifier(f'release_{name}'),
                )
            )
        rows_sql = sql.SQL("""
            SELECT a.act_uuid AS id,a.celex AS canonical_key,a.celex AS citation,
                   a.act_name AS title,a.act_raw_text AS content,'en' AS language,
                   a.date_publication AS publication,a.ingest_ts AS extracted,
                   COALESCE(NULLIF(a.eli_link,''),a.eurlex_link) AS url,
                   CASE WHEN t.act_type ILIKE '%%regulation%%' THEN 'regulation'
                        WHEN t.act_type ILIKE 'directive%%' THEN 'directive'
                        ELSE 'order' END AS instrument,
                   'publication' AS kind,
                   to_jsonb(a)-'act_raw_text' || jsonb_build_object(
                       'original_act_type',t.act_type,
                       'citations',cit.data,'amendments',amd.data,'legal_bases',lb.data,
                       'authors',(SELECT jsonb_agg(x.author_name) FROM eurlex.ts_eurlex_act_authors r
                                  JOIN eurlex.ts_eurlex_authors x USING(author_id) WHERE r.act_id=a.act_id),
                       'subjects',(SELECT jsonb_agg(x.subject) FROM eurlex.ts_eurlex_act_subjects r
                                   JOIN eurlex.ts_eurlex_subject_matters x USING(subject_id) WHERE r.act_id=a.act_id),
                       'eurovoc',(SELECT jsonb_agg(x.term) FROM eurlex.ts_eurlex_act_eurovoc r
                                  JOIN eurlex.ts_eurlex_eurovoc_terms x USING(term_id) WHERE r.act_id=a.act_id)
                   ) AS provenance
            FROM eurlex.ts_eurlex_acts a
            LEFT JOIN eurlex.ts_eurlex_act_types t USING(act_type_id)
            LEFT JOIN release_citations cit USING(act_id)
            LEFT JOIN release_amendments amd USING(act_id)
            LEFT JOIN release_legal_bases lb USING(act_id)
            WHERE a.ready AND length(btrim(a.act_raw_text))>0
              AND lower(btrim(a.act_raw_text)) NOT IN ('nan','none','null','n/a','undefined')
        """)
    else:
        rows_sql = sql.SQL("""
            WITH representations AS (
                SELECT DISTINCT ON (t.document_id,t.text_type) t.*
                FROM unsc.ts_unsc_document_texts t
                WHERE length(btrim(t.text_content))>0
                  AND lower(btrim(t.text_content)) NOT IN ('nan','none','null','n/a','undefined')
                ORDER BY t.document_id,t.text_type,(t.lang='en') DESC,
                         length(t.text_content) DESC,t.lang
            ), raw AS (
                SELECT md5(d.document_uuid::text||':'||t.text_type)::uuid AS id,
                       CASE t.text_type WHEN 'resolution' THEN d.symbol
                           WHEN 'meeting' THEN COALESCE(NULLIF(d.meeting_record,''),d.symbol||':meeting')
                           ELSE COALESCE(NULLIF(d.draft,''),d.symbol||':draft') END AS canonical_key,
                       d.symbol AS citation,
                       CASE t.text_type WHEN 'resolution' THEN d.title
                           WHEN 'meeting' THEN 'Meeting record: '||COALESCE(NULLIF(d.meeting_record,''),d.symbol)
                           ELSE 'Draft related to '||d.symbol END AS title,
                       t.text_content AS content,t.lang AS language,
                       CASE WHEN t.text_type='resolution' THEN d.doc_date END AS publication,
                       d.ingest_ts AS extracted,u.url,
                       CASE WHEN t.text_type='meeting' THEN 'hearing_transcript' ELSE 'other' END AS instrument,
                       CASE WHEN t.text_type='resolution' THEN 'decision' ELSE 'other' END AS kind,
                       to_jsonb(d) || jsonb_build_object('text_type',t.text_type,
                           'related_resolution',d.symbol,'vote',to_jsonb(v)) AS provenance
                FROM representations t JOIN unsc.ts_unsc_documents d ON d.document_id=t.document_id
                LEFT JOIN unsc.ts_unsc_votes v ON v.document_id=d.document_id
                LEFT JOIN LATERAL (
                    SELECT url FROM unsc.ts_unsc_document_urls u
                    WHERE u.document_id=d.document_id AND u.lang=t.lang
                      AND u.url_type=CASE WHEN t.text_type='resolution' THEN 'res' ELSE t.text_type END
                    ORDER BY url LIMIT 1
                ) u ON true
                WHERE d.ready
            )
            SELECT DISTINCT ON (canonical_key) * FROM raw
            ORDER BY canonical_key,(language='en') DESC,extracted DESC,id
        """)
    statement = sql.SQL("""
        WITH legacy AS ({rows}), payloads AS MATERIALIZED (
            SELECT %s::jsonb || jsonb_build_object(
                'id',id,'canonical_key',canonical_key,'canonical_citation',citation,
                'title',title,'description',left(content,1500),'text_content',content,
                'instrument',instrument,'kind',kind,
                'language',language,'work_language',language,'version_language',language,
                'work_created_at',extracted,'version_created_at',extracted,'extracted_at',extracted,
                'text_sha256',E'\\\\x'||encode(sha256(convert_to(content,'UTF8')),'hex'),
                'publish_date',CASE WHEN publication BETWEEN DATE '1700-01-01' AND current_date
                                    THEN to_char(publication,'YYYYMMDD')::int END,
                'extras',jsonb_build_object('url',url,'legacy',provenance,
                    'release_origin',jsonb_build_object('schema',{schema},'publication_date_raw',publication))
            ) AS payload FROM legacy
        )
        INSERT INTO {target}
        SELECT record.* FROM payloads
        CROSS JOIN LATERAL jsonb_populate_record(NULL::{target},payload) record
    """).format(rows=rows_sql, target=target, schema=sql.Literal(corpus))
    count = conn.execute(statement, (Jsonb(defaults),)).rowcount
    conn.execute(
        sql.SQL('INSERT INTO {} (source_schema,document_count) VALUES (%s,%s)').format(
            table('policy_release_audit')
        ),
        (corpus, count),
    )
    log('legacy_prepared', corpus=corpus, documents=count)
    if corpus == 'unsc':
        enrich_unsc_relations(conn)


def enrich_unsc_relations(conn) -> None:
    """A meeting/draft can belong to several resolutions; retain every edge."""
    conn.execute(
        sql.SQL("""
        WITH associations AS (
            SELECT canonical_key,jsonb_agg(DISTINCT symbol) AS resolutions
            FROM (
                SELECT symbol AS canonical_key,symbol
                FROM unsc.ts_unsc_documents WHERE ready
                UNION ALL
                SELECT NULLIF(meeting_record,''),symbol
                FROM unsc.ts_unsc_documents WHERE ready
                UNION ALL
                SELECT NULLIF(draft,''),symbol
                FROM unsc.ts_unsc_documents WHERE ready
            ) edges WHERE canonical_key IS NOT NULL GROUP BY canonical_key
        )
        UPDATE {docs} d SET extras=jsonb_set(d.extras,'{{legacy}}',
            COALESCE(d.extras->'legacy','{{}}') ||
            jsonb_build_object('related_resolutions',a.resolutions))
        FROM associations a WHERE a.canonical_key=d.canonical_key
    """).format(docs=table('data_policy_unsc'))
    )
    log('unsc_relations_preserved')


def validate_corpus(conn, corpus: str) -> None:
    docs = table(f'data_policy_{corpus}')
    chunks = table(f'data_policy_{corpus}_chunks')
    conn.execute(
        sql.SQL("""
        CREATE TEMP TABLE chunk_integrity ON COMMIT DROP AS
            SELECT doc_id,count(*) AS count,
                   count(DISTINCT ordinal) AS distinct_ordinals,
                   min(ordinal) AS first_ordinal,max(ordinal) AS last_ordinal,
                   min(char_start) AS first_char,max(char_end) AS last_char,
                   sum(content_chars) AS total_chars,
                   sha256(convert_to(string_agg(content,'' ORDER BY ordinal),'UTF8')) AS digest,
                   sha256(convert_to(string_agg(ordinal::text||':'||char_start||':'||char_end,
                       ',' ORDER BY ordinal),'UTF8')) AS offset_digest,
                   bool_or(char_start<>COALESCE(previous_end,0)) AS has_gaps,
                   bool_or(length(btrim(content))=0 OR length(content)>1536
                       OR content_chars<>length(content)
                       OR char_start<0 OR char_end-char_start<>content_chars) AS bad
            FROM (SELECT *,lag(char_end) OVER (PARTITION BY doc_id ORDER BY ordinal)
                AS previous_end FROM {chunks}) ordered GROUP BY doc_id
    """).format(chunks=chunks)
    )
    checks = conn.execute(
        sql.SQL("""
        SELECT
            (SELECT count(*) FROM {docs}) AS documents,
            (SELECT count(*) FROM {chunks}) AS chunks,
            (SELECT count(*) FROM {docs} WHERE
                CASE WHEN octet_length(text_content)<4096 THEN
                    length(btrim(text_content))=0
                    OR lower(btrim(text_content)) IN ('nan','none','null','n/a','undefined')
                ELSE false END
                OR text_sha256 <> sha256(convert_to(text_content,'UTF8'))) AS bad_text,
            (SELECT count(*) FROM (SELECT id FROM {docs} GROUP BY id HAVING count(*)>1) x) AS duplicate_ids,
            (SELECT count(*) FROM (SELECT jurisdiction_id,canonical_key FROM {docs}
                GROUP BY 1,2 HAVING count(*)>1) x) AS duplicate_keys,
            (SELECT count(*) FROM {docs} d LEFT JOIN {jurisdictions} j ON j.id=d.jurisdiction_id
                WHERE j.id IS NULL) AS missing_jurisdictions,
            (SELECT count(*) FROM {docs} d LEFT JOIN {sources} s ON s.id=d.origin_source_id
                WHERE d.origin_source_id IS NOT NULL AND s.id IS NULL) AS missing_sources,
            (SELECT count(*) FROM {docs} d LEFT JOIN {bodies} b ON b.id=d.issuing_body_id
                WHERE d.issuing_body_id IS NOT NULL AND b.id IS NULL) AS missing_issuing_bodies,
            (SELECT count(*) FROM {docs} d LEFT JOIN chunk_integrity c ON c.doc_id=d.id
                WHERE c.doc_id IS NULL) AS unchunked,
            (SELECT count(*) FROM chunk_integrity c LEFT JOIN {docs} d ON d.id=c.doc_id
                WHERE d.id IS NULL OR c.bad OR c.has_gaps OR c.first_char<>0
                   OR c.digest<>d.text_sha256 OR c.last_char<>length(d.text_content)
                   OR c.total_chars<>length(d.text_content)
            ) AS bad_chunks,
            (SELECT count(*) FROM chunk_integrity
                WHERE count<>distinct_ordinals OR first_ordinal<>0
                   OR last_ordinal<>count-1) AS duplicate_ordinals
    """).format(
            docs=docs,
            chunks=chunks,
            jurisdictions=table('data_policy_jurisdiction'),
            sources=table('data_policy_source'),
            bodies=table('data_policy_issuing_body'),
        )
    ).fetchone()
    # Original full text is preserved byte-for-byte. Extremely long blank runs
    # need not become useless all-whitespace chunks; verify every affected
    # document by replaying the splitter and comparing content AND offsets.
    verified_gaps = 0
    if checks['bad_chunks']:
        with conn.cursor(name='release_gap_validation') as cursor:
            cursor.itersize = 1
            cursor.execute(
                sql.SQL("""
                SELECT c.*,d.text_content FROM chunk_integrity c
                JOIN {docs} d ON d.id=c.doc_id
                WHERE NOT c.bad AND (c.has_gaps OR c.first_char<>0
                    OR c.digest<>d.text_sha256 OR c.last_char<>length(d.text_content)
                    OR c.total_chars<>length(d.text_content))
            """).format(docs=docs)
            )
            for row in cursor:
                digest = hashlib.sha256()
                offsets = hashlib.sha256()
                count = 0
                for ordinal, (start, end, content) in enumerate(
                    split_text(row['text_content'])
                ):
                    digest.update(content.encode())
                    if ordinal:
                        offsets.update(b',')
                    offsets.update(f'{ordinal}:{start}:{end}'.encode())
                    count += 1
                if (
                    digest.digest() == bytes(row['digest'])
                    and offsets.digest() == bytes(row['offset_digest'])
                    and count == row['count']
                ):
                    verified_gaps += 1
        checks['bad_chunks'] -= verified_gaps
    if verified_gaps:
        log('verified_whitespace_gaps', corpus=corpus, documents=verified_gaps)
    log('validation', corpus=corpus, **checks)
    if not checks['documents'] or any(
        value for key, value in checks.items() if key not in ('documents', 'chunks')
    ):
        raise ValueError(f'Corpus validation failed: {corpus}')
    conn.execute(
        sql.SQL(
            'INSERT INTO {} (source_schema,document_count,notes) '
            'VALUES (%s,%s,%s) ON CONFLICT(source_schema) '
            'DO UPDATE SET imported_at=clock_timestamp(),notes=excluded.notes'
        ).format(table('policy_release_audit')),
        (f'validated:{corpus}', checks['documents'], Jsonb(checks)),
    )


def repair_integrity(conn, corpus: str) -> None:
    """Repair stale stored digests, quarantine whitespace-only source records.

    This changes only release candidates. The original serving/source tables
    and every replaced digest remain available for audit.
    """
    docs = table(f'data_policy_{corpus}')
    chunks = table(f'data_policy_{corpus}_chunks')
    rejected = table(f'policy_empty_shells_{corpus}')
    whitespace = ' \t\n\r\v\f\x1c\x1d\x1e\x1f\x85\xa0\u1680'
    whitespace += ''.join(chr(code) for code in range(0x2000, 0x200B))
    whitespace += '\u2028\u2029\u202f\u205f\u3000'
    conn.execute(
        sql.SQL('CREATE TABLE IF NOT EXISTS {} (LIKE {})').format(rejected, docs)
    )
    conn.execute(
        sql.SQL("""
        INSERT INTO {rejected} SELECT d.* FROM {docs} d
        WHERE CASE WHEN octet_length(text_content)<4096
            THEN btrim(text_content,%s)='' ELSE false END
          AND NOT EXISTS(SELECT 1 FROM {rejected} r WHERE r.id=d.id)
    """).format(rejected=rejected, docs=docs),
        (whitespace,),
    )
    conn.execute(
        sql.SQL('DELETE FROM {} c USING {} r WHERE c.doc_id=r.id').format(
            chunks, rejected
        )
    )
    removed = conn.execute(
        sql.SQL('DELETE FROM {} d USING {} r WHERE d.id=r.id').format(docs, rejected)
    ).rowcount
    fixed = conn.execute(
        sql.SQL("""
        UPDATE {docs} SET extras=extras || jsonb_build_object(
            'release_digest_repair',jsonb_build_object('previous_sha256',encode(text_sha256,'hex'),
                'reason','stored digest did not match preserved full text')),
            text_sha256=sha256(convert_to(text_content,'UTF8'))
        WHERE text_sha256<>sha256(convert_to(text_content,'UTF8'))
    """).format(docs=docs)
    ).rowcount
    log('integrity_repaired', corpus=corpus, quarantined=removed, digests=fixed)


def deduplicate_corpus(conn, corpus: str) -> None:
    """Merge exact same-title/text duplicates only in unpublished new corpora.

    Existing CA/WA IDs are not collapsed. Different citations or legal regimes
    stay distinct even if their bodies happen to match.
    """
    if corpus in ('ca', 'wa', 'tx'):
        raise ValueError('Do not collapse already published identifiers')
    docs = table(f'data_policy_{corpus}')
    chunks = table(f'data_policy_{corpus}_chunks')
    conn.execute(
        sql.SQL("""
        CREATE TEMP TABLE release_duplicates ON COMMIT DROP AS
        SELECT id,keep_id FROM (
            SELECT id,first_value(id) OVER (
                PARTITION BY jurisdiction_id,text_sha256,title,canonical_citation,
                    instrument,binding,binding_scope,status,kind,authored_at,
                    effective_from,effective_to,as_of_date,publish_date
                ORDER BY publish_date DESC NULLS LAST,extracted_at DESC,id
            ) AS keep_id FROM {docs}
        ) ranked WHERE id<>keep_id
    """).format(docs=docs)
    )
    conn.execute(
        sql.SQL("""
        UPDATE {docs} kept SET extras=kept.extras || jsonb_build_object(
            'duplicate_sources',COALESCE(kept.extras->'duplicate_sources','[]')||merged.aliases)
        FROM (
            SELECT m.keep_id,jsonb_agg(to_jsonb(d)-'text_content') AS aliases
            FROM release_duplicates m JOIN {docs} d ON d.id=m.id
            GROUP BY m.keep_id
        ) merged WHERE kept.id=merged.keep_id
    """).format(docs=docs)
    )
    removed_chunks = conn.execute(
        sql.SQL(
            'DELETE FROM {} c USING release_duplicates m WHERE c.doc_id=m.id'
        ).format(chunks)
    ).rowcount
    removed_docs = conn.execute(
        sql.SQL('DELETE FROM {} d USING release_duplicates m WHERE d.id=m.id').format(
            docs
        )
    ).rowcount
    log(
        'exact_duplicates_merged',
        corpus=corpus,
        documents=removed_docs,
        chunks=removed_chunks,
    )


def exclude_title_shells(conn, corpus: str) -> None:
    """Archive title-only records, not genuine short notices/register entries."""
    if corpus in ('ca', 'wa', 'tx'):
        raise ValueError('Review published identifiers before excluding records')
    docs = table(f'data_policy_{corpus}')
    chunks = table(f'data_policy_{corpus}_chunks')
    rejected = table(f'policy_title_shells_{corpus}')
    conn.execute(
        sql.SQL(
            'CREATE TABLE {} AS SELECT * FROM {} '
            'WHERE octet_length(text_content)<10000 '
            'AND btrim(left(text_content,10000))=btrim(title)'
        ).format(rejected, docs)
    )
    conn.execute(
        sql.SQL('DELETE FROM {} c USING {} r WHERE c.doc_id=r.id').format(
            chunks, rejected
        )
    )
    count = conn.execute(
        sql.SQL('DELETE FROM {} d USING {} r WHERE d.id=r.id').format(docs, rejected)
    ).rowcount
    conn.execute(
        sql.SQL('DELETE FROM {} WHERE source_schema=%s').format(
            table('policy_release_audit')
        ),
        (f'validated:{corpus}',),
    )
    log('title_shells_quarantined', corpus=corpus, documents=count)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dbname', default='ii_dev')
    parser.add_argument('--release', default=RELEASE)
    parser.add_argument('--source', choices=SOURCES)
    parser.add_argument('--chunk-candidate')
    parser.add_argument('--finalize', choices=tuple(CORPUS_SOURCES))
    parser.add_argument('--legacy', choices=('eu', 'unsc'))
    parser.add_argument('--enrich-unsc', action='store_true')
    parser.add_argument(
        '--repair-integrity', choices=tuple(CORPUS_SOURCES) + ('eu', 'unsc')
    )
    parser.add_argument(
        '--exclude-title-shells', choices=tuple(CORPUS_SOURCES) + ('eu', 'unsc')
    )
    parser.add_argument('--validate', choices=tuple(CORPUS_SOURCES) + ('eu', 'unsc'))
    parser.add_argument('--deduplicate', choices=tuple(CORPUS_SOURCES) + ('eu', 'unsc'))
    parser.add_argument('--limit', type=int)
    args = parser.parse_args()
    if (
        sum(
            bool(x)
            for x in (
                args.source,
                args.chunk_candidate,
                args.finalize,
                args.legacy,
                args.enrich_unsc,
                args.repair_integrity,
                args.exclude_title_shells,
                args.validate,
                args.deduplicate,
            )
        )
        != 1
    ):
        parser.error('Specify one preparation action')
    if args.chunk_candidate and not re.fullmatch(
        r'(policy_candidate|data_policy)_[a-z_]+', args.chunk_candidate
    ):
        parser.error('Invalid candidate name')
    if not re.fullmatch(r'r[0-9]{6}(?:_pilot)?', args.release):
        parser.error('Release must be rYYMMDD or rYYMMDD_pilot')
    if args.limit is not None and (
        args.limit < 1 or not args.release.endswith('_pilot')
    ):
        parser.error('Positive --limit requires a separate _pilot release')
    globals()['RELEASE'] = args.release
    with psycopg.connect(dbname=args.dbname, row_factory=dict_row) as conn:
        conn.execute("SET application_name='commons_policy_release'")
        conn.execute("SET lock_timeout='3s'")
        conn.execute("SET statement_timeout='2h'")
        if args.source:
            initialize(conn)
            import_sage(conn, args.source, args.limit)
        elif args.chunk_candidate:
            chunk_candidate(conn, args.chunk_candidate)
        elif args.finalize:
            finalize_corpus(conn, args.finalize)
        elif args.legacy:
            initialize(conn)
            import_legacy(conn, args.legacy)
        elif args.validate:
            validate_corpus(conn, args.validate)
        elif args.enrich_unsc:
            enrich_unsc_relations(conn)
        elif args.repair_integrity:
            repair_integrity(conn, args.repair_integrity)
        elif args.exclude_title_shells:
            exclude_title_shells(conn, args.exclude_title_shells)
        else:
            deduplicate_corpus(conn, args.deduplicate)


if __name__ == '__main__':
    main()
