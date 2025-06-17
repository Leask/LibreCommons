from lib.dataset import init
from numpy.typing import NDArray
from pathlib import Path
from tqdm import tqdm
import duckdb
import numba
import numpy
import os
import shutil
import time

BATCH_SIZE = 100
ENCODE = 'utf-8'
SCALAR_QUANTIZATION_LIMIT_8BIT = 0.3
last_item, slice_size = 0, 1000 * 1000 # 1GB  # * 1000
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


def get_header(keys):
    return ','.join(keys) + '\n'


def write_file(ds, header, output_dir):
    global buffer, file_index
    if len(buffer) > 0:
        with open(
            Path(output_dir) / f'{ds.get_table_name()}_{file_index:07}.csv', \
                'w', encoding=ENCODE) as f:
            f.write(header + buffer)
        buffer = ''
        file_index += 1


def dump_data(ds_name, path, force=False, limit=0):
    global buffer, last_item
    last_item = -1
    ds = init(ds_name)
    assert path is not None, "Path is required."
    output_dir = Path(path) / ds_name
    if output_dir.exists() and force:
        shutil.rmtree(output_dir)
    os.makedirs(output_dir, exist_ok=False)
    total_lines = ds.query(f'SELECT COUNT(*) FROM {ds.get_table_name()}')[0]['count']
    data = get_unprocessed(ds)
    keys = data[0].keys() if len(data) > 0 else []
    header = get_header(keys) if len(data) > 0 else ''
    i = 0
    with tqdm(total=total_lines, desc="Processing") as pbar:
        should_break = False
        while len(data) > 0:
            for item in data:
                i += 1
                pbar.update(1)
                last_item = item['id']
                buffer += format_csv_row(item, keys) + '\n'
                if i >= limit > 0:
                    should_break = True
                    break
                if len((header + buffer).encode(ENCODE)) > slice_size:
                    write_file(ds, header, output_dir)
            if should_break:
                break
            data = get_unprocessed(ds)
    write_file(ds, header, output_dir)


@numba.njit(error_model="numpy", parallel=True)
def fast_uniform_scalar_quantize(
    emb_matrix: NDArray[numpy.float32],
    bits: int = 8,
    limit: float = SCALAR_QUANTIZATION_LIMIT_8BIT,
) -> NDArray[numpy.uint8]:
    """
    Quantize float32 vectors to uint8 with specified bit depth.
    Args:
        emb_matrix: Input float32 matrix
        limit: Value range limit, default 0.3
        bits: Number of bits for quantization (1-8), default 8
    Returns:
        Quantized uint8 matrix
    """
    num_row, num_col = emb_matrix.shape
    assert limit > 0
    max_value = (1 << bits) - 1  # 2^bits - 1
    out = numpy.empty((num_row, num_col), dtype=numpy.uint8)
    bin_width = 2 * limit / max_value
    for i in numba.prange(num_row):
        for j in range(num_col):
            out[i, j] = round(max(0, min(
                2 * limit, limit + emb_matrix[i, j]
            )) / bin_width)
    return out


def batch_reduce_vector_dimension(
    vectors: NDArray[numpy.float32],
    target_dim: int,
) -> NDArray[numpy.float32]:
    """
    Reduce vector dimension by averaging adjacent dimensions.
    Args:
        vectors: Input float32 matrix
        target_dim: Target dimension
    Returns:
        Reduced float32 matrix
    """
    return vectors[:, :target_dim]


def migrate_data_to_duckdb(ds, duck, data_list, dimension=0, quantize=0):
    if not data_list:
        return
    for data in data_list:
        if 'normalvector' in data:
            data['vector'] = data['normalvector']
            data.pop('normalvector')
    columns = data_list[0].keys()
    columns_str = ', '.join(columns)
    values = []
    if 'vector' in columns:
        vectors = numpy.stack([data['vector'].to_numpy() for data in data_list])
        vectors = vectors.astype(numpy.float32)
        vector_array = batch_reduce_vector_dimension(vectors, dimension)
        vector_list = fast_uniform_scalar_quantize(vector_array, bits=quantize)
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
    sql = f"""INSERT INTO {ds.get_table_name()} ({columns_str})
        VALUES ({','.join(['?'] * len(columns))})"""
    return duck.executemany(sql, values)


def dump_data_arxiv_meta_duckdb(
    ds_name, path, categories=None, source=None,
    dimension=0, quantize=0, limit=0, force=False
):
    global last_item
    last_item = -1
    query_patch = f"'{categories}' = ANY (categories_flat)" if categories else ""
    ds_meta = init(ds_name)
    ds_abstract = init(f'{ds_name}_embed_abstract')
    ds_text = init(f'{ds_name}_embed_text')
    # ds_image = init(f'{ds_name}_embed_image')
    columns_meta = [
        'id', 'paper_id', 'submitter', 'authors', 'title', 'comments',
        'journal_ref', 'doi', 'report_no', 'versions', 'hash', 'url',
        'created_at', 'updated_at', 'license', 'abstract', 'processing_status',
        'categories_flat', 'priority', 'validated',
    ]
    data_list = []
    dimension = dimension or 128
    quantize = quantize or 8
    assert path is not None, "Path is required."
    assert 0 < dimension <= 768, "Dimension must be between 1 and 768"
    assert 1 <= quantize <= 8, "Quantize must be between 1 and 8"
    init_sql = [
        f"""CREATE TABLE {ds_meta.get_table_name()} (
            id BIGINT NOT NULL PRIMARY KEY,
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
        )""",
    ]
    if source is None or source == 'abstract':
        init_sql.append(
            f"""CREATE TABLE {ds_abstract.get_table_name()} (
                id BIGINT NOT NULL PRIMARY KEY,
                vector UTINYINT[{dimension}],
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                app_version VARCHAR NOT NULL DEFAULT 'unknown'
            )""",
        )
        data_list.append(ds_abstract)
    if source is None or source == 'text':
        init_sql.append(
            f"""CREATE TABLE {ds_text.get_table_name()} (
            id BIGINT NOT NULL PRIMARY KEY,
            title VARCHAR,
            url VARCHAR,
            content_type VARCHAR NOT NULL,
            chunk_index BIGINT NOT NULL,
            chunk_text VARCHAR NOT NULL,
            vector UTINYINT[{dimension}],
            model VARCHAR NOT NULL,
            app_version VARCHAR NOT NULL DEFAULT 'unknown',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            original_size INTEGER,
            hash VARCHAR,
            source_id BIGINT NOT NULL
            )""",
        )
        data_list.append(ds_text)
    # if source is None or source == 'image':
    #     init_sql.append(
    #         f"""CREATE TABLE {ds_image.get_table_name()} (
    #             id BIGINT NOT NULL PRIMARY KEY,
    #             source_id BIGINT NOT NULL,
    #             title VARCHAR,
    #             url VARCHAR,
    #             content_type VARCHAR NOT NULL,
    #             chunk_index BIGINT NOT NULL,
    #             chunk_text TEXT NOT NULL,
    #             vector UTINYINT[{dimension}],
    #             model VARCHAR NOT NULL,
    #             app_version VARCHAR NOT NULL DEFAULT 'unknown',
    #             created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    #             updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    #             original_size INTEGER,
    #             hash VARCHAR,
    #             normalvector UTINYINT[{dimension}]
    #         )""",
    #     )
    #     data_list.append(ds_image)
    output_dir = Path(path) / ds_name
    output_file = output_dir / f'{ds_name}.db'
    if output_dir.exists():
        if force:
            shutil.rmtree(output_dir)
        else:
            raise Exception(f'{output_dir} already exists, use --force to overwrite')
    os.makedirs(output_dir, exist_ok=False)
    total_lines = ds_meta.query(
        f'SELECT COUNT(*) FROM {ds_meta.get_table_name()} {f"WHERE {query_patch}" if query_patch else ""}'
    )[0]['count']
    print(f'⏬ Starting to process {ds_meta.get_table_name()} with {total_lines} records...')
    def _get_unprocessed():
        return get_unprocessed(ds_meta, columns_meta, f'{f"AND {query_patch}" if query_patch else ""}')
    data = _get_unprocessed()
    i = 0
    with duckdb.connect(output_file) as duck:
        version = duck.sql("SELECT version()").fetchone()[0]
        print(f"🔔 Using DuckDB version: {version}")
        for sql in init_sql:
            duck.sql(sql)
        with tqdm(total=total_lines, desc="Processing", unit="records", mininterval=0.1) as pbar:
            while len(data) > 0:
                i += len(data)
                migrate_data_to_duckdb(ds_meta, duck, data)
                print(f'✨ [Stage 1] Processing meta   => {data[0]["id"]} - {data[-1]["id"]} ({i}/{total_lines})')
                to_insert = {}
                for item in data:
                    for _ds in data_list:
                        sub_data = dump_data_arxiv_embed_duckdb(
                            _ds, duck, item['id'], dimension, quantize,
                            id_field='id' if _ds == ds_abstract else 'source_id',
                            no_insert=True
                        )
                        if len(sub_data) == 0:
                            continue
                        if to_insert.get(_ds.get_table_name()) is None:
                            to_insert[_ds.get_table_name()] = {
                                'ds': _ds, 'data': [],
                            }
                        for item in sub_data:
                            to_insert[_ds.get_table_name()]['data'].append(item)
                sub_items = 0
                for key in to_insert:
                    sub_items += len(to_insert[key]['data'])
                    migrate_data_to_duckdb(
                        to_insert[key]['ds'], duck, to_insert[key]['data'],
                        dimension, quantize
                    )
                print(f'✨ [Stage 2] Processing related => {sub_items} records...')
                last_item = data[-1]['id']
                pbar.update(len(data))
                if limit > 0 and i >= limit:
                    break
                data = _get_unprocessed()


def dump_data_arxiv_embed_duckdb(
    ds, duck, source_id, dimension=0, quantize=0,
    id_field='source_id', no_insert=False,
):
    data = ds.query(
        f'SELECT * FROM {ds.get_table_name()} WHERE {id_field} = %s',
        (source_id,)
    )
    return data if no_insert else \
        migrate_data_to_duckdb(ds, duck, data, dimension, quantize)


def run(
    name, path, category=None, source=None,
    dimension=0, quantize=0, limit=0, force=False
):
    print(f'⏬ Dumping {name}...')
    start_time = time.time()
    match name:
        case 'pd12m':
            dump_data('pd12m', path, force)
        case 'wikipedia_en':
            dump_data('wikipedia_en', path, force)
            dump_data('wikipedia_en_embed', path, force)
        case 'arxiv_duckdb':
            dump_data_arxiv_meta_duckdb(
                'arxiv', path, category, source,
                dimension, quantize, limit, force
            )
        case _:
            raise ValueError(f'Unsupported dataset: {name}')
    print(f'👌 Done! Time taken: {time.time() - start_time:.2f} seconds')


def format_csv_value(value):
    if value is None:
        return ''
    if isinstance(value, (list, dict)):
        value = str(value)
    value = str(value)
    if any(c in value for c in [',', '"', '\n', '\r']):
        value = value.replace('"', '""')
        value = f'"{value}"'
    return value


def format_csv_row(item, fields=None):
    return ','.join(
        format_csv_value(item[field]) for field in fields or item.keys()
    )


__all__ = [
    'run'
]
