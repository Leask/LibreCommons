import asyncio
from pathlib import Path

from google.cloud import storage


def _blob_exists(bucket_name: str, blob_path: str) -> bool:
    client = storage.Client()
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
    client = storage.Client()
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
    client = storage.Client()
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


__all__ = [
    'blob_exists_async',
    'upload_bytes_async',
    'upload_file_async',
]
