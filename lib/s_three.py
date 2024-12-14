import os
import boto3

S3_BUCKET = os.getenv('S3_BUCKET')
S3_KEY = os.getenv('S3_KEY', '*')
S3_ENDPOINT = os.getenv('S3_ENDPOINT')

s3 = boto3.client('s3', endpoint_url=S3_ENDPOINT)


def download_file(s3_key, filename):
    if s3_key.startswith('s3://'):
        s3_key = s3_key[5:]
        s3_key = s3_key[s3_key.index('/') + 1:]
    s3.download_file(S3_BUCKET, s3_key, filename)
    return filename


def get_address_by_key(s3_key):
    return f's3://{S3_BUCKET}/{s3_key}'


def upload_file(filename, s3_key):
    s3.upload_file(filename, S3_BUCKET, s3_key)
    return get_address_by_key(s3_key)


def head(s3_key):
    return s3.head_object(Bucket=S3_BUCKET, Key=s3_key)


def exists(s3_key):
    try:
        head(s3_key)
        return True
    except:
        return False


__all__ = [
    'download_file',
    'exists',
    'get_address_by_key',
    'head',
    's3',
    'upload_file',
]
