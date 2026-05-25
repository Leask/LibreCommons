from __future__ import annotations

import asyncio
import os
from functools import lru_cache
from typing import Optional

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

DEFAULT_S3_REGION_NAME = 'us-west-2'


def _normalize_optional(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


def default_s3_endpoint_url() -> Optional[str]:
    return _normalize_optional(
        os.getenv('AWS_ENDPOINT_URL_S3') or os.getenv('S3_ENDPOINT')
    )


def default_s3_region_name() -> Optional[str]:
    return _normalize_optional(
        os.getenv('AWS_REGION') or os.getenv('AWS_DEFAULT_REGION')
        or DEFAULT_S3_REGION_NAME
    )


def default_s3_access_key_id() -> Optional[str]:
    return _normalize_optional(os.getenv('AWS_ACCESS_KEY_ID'))


def default_s3_secret_access_key() -> Optional[str]:
    return _normalize_optional(os.getenv('AWS_SECRET_ACCESS_KEY'))


@lru_cache(maxsize=16)
def _cached_s3_client(
    endpoint_url: Optional[str],
    region_name: Optional[str],
    access_key_id: Optional[str],
    secret_access_key: Optional[str],
):
    kwargs = {
        'config': Config(s3={'addressing_style': 'path'}),
    }
    if endpoint_url:
        kwargs['endpoint_url'] = endpoint_url
    if region_name:
        kwargs['region_name'] = region_name
    if access_key_id:
        kwargs['aws_access_key_id'] = access_key_id
    if secret_access_key:
        kwargs['aws_secret_access_key'] = secret_access_key
    return boto3.client('s3', **kwargs)


def get_s3_client(
    *,
    endpoint_url: Optional[str] = None,
    region_name: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
):
    return _cached_s3_client(
        _normalize_optional(endpoint_url) or default_s3_endpoint_url(),
        _normalize_optional(region_name) or default_s3_region_name(),
        _normalize_optional(access_key_id) or default_s3_access_key_id(),
        _normalize_optional(secret_access_key)
        or default_s3_secret_access_key(),
    )


def build_s3_uri(bucket: str, key: str) -> str:
    return f's3://{bucket}/{key}'


def build_public_s3_url(
    bucket: str,
    key: str,
    *,
    public_base_url: Optional[str] = None,
    endpoint_url: Optional[str] = None,
) -> str:
    base_url = _normalize_optional(public_base_url)
    if base_url:
        return f'{base_url.rstrip("/")}/{key}'

    public_endpoint = _normalize_optional(endpoint_url)
    if public_endpoint:
        return f'{public_endpoint.rstrip("/")}/{bucket}/{key}'

    return f'https://{bucket}.s3.amazonaws.com/{key}'


def _is_not_found_error(exc: ClientError) -> bool:
    status = exc.response.get('ResponseMetadata', {}).get('HTTPStatusCode')
    code = exc.response.get('Error', {}).get('Code')
    return status == 404 or code in {'404', 'NoSuchKey', 'NotFound'}


def s3_key_exists(
    bucket: str,
    key: str,
    *,
    endpoint_url: Optional[str] = None,
    region_name: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
) -> bool:
    try:
        get_s3_client(
            endpoint_url=endpoint_url,
            region_name=region_name,
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
        ).head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as exc:
        if _is_not_found_error(exc):
            return False
        raise


async def async_s3_key_exists(
    bucket: str,
    key: str,
    *,
    endpoint_url: Optional[str] = None,
    region_name: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
) -> bool:
    return await asyncio.to_thread(
        s3_key_exists,
        bucket,
        key,
        endpoint_url=endpoint_url,
        region_name=region_name,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
    )


def download_s3_bytes(
    bucket: str,
    key: str,
    *,
    endpoint_url: Optional[str] = None,
    region_name: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
) -> Optional[bytes]:
    try:
        response = get_s3_client(
            endpoint_url=endpoint_url,
            region_name=region_name,
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
        ).get_object(Bucket=bucket, Key=key)
        body = response['Body']
        try:
            return body.read()
        finally:
            body.close()
    except ClientError as exc:
        if _is_not_found_error(exc):
            return None
        raise


# async def async_download_s3_bytes(
#     bucket: str,
#     key: str,
#     *,
#     endpoint_url: Optional[str] = None,
#     region_name: Optional[str] = None,
#     access_key_id: Optional[str] = None,
#     secret_access_key: Optional[str] = None,
# ) -> Optional[bytes]:
#     return await asyncio.to_thread(
#         download_s3_bytes,
#         bucket,
#         key,
#         endpoint_url=endpoint_url,
#         region_name=region_name,
#         access_key_id=access_key_id,
#         secret_access_key=secret_access_key,
#     )


def download_s3_text(
    bucket: str,
    key: str,
    *,
    encoding: str = 'utf-8',
    endpoint_url: Optional[str] = None,
    region_name: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
) -> Optional[str]:
    content = download_s3_bytes(
        bucket,
        key,
        endpoint_url=endpoint_url,
        region_name=region_name,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
    )
    if content is None:
        return None
    return content.decode(encoding)


async def async_download_s3_text(
    bucket: str,
    key: str,
    *,
    encoding: str = 'utf-8',
    endpoint_url: Optional[str] = None,
    region_name: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
) -> Optional[str]:
    return await asyncio.to_thread(
        download_s3_text,
        bucket,
        key,
        encoding=encoding,
        endpoint_url=endpoint_url,
        region_name=region_name,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
    )


def create_s3_bucket(
    bucket: str,
    *,
    endpoint_url: Optional[str] = None,
    region_name: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
) -> None:
    resolved_endpoint = _normalize_optional(endpoint_url) or default_s3_endpoint_url()
    resolved_region = _normalize_optional(region_name) or default_s3_region_name()
    client = get_s3_client(
        endpoint_url=resolved_endpoint,
        region_name=resolved_region,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
    )
    params = {'Bucket': bucket}
    if resolved_region and resolved_region != 'us-east-1' and not resolved_endpoint:
        params['CreateBucketConfiguration'] = {
            'LocationConstraint': resolved_region,
        }
    client.create_bucket(**params)


def put_s3_bytes(
    bucket: str,
    key: str,
    data: bytes,
    content_type: str,
    *,
    create_bucket_on_missing: bool = False,
    endpoint_url: Optional[str] = None,
    region_name: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
) -> None:
    client = get_s3_client(
        endpoint_url=endpoint_url,
        region_name=region_name,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
    )
    try:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
        )
    except ClientError as exc:
        code = exc.response.get('Error', {}).get('Code')
        if code != 'NoSuchBucket' or not create_bucket_on_missing:
            raise
        create_s3_bucket(
            bucket,
            endpoint_url=endpoint_url,
            region_name=region_name,
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
        )
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
        )


async def async_put_s3_bytes(
    bucket: str,
    key: str,
    data: bytes,
    content_type: str,
    *,
    create_bucket_on_missing: bool = False,
    endpoint_url: Optional[str] = None,
    region_name: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
) -> None:
    await asyncio.to_thread(
        put_s3_bytes,
        bucket,
        key,
        data,
        content_type,
        create_bucket_on_missing=create_bucket_on_missing,
        endpoint_url=endpoint_url,
        region_name=region_name,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
    )


__all__ = [
    'async_download_s3_text',
    'async_put_s3_bytes',
    'async_s3_key_exists',
    'build_public_s3_url',
    'build_s3_uri',
    'create_s3_bucket',
    'DEFAULT_S3_REGION_NAME',
    'default_s3_access_key_id',
    'default_s3_endpoint_url',
    'default_s3_region_name',
    'default_s3_secret_access_key',
    'download_s3_bytes',
    'download_s3_text',
    'get_s3_client',
    'put_s3_bytes',
    's3_key_exists',
]
