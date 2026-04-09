from io import StringIO
from archived.dataset import init
from numpy.typing import NDArray
from pathlib import Path
from tqdm import tqdm
import csv
import numba
import numpy
import os
import shutil
import time

BATCH_SIZE = 100
ENCODE = 'utf-8'
SCALAR_QUANTIZATION_LIMIT_8BIT = 0.3
last_item, slice_size = 0, 1000 * 1000 * 1000 # 1GB
buffer, file_index = '', 0
to_write = None

# Note, DUMP to sql:
# CREATE TABLE ts_arxiv_sections_export AS
# SELECT ts_arxiv_sections.*
# FROM ts_arxiv_sections
# JOIN ts_arxiv ON ts_arxiv_sections.id = ts_arxiv.id
# WHERE ts_arxiv.license LIKE '%creativecommons%';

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


@numba.njit(error_model="numpy", parallel=False)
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


def migrate_arxiv_data(ds, data_list, dimension=0, quantize=0):
    global to_write
    if not data_list:
        return
    for data in data_list:
        if 'normalvector' in data:
            data['vector'] = data['normalvector']
            data.pop('normalvector')
    for col in data_list[0].keys():
        if col.endswith('vector'):
            id_list, vectors = [], []
            for i, data in enumerate(data_list):
                if data[col] is not None:
                    id_list.append(i)
                    vectors.append(data[col].to_numpy())
            if len(vectors) == 0:
                continue
            vectors = numpy.stack(vectors)
            vectors = vectors.astype(numpy.float32)
            vector_array = batch_reduce_vector_dimension(vectors, dimension)
            vector_list = fast_uniform_scalar_quantize(vector_array, bits=quantize)
            for i, j in enumerate(id_list):
                data_list[j][col] = vector_list[i]
    for data in data_list:
        for field in ['submitter', 'authors', 'categories_flat', 'versions']:
            if field in data and isinstance(data[field], (list, dict)):
                if isinstance(data[field], dict):
                    data[field] = list(data[field].values())
                data[field] = [str(x) for x in data[field]]
        to_write[ds.get_table_name()]['data'].append(data)


def flush_data():
    global to_write
    # migrate ts_arxiv_sections
    maped_data = {}
    for item in to_write['ts_arxiv_sections']['data']:
        maped_data[item['id']] = {
            'introduction': item['introduction_text'],
            'conclusion': item['conclusion_text'],
        }
    to_write['ts_arxiv_sections']['data'] = maped_data
    to_write['ts_arxiv_sections']['migrated'] = True
    # migrate ts_arxiv_embed_section_text
    maped_data = {}
    for item in to_write['ts_arxiv_embed_section_text']['data']:
        maped_data[item['id']] = {
            'abstract_vector': None,
            'introduction_vector': item['introduction_vector'],
            'conclusion_vector': item['conclusion_vector'],
        }
    to_write['ts_arxiv_embed_section_text']['data'] = maped_data
    # migrate embedding data
    for item in to_write['ts_arxiv_embed_abstract']['data']:
        if item['id'] not in to_write['ts_arxiv_embed_section_text']['data']:
            to_write['ts_arxiv_embed_section_text']['data'][item['id']] = {
                'abstract_vector': None,
                'introduction_vector': None,
                'conclusion_vector': None,
            }
        to_write['ts_arxiv_embed_section_text']['data'][item['id']]['abstract_vector'] = item['vector']
    to_write['ts_arxiv_embed_abstract']['migrated'] = True
    # migrate ts_arxiv_embed_section_text
    list_data = []
    for key in to_write['ts_arxiv_embed_section_text']['data']:
        list_data.append({
            'id': key,
            **to_write['ts_arxiv_embed_section_text']['data'][key]
        })
    to_write['ts_arxiv_embed_section_text']['data'] = list_data
    # migrate ts_arxiv
    to_write['ts_arxiv']['data'] = [
        {
            **item,
            'introduction': to_write['ts_arxiv_sections']['data'].get(item['id'], {}).get('introduction', ''),
            'conclusion': to_write['ts_arxiv_sections']['data'].get(item['id'], {}).get('conclusion', ''),
        } for item in to_write['ts_arxiv']['data']
    ]
    for item in to_write:
        if len(to_write[item]['data']) == 0 or to_write[item]['migrated']:
            continue
        columns = to_write[item]['data'][0].keys()
        filename = Path(to_write[item]['output_dir']) / \
            f"{item}_{to_write[item]['file_index']:07}.csv"
        is_new_file = not filename.exists()
        cur_file = open(filename, 'a', encoding=ENCODE, newline='')
        writer = csv.writer(cur_file)
        if is_new_file:
            writer.writerow(columns)
            cur_file.flush()
        cur_size = cur_file.tell()
        for line in to_write[item]['data']:
            temp_buf = StringIO()
            temp_writer = csv.writer(temp_buf)
            temp_writer.writerow(format_csv_row(line, columns))
            row_bytes = temp_buf.getvalue().encode(ENCODE)
            line_size = len(row_bytes)
            if cur_size + line_size > slice_size:
                cur_file.close()
                to_write[item]['file_index'] += 1
                filename = Path(to_write[item]['output_dir']) / \
                    f"{item}_{to_write[item]['file_index']:07}.csv"
                cur_file = open(filename, 'a', encoding=ENCODE, newline='')
                writer = csv.writer(cur_file)
                writer.writerow(columns)
                cur_file.flush()
                cur_size = cur_file.tell()
            cur_file.write(row_bytes.decode(ENCODE))
            cur_size += line_size
        cur_file.close()
    for item in to_write:
        to_write[item]['data'] = []


def dump_data_arxiv(
    ds_name, path, categories=None, source=None,
    dimension=0, quantize=0, limit=0, force=False
):
    global last_item, to_write
    last_item = -1
    query_patch = f"'{categories}' = ANY (categories_flat)" if categories else ""
    ds_meta = init(ds_name)
    ds_abstract = init(f'{ds_name}_embed_abstract')
    ds_sections = init(f'{ds_name}_sections')
    ds_embed_section_text = init(f'{ds_name}_embed_section_text')
    ds_text = init(f'{ds_name}_embed_text')
    # ds_image = init(f'{ds_name}_embed_image')
    columns_meta = [
        'id', 'paper_id', 'submitter', 'authors', 'title', 'comments',
        'journal_ref', 'doi', 'report_no', 'versions', 'hash', 'url',
        'created_at', 'updated_at', 'license', 'abstract', 'processing_status',
        'categories_flat', 'priority', 'validated',
    ]
    dimension = dimension or 128
    quantize = quantize or 8
    assert path is not None, "Path is required."
    assert 0 < dimension <= 768, "Dimension must be between 1 and 768"
    assert 1 <= quantize <= 8, "Quantize must be between 1 and 8"
    output_dir = Path(path) / ds_name
    if output_dir.exists():
        if force:
            shutil.rmtree(output_dir)
        else:
            raise Exception(f'{output_dir} already exists, use --force to overwrite')
    os.makedirs(output_dir, exist_ok=False)
    to_write = {ds_meta.get_table_name(): {
        'ds': ds_meta, 'file_index': 0,
        'data': [], 'output_dir': output_dir, 'migrated': False
    }}
    if source is None or source == 'abstract':
        to_write[ds_abstract.get_table_name()] = {
            'ds': ds_abstract, 'file_index': 0,
            'data': [], 'output_dir': output_dir, 'migrated': False
        }
    # if source is None or source == 'text':
    #     to_write[ds_text.get_table_name()] = {
    #         'ds': ds_text, 'file_index': 0,
    #         'data': [], 'output_dir': output_dir, 'migrated': False
    #     }
    if source is None or source == 'sections':
        to_write[ds_sections.get_table_name()] = {
            'ds': ds_sections, 'file_index': 0,
            'data': [], 'output_dir': output_dir, 'migrated': False
        }
        to_write[ds_embed_section_text.get_table_name()] = {
            'ds': ds_embed_section_text, 'file_index': 0,
            'data': [], 'output_dir': output_dir, 'migrated': False
        }
    # if source is None or source == 'image':
    #     to_write[ds_image.get_table_name()] = {
    #         'ds': ds_image, 'file_index': 0,
    #         'data': [], 'output_dir': output_dir
    #     }
    total_lines = ds_meta.query(
        f'SELECT COUNT(*) FROM {ds_meta.get_table_name()} {f"WHERE {query_patch}" if query_patch else ""}'
    )[0]['count']
    print(f'⏬ Starting to process {ds_meta.get_table_name()} with {total_lines} records...')
    def _get_unprocessed():
        return get_unprocessed(ds_meta, columns_meta, f'{f"AND {query_patch}" if query_patch else ""}')
    data = _get_unprocessed()
    i = 0
    with tqdm(total=total_lines, desc="Processing", unit="records", mininterval=0.1) as pbar:
        while len(data) > 0:
            i += len(data)
            migrate_arxiv_data(ds_meta, data)
            # print(f'✨ Processing: {data[0]["id"]} - {data[-1]["id"]} ({i}/{total_lines})')
            for n in to_write:
                if n == ds_sections.get_table_name():
                    ids = [item['id'] for item in data if 'creativecommons' in item['license']]
                else:
                    ids = [item['id'] for item in data]
                if n == ds_meta.get_table_name() or not ids:
                    continue
                dump_data_arxiv_sub(
                    to_write[n]['ds'], ids, dimension, quantize,
                    id_field='id' if to_write[n]['ds'] in [
                        ds_abstract, ds_sections, ds_embed_section_text
                    ] else 'source_id',
                )
            last_item = data[-1]['id']
            flush_data()
            pbar.update(len(data))
            if limit > 0 and i >= limit:
                break
            data = _get_unprocessed()


def dump_data_arxiv_sub(
    ds, source_id, dimension=0, quantize=0, id_field='source_id',
):
    placeholders = ','.join(['%s'] * len(source_id))
    data = ds.query(
        f'SELECT * FROM {ds.get_table_name()} WHERE {id_field} IN ({placeholders})',
        source_id
    )
    return migrate_arxiv_data(ds, data, dimension, quantize)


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
        case 'arxiv':
            dump_data_arxiv(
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
    return [item[field] for field in fields or item.keys()]


__all__ = [
    'run'
]
