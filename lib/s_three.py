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


def upload_file(filename, s3_key):
    s3.upload_file(filename, S3_BUCKET, s3_key)
    return f's3://{S3_BUCKET}/{s3_key}'


__all__ = [
    's3',
    'download_file',
    'upload_file',
]
