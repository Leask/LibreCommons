import math
from archived.coordination import heartbeat
from archived.dataset import init
from lib.db import batch_insert
from lib.jats import convert_jats_document
from archived.gpt import generate_by_ollama
from lib.s3 import delete, download_file, get_url_by_key_hj_t01, put, upload_file, put_via_http, upload_file_via_http, delete_via_http
from lib.utilitas import download_sync as download_http
from pathlib import Path
from psycopg.types.json import Jsonb
from tqdm import tqdm
import sys
import tarfile
import tempfile
import time
import os
import unicodedata

BUCKET = 'medpub'
BUCKET_PARSED = 'medpub-processed'
BATCH_SIZE = 1000
ARXIV_DIMENSION = 256
buffer = []
dataset_name = None
ds = None
debug = False
via_http = False
JOB_NAME = 'tidyup'
LIVE_TIME = 60 * 60 * 24  # 24 hours
LIVE_TIME_UNPACKED = 60 * 10  # 10 minutes


unprocessed_article_ids_condition = f"""
    WHERE (jsonb_array_length(article_ids) > 0
    OR jsonb_array_length(mesh_headings) > 0)
    AND article_ids_flat IS NULL
"""

def unaccent(text: str) -> str:
    # NFD = Canonical Decomposition (把重音符拆出來)
    nfkd_form = unicodedata.normalize("NFD", text)
    # 過濾掉類別是「Mn」(Mark, Nonspacing) 的字元 = 各種重音符號
    return "".join(c for c in nfkd_form if unicodedata.category(c) != "Mn")

def generate_summary(title, abstract, introduction):
    return generate_by_ollama(f"""
    You are a helpful assistant that generates a summary of a research paper.
    Try your best to keep all the important information, concepts, professional vocabulary, findings and conclusions in the summary.
    Focus on conveying the most critical information within the limited word count, avoiding unnecessary verbosity.
    Include all essential details as comprehensively as possible within the word limit.
    YOU HAVE TO FOLLOW THE INSTRUCTIONS STRICTLY.
    Be sure to RETURN THE SUMMARY ONLY in ABOUT 500 CHARACTERS, no question, no explanation, no other text.
    Be sure to RETURN IN PURE TEXT, ONE SINGLE PARAGRAPH, NO TITLES, NO OTHER TEXT, NO MARKDOWN, NO MATH FORMULAS, NO CODE BLOCK, NO JSON, NO FORMATTING, NO EMOJIS.
    Here comes the title, abstract and introduction that you need to summarize:

    Title:
    {title.strip()}

    Abstract:
    {abstract.strip()}

    Introduction:
    {introduction.strip()}
    """.strip())

def count_unprocessed_summary(ds):
    return ds.query(
        f"""SELECT COUNT(*) FROM {ds.get_table_name()}
        WHERE summary IS NULL """
    )[0]['count']

def arxiv_get_unprocessed_summary(ds):
    worker_count, worker_order, _ = heartbeat(
        f'{JOB_NAME}-{ds.get_table_name()}', live_time=LIVE_TIME_UNPACKED)
    # worker_count, worker_order = 1, 0
    begin_time = time.time()
    result = ds.query(
        f"""SELECT {ds.get_table_name()}.id, {ds.get_table_name()}.title,
        {ds.get_table_name()}.abstract,
        ts_arxiv_sections.introduction_text as introduction
        FROM {ds.get_table_name()}, ts_arxiv_sections
        WHERE ts_arxiv_sections.id = {ds.get_table_name()}.id
        AND {ds.get_table_name()}.summary IS NULL
        AND {ds.get_table_name()}.id %% %s = %s
        ORDER BY {ds.get_table_name()}.id ASC LIMIT %s""",
        (worker_count, worker_order, BATCH_SIZE)
    )
    end_time = time.time()
    if debug:
        print(
            f'🔍 Time taken to get unprocessed summary: {end_time - begin_time} seconds')
    return result

def count_unprocessed_article_ids(ds):
    return ds.query(
        f"""SELECT COUNT(*) FROM {ds.get_table_name()}
        {unprocessed_article_ids_condition}"""
    )[0]['count']


def count_unprocessed_pub_date_year(ds):
    return ds.query(
        f"""SELECT COUNT(*) FROM {ds.get_table_name()}
        WHERE pub_date ~ '\\d{{4}}'
        AND pub_date_year IS NULL"""
    )[0]['count']


def arxiv_count_unprocessed_publish_date(ds):
    return ds.query(
        f"""SELECT COUNT(*) FROM {ds.get_table_name()}
        WHERE pub_date_year_month IS NULL"""
    )[0]['count']


def count_unprocessed_org(ds):
    return ds.query(
        f"""SELECT COUNT(*) FROM {ds.get_table_name()}
        WHERE organizations IS NULL
        AND (jsonb_array_length(orgs_ror) > 0
        OR jsonb_array_length(orgs_nk) > 0)"""
    )[0]['count']


# update view:
# CREATE OR REPLACE VIEW ts_medpub_ready AS
# SELECT
#     id,
#     article_ids_flat as article_ids,
#     title,
#     abstract,
#     journal,
#     authors,
#     isbn,
#     Languages,
#     country,
#     pub_date_year as pub_year,
#     publication_types,
#     mesh_headings,
#     chemicals,
#     tags,
#     origin_storage_id_pdf,
#     origin_storage_id_tar,
#     COALESCE(parsed_storage_id_txt, origin_storage_id_txt) AS parsed_storage_id_txt,
#     created_at,
#     updated_at
# FROM
#     ts_medpub
# WHERE
#     journal in ('Nature', 'The New England journal of medicine', 'The Journal of biological chemistry', 'Science (New York, N.Y.)', 'Lancet (London, England)')
#     AND (origin_storage_id_txt != '' OR (parsed_storage_id_txt is NOT NULL and parsed_storage_id_txt != ''))

def count_unprocessed_jats(ds):
    return ds.query(
        f"""SELECT COUNT(*) FROM {ds.get_table_name()}
        WHERE origin_storage_id_tar != ''
        AND origin_storage_id_tar_deleted = FALSE
        AND (parsed_storage_id_txt IS NULL OR parsed_storage_id_jats IS NULL)
        """
        # AND journal in ('Nature', 'The New England journal of medicine', 'The Journal of biological chemistry', 'Science (New York, N.Y.)', 'Lancet (London, England)')
    )[0]['count']


def count_unprocessed_vector_abstract(ds, ds_target):
    return ds.query(
        f"""SELECT COUNT(*) FROM {ds.get_table_name()} t1
        LEFT JOIN {ds_target.get_table_name()} t2 ON t1.id = t2.id
        WHERE t2.id IS NULL
        """
    )[0]['count']


def count_unprocessed_vector_sections(ds, ds_target):
    return ds.query(
        f"""SELECT COUNT(*) FROM {ds.get_table_name()} t1
        LEFT JOIN {ds_target.get_table_name()} t2 ON t1.id = t2.id
        WHERE t2.id IS NULL
        """
    )[0]['count']


def get_unprocessed_org(ds):
    # worker_count, worker_order, _ = heartbeat(
    #     f'{JOB_NAME}-{ds.get_table_name()}', live_time=LIVE_TIME)
    worker_count, worker_order = 1, 0
    begin_time = time.time()
    result = ds.query(
        f"""SELECT id, orgs_ror, orgs_nk FROM {ds.get_table_name()}
        WHERE organizations IS NULL
        AND (jsonb_array_length(orgs_ror) > 0
        OR jsonb_array_length(orgs_nk) > 0)
        AND id %% %s = %s ORDER BY id ASC LIMIT %s""",
        (worker_count, worker_order, BATCH_SIZE)
    )
    end_time = time.time()
    if debug:
        print(
            f'🔍 Time taken to get unprocessed org: {end_time - begin_time} seconds')
    return result


def get_unprocessed_article_ids(ds):
    worker_count, worker_order, _ = heartbeat(
        f'{JOB_NAME}-{ds.get_table_name()}', live_time=LIVE_TIME)
    begin_time = time.time()
    result = ds.query(
        f"""SELECT id, article_ids, mesh_headings FROM {ds.get_table_name()}
        {unprocessed_article_ids_condition} AND id %% %s = %s ORDER BY id ASC LIMIT %s""",
        (worker_count, worker_order, BATCH_SIZE)
    )
    end_time = time.time()
    if debug:
        print(
            f'🔍 Time taken to get unprocessed article ids: {end_time - begin_time} seconds')
    return result


def get_unprocessed_pub_date_year(ds):
    begin_time = time.time()
    result = ds.query(
        f"""SELECT id FROM {ds.get_table_name()}
        WHERE pub_date ~ '\\d{{4}}' AND pub_date_year IS NULL LIMIT %s""",
        (BATCH_SIZE,)
    )
    end_time = time.time()
    if debug:
        print(
            f'🔍 Time taken to get unprocessed pub date year: {end_time - begin_time} seconds')
    return [str(x['id']) for x in result]


def arxiv_get_unprocessed_publish_date(ds):
    begin_time = time.time()
    result = ds.query(
        f"""SELECT id, paper_id FROM {ds.get_table_name()}
        WHERE pub_date_year_month IS NULL LIMIT %s""",
        (BATCH_SIZE,)
    )
    end_time = time.time()
    if debug:
        print(
            f'🔍 Time taken to get unprocessed publish date: {end_time - begin_time} seconds'
        )
    return result


def arxiv_get_unprocessed_vector_abstract(ds, ds_target):
    begin_time = time.time()
    result = ds.query(
        f"""SELECT t1.id as id, t1.vector as vector
        FROM {ds.get_table_name()} t1
        WHERE NOT EXISTS (
            SELECT 1 FROM {ds_target.get_table_name()} t2
            WHERE t2.id = t1.id
        )
        LIMIT %s""",
        (BATCH_SIZE,)
    )
    end_time = time.time()
    if debug:
        print(
            f'🔍 Time taken to get unprocessed vector abstract: {end_time - begin_time} seconds'
        )
    return result


def arxiv_get_unprocessed_vector_sections(ds, ds_target):
    begin_time = time.time()
    result = ds.query(
        f"""SELECT t1.id as id, t1.introduction_vector as introduction_vector
        FROM {ds.get_table_name()} t1
        WHERE NOT EXISTS (
            SELECT 1 FROM {ds_target.get_table_name()} t2
            WHERE t2.id = t1.id
        )
        LIMIT %s""",
        (BATCH_SIZE,)
    )
    end_time = time.time()
    if debug:
        print(
            f'🔍 Time taken to get unprocessed vector sections: {end_time - begin_time} seconds'
        )
    return result

def get_unprocessed_jats(ds):
    worker_count, worker_order, _ = heartbeat(
        f'{JOB_NAME}-{ds.get_table_name()}', live_time=LIVE_TIME_UNPACKED)
    # worker_count, worker_order = 1, 0
    begin_time = time.time()
    result = ds.query(
        f"""SELECT id, origin_storage_id_tar FROM {ds.get_table_name()}
        WHERE origin_storage_id_tar != ''
        AND origin_storage_id_tar_deleted = FALSE
        AND (parsed_storage_id_txt IS NULL OR parsed_storage_id_jats IS NULL)
        AND id %% %s = %s
        ORDER BY id ASC LIMIT %s""",
        # AND journal in ('Nature', 'The New England journal of medicine', 'The Journal of biological chemistry', 'Science (New York, N.Y.)', 'Lancet (London, England)')
        (worker_count, worker_order, BATCH_SIZE)
    )
    end_time = time.time()
    if debug:
        print(
            f'🔍 Time taken to get unprocessed jats: {end_time - begin_time} seconds')
    return result


def parse_MajorTopicYN(majorTopicYN):
    if majorTopicYN is None:
        return None
    return True if majorTopicYN == 'Y' else False


def arxiv_parse_summary(ds, limit):
    print('⚙️  Parsing summary...')
    total_unprocessed_article = count_unprocessed_summary(ds)
    print(f"🔍 Total unprocessed article: {total_unprocessed_article}")
    jobs = arxiv_get_unprocessed_summary(ds)
    pbar = tqdm(total=total_unprocessed_article,
                desc='Processing', mininterval=0.1)
    while len(jobs) > 0:
        for job in jobs:
            job['summary'] = generate_summary(
                job['title'], job['abstract'], job['introduction']
            )
            print(f"ID: {job['id']} => Summary: {job['summary']}")
            ds.update_by_id(job['id'], {'summary': job['summary']})
        pbar.update(len(jobs))
        jobs = arxiv_get_unprocessed_summary(ds)
    print('🎉 All Done!')


def update_article_ids_flat(ds, meta_items):
    if len(meta_items) == 0:
        return
    begin_time = time.time()
    sql = f'UPDATE {ds.get_table_name()} SET article_ids_flat = %s WHERE id = %s'
    result = batch_insert(sql, meta_items)
    end_time = time.time()
    if debug:
        print(
            f'🔍 Time taken to update article ids flat: {end_time - begin_time} seconds')
    return result


def update_mesh_headings(ds, meta_items):
    if len(meta_items) == 0:
        return
    begin_time = time.time()
    sql = f"""INSERT INTO {ds.get_table_name()} (
        article_id, DescriptorName, DescriptorUI, DescriptorMajor,
        QualifierName, QualifierUI, QualifierMajor
    ) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"""
    meta_items = [[
        x['article_id'], x['DescriptorName'], x['DescriptorUI'],
        x['DescriptorMajor'], x['QualifierName'], x['QualifierUI'],
        x['QualifierMajor']
    ] for x in meta_items]
    result = batch_insert(sql, meta_items)
    end_time = time.time()
    if debug:
        print(
            f'🔍 Time taken to update mesh headings: {end_time - begin_time} seconds')
    return result


def remap_article_ids_and_mesh_headings(ds, ds_mesh_headings, limit):
    print('⚙️ Remapping article ids and mesh headings...')
    total_unprocessed_article = count_unprocessed_article_ids(ds)
    print(f"🔍 Total unprocessed article: {total_unprocessed_article}")
    meta_items = get_unprocessed_article_ids(ds)
    i = 0
    pbar = tqdm(total=total_unprocessed_article,
                desc='Processing', mininterval=0.1)
    while len(meta_items) > 0:
        to_update, to_insert = [], []
        for meta in meta_items:
            i += 1
            # print(f"Processing row {i} => {meta['id']} / {total_unprocessed_article}")
            article_ids_flat = {}
            for obj_id in meta['article_ids']:
                article_ids_flat[obj_id['IdType']] = obj_id['Value']
            to_update.append([Jsonb(article_ids_flat), meta['id']])
            for desc in meta['mesh_headings']:
                for qual in desc['Qualifiers'] if len(desc['Qualifiers']) > 0 else [{
                    'QualifierName': None,
                    'QualifierUI': None,
                    'MajorTopicYN': None,
                }]:
                    to_insert.append({
                        'article_id': meta['id'],
                        'DescriptorName': desc['DescriptorName'],
                        'DescriptorUI': desc['DescriptorUI'],
                        'DescriptorMajor': parse_MajorTopicYN(desc['MajorTopicYN']),
                        'QualifierName': qual['QualifierName'],
                        'QualifierUI': qual['QualifierUI'],
                        'QualifierMajor': parse_MajorTopicYN(qual['MajorTopicYN']),
                    })
            pbar.update()
        update_mesh_headings(ds_mesh_headings, to_insert)
        update_article_ids_flat(ds, to_update)
        if i >= limit > 0:
            break
        meta_items = get_unprocessed_article_ids(ds)
    print('🎉 All Done!')


def parse_pub_date_year(ds, limit):
    print('⚙️ Parsing pub date year...')
    total_unprocessed_article = count_unprocessed_pub_date_year(ds)
    print(f"🔍 Total unprocessed article: {total_unprocessed_article}")
    ids = get_unprocessed_pub_date_year(ds)
    pbar = tqdm(total=total_unprocessed_article,
                desc='Processing', mininterval=0.1)
    while len(ids) > 0:
        sql = f"""UPDATE {ds.get_table_name()}
        SET pub_date_year = substring(pub_date from '\\d{{4}}')::smallint
        WHERE id IN ({','.join(ids)})"""
        ds.query(sql)
        pbar.update(len(ids))
        ids = get_unprocessed_pub_date_year(ds)
    print('🎉 All Done!')


def arxiv_parse_publish_date(ds, limit):
    print('⚙️ Parsing publish date...')
    total_unprocessed_article = arxiv_count_unprocessed_publish_date(ds)
    print(f"🔍 Total unprocessed article: {total_unprocessed_article}")
    jobs = arxiv_get_unprocessed_publish_date(ds)
    pbar = tqdm(total=total_unprocessed_article,
                desc='Processing', mininterval=0.1)
    while len(jobs) > 0:
        for job in jobs:
            pid_parts = job['paper_id'].split('/')
            match len(pid_parts):
                # Identifier scheme since 1 April 2007 (0704-): YYMM.number => 0706.0001
                case 1:
                    yy = int(pid_parts[0][:2])
                    mm = int(pid_parts[0][2:4])
                    yy += 2000 if yy >= 7 else 2100
                # Identifiers up to March 2007 (9107-0703): arch-ive/YYMMNNNN => math.GT/0309136
                case 2:
                    yy = int(pid_parts[1][:2])
                    mm = int(pid_parts[1][2:4])
                    yy += 2000 if yy <= 7 else 1900
                case _:
                    raise ValueError(f"Invalid paper id: {job['paper_id']}")
            assert yy >= 1900 and yy <= 2100, f"Invalid year: {job['paper_id']} => {yy}"
            assert mm >= 1 and mm <= 12, f"Invalid month: {job['paper_id']} => {mm}"
            sql = f"""UPDATE {ds.get_table_name()}
            SET pub_date_year_month = {yy * 100 + mm}
            WHERE id = {job['id']}"""
            ds.query(sql)
        pbar.update(len(jobs))
        jobs = arxiv_get_unprocessed_publish_date(ds)
    print('🎉 All Done!')


def arxiv_parse_vector_abstract(ds, ds_target, limit):
    print('⚙️  Reducing vector dimensional for abstract...')
    total_unprocessed_article = count_unprocessed_vector_abstract(ds, ds_target)
    print(f"🔍 Total unprocessed article: {total_unprocessed_article}")
    jobs = arxiv_get_unprocessed_vector_abstract(ds, ds_target)
    pbar = tqdm(total=total_unprocessed_article,
                desc='Processing', mininterval=0.1)
    sql = f'INSERT INTO {ds_target.get_table_name()} (id, vector) VALUES (%s, %s)'
    while len(jobs) > 0:
        for job in jobs:
            job['vector'] = job['vector'].to_numpy()[:ARXIV_DIMENSION]
            norm = math.sqrt(sum(x * x for x in job['vector']))
            # L2 normalize
            if norm > 0:
                job['vector'] = [x / norm for x in job['vector']]
        result = batch_insert(sql, [(x['id'], x['vector']) for x in jobs])
        pbar.update(len(jobs))
        jobs = arxiv_get_unprocessed_vector_abstract(ds, ds_target)
    print('🎉 All Done!')


def arxiv_parse_vector_sections(ds, ds_target, limit):
    print('⚙️  Reducing vector dimensional for sections...')
    total_unprocessed_article = count_unprocessed_vector_sections(ds, ds_target)
    print(f"🔍 Total unprocessed article: {total_unprocessed_article}")
    jobs = arxiv_get_unprocessed_vector_sections(ds, ds_target)
    pbar = tqdm(total=total_unprocessed_article,
                desc='Processing', mininterval=0.1)
    sql = f'INSERT INTO {ds_target.get_table_name()} (id, introduction_vector) VALUES (%s, %s)'
    while len(jobs) > 0:
        for job in jobs:
            job['introduction_vector'] = job['introduction_vector'].to_numpy()[:ARXIV_DIMENSION]
            norm = math.sqrt(sum(x * x for x in job['introduction_vector']))
            # L2 normalize
            if norm > 0:
                job['introduction_vector'] = [x / norm for x in job['introduction_vector']]
        result = batch_insert(sql, [
            (x['id'], x['introduction_vector']) for x in jobs
        ])
        pbar.update(len(jobs))
        jobs = arxiv_get_unprocessed_vector_sections(ds, ds_target)
    print('🎉 All Done!')


def process_jats(ds, job):
    str_id = str(job['id'])
    prefix = f"{str_id[:2]}/{str_id[2:4]}" if len(str_id) >= 4 else '00'
    uploaded_txt = ''
    uploaded_jats = ''
    uploaded_pdf = ''
    introduction = ''
    conclusion = ''
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            tar_path = temp_path / 'jats.tar'
            if via_http:
                http_url = get_url_by_key_hj_t01(job['origin_storage_id_tar'])
                download_http(http_url, tar_path)
            else:
                download_file(job['origin_storage_id_tar'],
                              tar_path, bucket=BUCKET)
            print(
                f"📦 Extracting {http_url if via_http else job['origin_storage_id_tar']} => {tar_path}")
            with tarfile.open(tar_path, 'r:*') as tar:
                tar.extractall(temp_path)
            files = list(temp_path.rglob('*'))
            for file in files:
                if file.is_file() and file.suffix == '.nxml':
                    print(f'✅ JATS/NXML found: {file}, uploading...')
                    if via_http:
                        uploaded_jats = upload_file_via_http(
                            file, f"parsed/{prefix}/{job['id']}.nxml", bucket=BUCKET_PARSED)
                    else:
                        uploaded_jats = upload_file(
                            file, f"parsed/{prefix}/{job['id']}.nxml", bucket=BUCKET_PARSED)
                    converter = convert_jats_document(file)
                    introduction = converter.get_introduction()
                    conclusion = converter.get_conclusion()
                    md_content = converter.get_markdown()
                    if via_http:
                        uploaded_txt = put_via_http(
                            md_content, f"parsed/{prefix}/{job['id']}.md", bucket=BUCKET_PARSED)
                    else:
                        uploaded_txt = put(
                            md_content, f"parsed/{prefix}/{job['id']}.md", bucket=BUCKET_PARSED)
            # for file in files, disabled: not necessary:
            #     if file.is_file() and file.suffix == '.txt' and uploaded_txt == '':
            #         print(f'✅ TXT File found: {str(file)}, uploading...')
            #         uploaded_txt = upload_file(file, f"unpacked/{prefix}/{job['id']}.txt", bucket=BUCKET_PARSED)
            #     if file.is_file() and file.suffix == '.pdf':
            #         print(f'✅ PDF File found: {str(file)}, uploading...')
            #         uploaded_pdf = upload_file(file, f"unpacked/{prefix}/{job['id']}.pdf", bucket=BUCKET_PARSED)
            if uploaded_txt == '' or uploaded_jats == '':
                print(f"❌ No valid file can be processed: {job['id']}")
    except Exception as e:
        print(f"❌ Error processing JATS for job ID {job['id']}: {e}")
    to_update = {
        'parsed_storage_id_txt': uploaded_txt,
        'parsed_storage_id_jats': uploaded_jats,
        'parsed_storage_id_pdf': uploaded_pdf,
        'introduction': introduction,
        'conclusion': conclusion,
    }
    if uploaded_txt != '' and uploaded_jats != '':
        print(
            f"✅ Successfully processed JATS: {job['id']} => {uploaded_txt} {uploaded_jats}")
        if via_http:
            delete_via_http(job['origin_storage_id_tar'], bucket=BUCKET)
        else:
            delete(job['origin_storage_id_tar'], bucket=BUCKET)
        to_update['origin_storage_id_tar_deleted'] = True
        print(
            f"♻️  Successfully deleted tar package: {job['origin_storage_id_tar']}")
    ds.update_by_id(job['id'], to_update)


def parse_jats(ds, limit):
    global via_http
    print('⚙️  Parsing JATS...')
    via_http = os.getenv('VIA_HTTP', 'false').lower() == 'true'
    print(f"🌍 API: {'HTTP' if via_http else 'S3'}")
    # total_unprocessed_article = 100000
    total_unprocessed_article = count_unprocessed_jats(ds)
    print(f"🔍 Total unprocessed article: {total_unprocessed_article}")
    processed_count = 0
    pbar = tqdm(total=total_unprocessed_article,
                desc='Processing JATS', mininterval=0.1)
    jobs = get_unprocessed_jats(ds)
    while len(jobs) > 0:
        for job in jobs:
            try:
                process_jats(ds, job)
                processed_count += 1
            except Exception as e:
                print(f"❌ Failed to process job {job['id']}: {e}")
            pbar.update(1)
        if limit > 0 and processed_count >= limit:
            break
        jobs = get_unprocessed_jats(ds)
    pbar.close()
    print('🎉 JATS processing completed!')


def arxiv_parse_org(ds, limit):
    print('⚙️  Parsing org...')
    total_unprocessed_article = count_unprocessed_org(ds)
    print(f"🔍 Total unprocessed article: {total_unprocessed_article}")
    jobs = get_unprocessed_org(ds)
    pbar = tqdm(total=total_unprocessed_article,
                desc='Processing', mininterval=0.1)
    while len(jobs) > 0:
        for job in jobs:
            print(f"Processing job {job['id']}")
            conditions = []
            if len(job['orgs_ror']) > 0:
                conditions.append(f"""rorid IN ('{"','".join(job['orgs_ror'])}')""")
            if len(job['orgs_nk']) > 0:
                conditions.append(f"""nkid IN ('{"','".join(job['orgs_nk'])}')""")
            orgs = list(dict.fromkeys([unaccent(org['name']).lower() for org in ds.query(
                f"""SELECT name FROM ts_arxiv_orgs
                WHERE {' OR '.join(conditions)}"""
            )]))
            print('Organizations: ', orgs)
            ds.update_by_id(job['id'], {'organizations': ' '.join(orgs)})
        pbar.update(len(jobs))
        jobs = get_unprocessed_org(ds)
    print('🎉 All Done!')


def run(name, source=None, limit=0):
    global buffer, dataset_name, ds
    dataset_name = name
    try:
        ds = init(dataset_name)
    except Exception as e:
        print(f"❌ Unable to init src-dataset: {dataset_name}. Error: {e}")
        sys.exit(1)
    match name:
        case 'arxiv':
            match source:
                case 'publish_date':
                    return arxiv_parse_publish_date(ds, limit)
                case 'vector_abstract':
                    ds = init('arxiv_embed_abstract')
                    ds_target = init('arxiv_embed_abstract_srv')
                    return arxiv_parse_vector_abstract(ds, ds_target, limit)
                case 'vector_sections':
                    ds = init('arxiv_embed_section_text')
                    ds_target = init('arxiv_embed_section_text_srv')
                    return arxiv_parse_vector_sections(ds, ds_target, limit)
                case 'summary':
                    print('⚠️ Remember to pull the model `ollama pull gemma3:27b` on your own Ollama server.')
                    return arxiv_parse_summary(ds, limit)
                case 'org':
                    return arxiv_parse_org(ds, limit)
                case _:
                    raise ValueError(f'Unsupported source: {source}')
        case 'medpub':
            match source:
                case 'id_mesh':
                    ds_mesh_headings = init('medpub_mesh_headings')
                    return remap_article_ids_and_mesh_headings(ds, ds_mesh_headings, limit)
                case 'year':
                    return parse_pub_date_year(ds, limit)
                case 'jats':
                    return parse_jats(ds, limit)
                case _:
                    raise ValueError(f'Unsupported source: {source}')
        case _:
            raise ValueError(f'Unsupported dataset: {name}')


__all__ = [
    'run'
]
