from lib.dataset import init
from lib.embedding import normalize
from numpy.typing import NDArray
from pathlib import Path
from tqdm import tqdm
import duckdb
import numba
import numpy
import os
import shutil
import time

BATCH_SIZE = 1000
ENCODE = 'utf-8'
SCALAR_QUANTIZATION_LIMIT_8BIT = 0.3
last_item, limit, slice_size = 0, 0, 1000 * 1000 * 1000  # 1GB
buffer, file_index = '', 0


def get_unprocessed(ds, columns = None, query_patch=''):
    resp = ds.query(
        f'SELECT {", ".join(columns) if columns else "*"}'
        + f' FROM {ds.get_table_name()}'
        + f' WHERE id > %s {query_patch} ORDER BY id ASC LIMIT %s',
        (last_item, BATCH_SIZE)
    )
    for row in resp:
        row.pop('origin_storage_id', None)
        row.pop('processed_storage_id', None)
    return resp


def get_header(item):
    return ','.join(item.keys()) + '\n'


def write_file(ds, header, output_dir):
    global buffer, file_index
    if len(buffer) > 0:
        with open(
            Path(output_dir) / f'{ds.get_table_name()}_{file_index:07}.csv', \
                'w', encoding=ENCODE) as f:
            f.write(header + buffer)
        buffer = ''
        file_index += 1


def dump_data(ds_name, path, force=False):
    global buffer, last_item, limit
    last_item, limit = -1, 0
    ds = init(ds_name)
    assert path is not None, "Path is required."
    output_dir = Path(path) / ds_name
    if output_dir.exists() and force:
        shutil.rmtree(output_dir)
    os.makedirs(output_dir, exist_ok=False)
    total_lines = ds.query(f'SELECT COUNT(*) FROM {ds.get_table_name()}')[0]['count']
    data = get_unprocessed(ds)
    header = get_header(data[0]) if len(data) > 0 else ''
    i = 0
    with tqdm(total=total_lines, desc="Processing") as pbar:
        should_break = False
        while len(data) > 0:
            for item in data:
                i += 1
                pbar.update(1)
                last_item = item['id']
                buffer += f'{item}\n'
                if limit > 0 and i >= limit:
                    should_break = True
                    break
                if len((header + buffer).encode(ENCODE)) > slice_size:
                    write_file(ds, header, output_dir)
            if should_break:
                break
            data = get_unprocessed(ds)
    write_file(ds, header, output_dir)


@numba.njit(error_model="numpy", parallel=True)
def fast_8bit_uniform_scalar_quantize(
    emb_matrix: NDArray[numpy.float32],
    limit: float = SCALAR_QUANTIZATION_LIMIT_8BIT
) -> NDArray[numpy.uint8]:
    num_row, num_col = emb_matrix.shape
    assert limit > 0
    out = numpy.empty((num_row, num_col), dtype=numpy.uint8)
    bin_width = 2 * limit / 255
    for i in numba.prange(num_row):
        for j in range(num_col):
            out[i, j] = round(max(0, min(
                2 * limit, limit + emb_matrix[i, j]
            )) / bin_width)
    return out


@numba.njit(error_model="numpy", parallel=True)
def batch_reduce_vector_dimension(vectors: NDArray[numpy.float32], target_dim: int = 256) -> NDArray[numpy.float32]:
    """Reduce vector dimensions in batch using parallel processing."""
    num_vectors = vectors.shape[0]
    src_dim = vectors.shape[1]
    ratio = src_dim // target_dim
    result = numpy.zeros((num_vectors, target_dim), dtype=numpy.float32)

    for i in numba.prange(num_vectors):
        for j in range(target_dim):
            start_idx = j * ratio
            end_idx = start_idx + ratio
            result[i, j] = numpy.mean(vectors[i, start_idx:end_idx])
    return result


def migrate_data_to_duckdb(ds, duck, data_list):
    if not data_list:
        return
    columns = data_list[0].keys()
    columns_str = ', '.join(columns)
    values = []
    if 'vector' in columns:
        vectors = numpy.stack([data['vector'].to_numpy() for data in data_list])
        vectors = vectors.astype(numpy.float32)
        vector_array = batch_reduce_vector_dimension(vectors)
        vector_list = fast_8bit_uniform_scalar_quantize(vector_array)
        for i, _ in enumerate(data_list):
            data_list[i]['vector'] = vector_list[i]
    for data in data_list:
        data = data.copy()
        for field in ['submitter', 'authors', 'categories_flat', 'versions']:
            if field in data and isinstance(data[field], (list, dict)):
                if isinstance(data[field], dict):
                    data[field] = list(data[field].values())
                data[field] = [str(x) for x in data[field]]
        values.append(tuple(data[column] for column in columns))
    duck.executemany(f"""INSERT INTO {ds.get_table_name()} ({columns_str})
        VALUES ({','.join(['?'] * len(columns))})""", values)


def dump_data_arxiv_meta_duckdb(ds_name, path, force=False):
    global last_item, limit
    last_item, limit = -1, 0
    columns = [
        'id', 'paper_id', 'submitter', 'authors', 'title', 'comments',
        'journal_ref', 'doi', 'report_no', 'versions', 'hash', 'url',
        'created_at', 'updated_at', 'license', 'abstract', 'processing_status',
        'categories_flat', 'priority', 'validated',
    ]
    query_patch = "'cs.LG' = ANY (categories_flat)"
    ds = init(ds_name)
    assert path is not None, "Path is required."
    output_dir = Path(path) / ds_name
    output_file = output_dir / f'{ds_name}.db'
    if output_dir.exists() and force:
        shutil.rmtree(output_dir)
    os.makedirs(output_dir, exist_ok=False)
    total_lines = ds.query(
        f'SELECT COUNT(*) FROM {ds.get_table_name()} WHERE {query_patch}'
    )[0]['count']
    print(f'⏬ Starting to process {total_lines} records...')
    def _get_unprocessed():
        return get_unprocessed(ds, columns, f'AND {query_patch}')
    data = _get_unprocessed()
    i = 0
    with duckdb.connect(output_file) as duck:
        duck.sql(f"""CREATE TABLE {ds.get_table_name()} (
            id BIGINT NOT NULL,
            paper_id VARCHAR NOT NULL,
            submitter VARCHAR[] NOT NULL,
            authors VARCHAR[] NOT NULL,
            title VARCHAR NOT NULL,
            comments VARCHAR NOT NULL DEFAULT '',
            journal_ref VARCHAR NOT NULL DEFAULT '',
            doi VARCHAR NOT NULL DEFAULT '',
            report_no VARCHAR NOT NULL DEFAULT '',
            versions VARCHAR[] NOT NULL,
            hash VARCHAR NOT NULL,
            url VARCHAR NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            license VARCHAR NOT NULL DEFAULT '',
            abstract VARCHAR NOT NULL DEFAULT '',
            processing_status VARCHAR(20) DEFAULT 'pending',
            categories_flat VARCHAR[] NOT NULL,
            priority INTEGER NOT NULL DEFAULT 1000,
            validated BOOLEAN NOT NULL DEFAULT FALSE
        )""")
        with tqdm(total=total_lines, desc="Processing", unit="records", mininterval=0.1) as pbar:
            while len(data) > 0:
                migrate_data_to_duckdb(ds, duck, data)
                i += len(data)
                last_item = data[-1]['id']
                pbar.update(len(data))
                # print(f'✨ Processed {data[0]["id"]} ~ {data[-1]["id"]}: {i} / {total_lines} records...')
                if limit > 0 and i >= limit:
                    break
                data = _get_unprocessed()


def dump_data_arxiv_embed_text_duckdb(ds_name, path, force=False):
    global last_item, limit
    last_item, limit = -1, 0
    ds = init(ds_name)
    assert path is not None, "Path is required."
    output_dir = Path(path) / ds_name
    output_file = output_dir / f'{ds_name}.db'
    if output_dir.exists() and force:
        shutil.rmtree(output_dir)
    os.makedirs(output_dir, exist_ok=False)
    total_lines = ds.query(
        f'SELECT COUNT(*) FROM {ds.get_table_name()}'
    )[0]['count']
    print(f'⏬ Starting to process {total_lines} records...')
    data = get_unprocessed(ds)
    i = 0
    with duckdb.connect(output_file) as duck:
        # version = duck.sql("SELECT version()").fetchone()[0]
        # print(f"🔔 Using DuckDB version: {version}")
        duck.sql(f"""CREATE TABLE {ds.get_table_name()} (
            id BIGINT NOT NULL PRIMARY KEY,
            title VARCHAR,
            url VARCHAR,
            content_type VARCHAR NOT NULL,
            chunk_index BIGINT NOT NULL,
            chunk_text VARCHAR NOT NULL,
            vector UTINYINT[256],
            model VARCHAR NOT NULL,
            app_version VARCHAR NOT NULL DEFAULT 'unknown',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            original_size INTEGER,
            hash VARCHAR,
            source_id BIGINT NOT NULL
        )""")
        with tqdm(total=total_lines, desc="Processing", unit="records", mininterval=0.1) as pbar:
            while len(data) > 0:
                migrate_data_to_duckdb(ds, duck, data)
                i += len(data)
                last_item = data[-1]['id']
                pbar.update(len(data))
                # print(f'✨ Processed {data[0]["id"]} ~ {data[-1]["id"]}: {i} / {total_lines} records...')
                if limit > 0 and i >= limit:
                    break
                data = get_unprocessed(ds)


def run(name, path, force=False):
    print(f'⏬ Dumping {name}...')
    start_time = time.time()
    match name:
        case 'pd12m':
            dump_data('pd12m', path, force)
        case 'wikipedia_en':
            dump_data('wikipedia_en', path, force)
            dump_data('wikipedia_en_embed', path, force)
        case 'arxiv_duckdb': # only support cs.LG for now
            dump_data_arxiv_meta_duckdb('arxiv', path, force)
        case 'arxiv_text_duckdb': # exported all items
            dump_data_arxiv_embed_text_duckdb('arxiv_embed_text', path, force)
        case _:
            raise ValueError(f'Unsupported dataset: {name}')
    print(f'👌 Done! Time taken: {time.time() - start_time:.2f} seconds')


__all__ = [
    'run'
]
