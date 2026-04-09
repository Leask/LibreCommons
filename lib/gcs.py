import asyncio
import os
from pathlib import Path
from typing import Optional

from google.cloud import storage
_gcs_client: Optional[storage.Client] = None


def get_key_by_address(gs_key):
    return gs_key[5:][gs_key[5:].index('/') + 1:]


def get_address_by_key(gs_key):
    GCS_BUCKET = os.getenv('GCS_BUCKET')
    return f'gs://{GCS_BUCKET}/{gs_key}'


def ensure_key(gs_key):
    return get_key_by_address(gs_key) if gs_key.startswith('gs://') else gs_key


def get_public_blob_path_and_url(
    bucket_name,
    file_hash,
    ext,
    prefix,
):
    blob_path = f'{prefix}/{file_hash[:2]}/{file_hash[2:4]}/{file_hash}.{ext}'
    if '.' in bucket_name:
        public_url = f'https://{bucket_name}/{blob_path}'
    else:
        public_url = f'https://storage.googleapis.com/{bucket_name}/{blob_path}'
    return blob_path, public_url


def get_gcs_client():
    global _gcs_client
    if _gcs_client is None:
        _gcs_client = storage.Client()
    return _gcs_client


def _blob_exists(bucket_name: str, blob_path: str) -> bool:
    client = get_gcs_client()
    bucket = client.bucket(bucket_name)
    blob = bucket.blob(blob_path)
    return bool(blob.exists())


async def blob_exists_async(bucket_name: str, blob_path: str) -> bool:
    return await asyncio.to_thread(_blob_exists, bucket_name, blob_path)


def _upload_bytes(
    bucket_name: str,
    blob_path: str,
    data: bytes,
    content_type: str,
) -> None:
    client = get_gcs_client()
    bucket = client.bucket(bucket_name)
    blob = bucket.blob(blob_path)
    blob.upload_from_string(data, content_type=content_type)


async def upload_bytes_async(
    bucket_name: str,
    blob_path: str,
    data: bytes,
    content_type: str,
) -> None:
    await asyncio.to_thread(
        _upload_bytes,
        bucket_name,
        blob_path,
        data,
        content_type,
    )


def _upload_file(
    bucket_name: str,
    blob_path: str,
    file_path: str,
    content_type: str,
) -> None:
    client = get_gcs_client()
    bucket = client.bucket(bucket_name)
    blob = bucket.blob(blob_path)
    with Path(file_path).open('rb') as handle:
        blob.upload_from_file(handle, content_type=content_type)


async def upload_file_async(
    bucket_name: str,
    blob_path: str,
    file_path: str,
    content_type: str,
) -> None:
    await asyncio.to_thread(
        _upload_file,
        bucket_name,
        blob_path,
        file_path,
        content_type,
    )


def download_file(gcs_key, filename, bucket=None):
    GCS_BUCKET = bucket or os.getenv('GCS_BUCKET')
    bucket_obj = get_gcs_client().bucket(GCS_BUCKET)
    blob = bucket_obj.blob(ensure_key(gcs_key))
    blob.download_to_filename(filename)
    return filename


def upload_file(filename, gcs_key, bucket=None):
    GCS_BUCKET = bucket or os.getenv('GCS_BUCKET')
    bucket_obj = get_gcs_client().bucket(GCS_BUCKET)
    blob = bucket_obj.blob(ensure_key(gcs_key))
    blob.upload_from_filename(filename)
    return gcs_key


__all__ = [
    'blob_exists_async',
    'download_file',
    'ensure_key',
    'get_address_by_key',
    'get_gcs_client',
    'get_public_blob_path_and_url',
    'get_key_by_address',
    'upload_bytes_async',
    'upload_file_async',
    'upload_file',
]
