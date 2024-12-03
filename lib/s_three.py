import os
import boto3

S3_BUCKET = os.getenv('S3_BUCKET')
S3_ENDPOINT = os.getenv('S3_ENDPOINT')

s3 = boto3.client('s3', endpoint_url=S3_ENDPOINT)


def upload_file(filename, s3_key):
    print(filename, S3_BUCKET, s3_key)
    s3.upload_file(filename, S3_BUCKET, s3_key)
    return f's3://{S3_BUCKET}/{s3_key}'


__all__ = [
    's3',
    'upload_file',
]
