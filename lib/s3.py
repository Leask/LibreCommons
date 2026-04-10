import os
import boto3
import json
import logging
import requests


S3_BUCKET = os.getenv('S3_BUCKET')
S3_ENDPOINT = os.getenv('S3_ENDPOINT')
AWS_ACCESS_KEY_ID = os.getenv('AWS_ACCESS_KEY_ID')
AWS_SECRET_ACCESS_KEY = os.getenv('AWS_SECRET_ACCESS_KEY')
HJ_T01_ENDPOINT = os.getenv('HJ_T01_ENDPOINT')
logger = logging.getLogger(__name__)


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)

s3 = boto3.client(
    's3', endpoint_url=S3_ENDPOINT, aws_access_key_id=AWS_ACCESS_KEY_ID,
    aws_secret_access_key=AWS_SECRET_ACCESS_KEY
)


def get_key_by_address(s3_key):
    return s3_key[5:][s3_key[5:].index('/') + 1:]


def get_address_by_key(s3_key, REDACTED):
    return f's3://{bucket}/{s3_key}'


def ensure_key(s3_key):
    return get_key_by_address(s3_key) if s3_key.startswith('s3://') else s3_key


def get_url_by_key(s3_key, REDACTED):
    return f'https://s3.jhuo.ca/{bucket}/{ensure_key(s3_key)}'
    # return f'https://s3.leaskh.com/{bucket}/{ensure_key(s3_key)}'
    # return f'https://ftp.ncbi.nlm.nih.gov/pub/pmc/{ensure_key(s3_key)}'


def get_url_by_key_hj_t01(s3_key):
    return s3_key.replace('s3://', f'{HJ_T01_ENDPOINT}/buckets/')


def download_file(s3_key, filename=None, log=False, parse_json=False, REDACTED):
    import time
    key = ensure_key(s3_key)
    start = time.time()
    if filename:
        s3.download_file(bucket, key, filename)
    else:
        content = s3.get_object(Bucket=bucket, Key=key)['Body'].read()
        if parse_json:
            content = json.loads(content)
    end = time.time()
    if log:
        print(f'Downloaded {s3_key} in {end - start} seconds')
    return filename if filename else content


def upload_file(filename, s3_key, REDACTED):
    s3_key = ensure_key(s3_key)
    s3.upload_file(filename, bucket, s3_key)
    return get_address_by_key(s3_key, bucket=bucket)


def upload_file_via_http(filename, s3_key, REDACTED):
    s3_key = ensure_key(s3_key)
    url = f'{HJ_T01_ENDPOINT}/buckets/{bucket}/{s3_key}'
    with open(filename, 'rb') as f:
        files = {'file': (os.path.basename(filename), f)}
        resp = requests.post(url, files=files)
        resp.raise_for_status()
    return get_address_by_key(s3_key, bucket=bucket)


def put(body, s3_key, REDACTED):
    s3_key = ensure_key(s3_key)
    s3.put_object(
        Bucket=bucket,
        Key=s3_key,
        Body=body,
        ContentType='application/json'
    )
    return get_address_by_key(s3_key, bucket=bucket)


def put_via_http(body, s3_key, REDACTED):
    s3_key = ensure_key(s3_key)
    url = f'{HJ_T01_ENDPOINT}/buckets/{bucket}/{s3_key}'
    files = {'file': ('file', body)}
    resp = requests.post(url, files=files)
    resp.raise_for_status()
    return get_address_by_key(s3_key, bucket=bucket)


def head(s3_key):
    return s3.head_object(Bucket=S3_BUCKET, Key=s3_key)


def delete(s3_key, REDACTED):
    return s3.delete_object(Bucket=bucket, Key=ensure_key(s3_key))


def delete_via_http(s3_key, REDACTED):
    s3_key = ensure_key(s3_key)
    url = f'{HJ_T01_ENDPOINT}/buckets/{bucket}/{s3_key}'
    resp = requests.delete(url)
    resp.raise_for_status()
    return get_address_by_key(s3_key, bucket=bucket)


def exists(s3_key):
    try:
        head(ensure_key(s3_key))
        return True
    except:
        return False


__all__ = [
    'delete',
    'download_file',
    'ensure_key',
    'exists',
    'get_address_by_key',
    'get_key_by_address',
    'get_url_by_key',
    'head',
    'put',
    's3',
    'upload_file',
]
