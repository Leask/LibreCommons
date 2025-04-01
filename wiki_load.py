#!/usr/bin/env python3

from datetime import datetime
from lib.psql import query, batch_insert
from lib.s3 import get_address_by_key, get_url_by_key
from lib.utilitas import json_dumps
from lib.wiki import parse_wikipedia_dump
import boto3
import os

pathWikiXML = '/Volumes/Betty/Datasets/enwiki-20250201-pages-articles-multistream.xml'

S3_CONFIG = {
    "endpoint_url": "http://100.126.253.54:8333",
    "aws_access_key_id": "REDACTED_S3_ACCESS_KEY_ID",
    "aws_secret_access_key": "REDACTED_S3_SECRET_ACCESS_KEY",
    "region_name": "us-east-1",
}

S3_BUCKET = "testing-01"
DATA_DIR = "/Volumes/Ann/Tmp/wiki_ext"
MAX_WORKERS = 8
BATCH_SIZE = 10


def create_s3_client():
    """Create and return an S3 client"""
    try:
        return boto3.client('s3', **S3_CONFIG)
    except Exception as e:
        print(f"S3 connection error: {e}")
        raise


ids = []
records_to_insert = []
s3_client = None
total_processed = 0


def check_exist(id):
    if id < 199000:
        print(f"Skipping {id}, already exist in the database")
        return True
    global ids
    ids = [str(id)]
    res = query(
        'pool_1', f"SELECT id FROM ts_wikipedia_en WHERE id in ({','.join(ids)})"
    )
    if len(ids) == len(res):
        print(f"Skipping {ids}, already exist in the database")
        return True
    return False


def processor(item):
    s3_key = os.path.join('enwiki-20250201-pa-ms', f"{item['id']}.json")
    s3_client.put_object(
        Bucket=S3_BUCKET, Key=s3_key,
        Body=json_dumps(item),
        ContentType='application/json'
    )
    item['origin_storage_id'] = get_address_by_key(s3_key)
    if item['contributor'].get('username') and item['contributor'].get('id'):
        item['contributor_username'] = item['contributor']['username']
        item['contributor_id'] = item['contributor']['id']
    else:
        item['contributor_username'] = ''
        item['contributor_id'] = None
    del item['contributor']
    if not item['id']:
        return
    print(f"[{item['id']}] {get_url_by_key(s3_key)} => {item['title']} ({item['url']})")
    records_to_insert.append(item)
    if len(records_to_insert) >= BATCH_SIZE:
        insert_records_batch()


def insert_records_batch():
    global total_processed
    """Insert a batch of records into the database"""
    insert_query = """
    INSERT INTO ts_wikipedia_en (id, title, url, redirect, redirecturl,
    contributor_username, contributor_id, revisionid, parentid, namespace,
    timestamp, comment, origin, model, format, sha1, origin_storage_id)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (id) DO NOTHING
    """
    records = []
    for record in records_to_insert:
        records.append((
            record['id'], record['title'], record['url'], record['redirect'],
            record['redirecturl'], record['contributor_username'],
            record['contributor_id'], record['revisionid'], record['parentid'],
            record['namespace'], record['timestamp'], record['comment'],
            record['origin'], record['model'], record['format'], record['sha1'],
            record['origin_storage_id'],
        ))
        # print(records)
    try:
        batch_insert('pool_1', insert_query, records)
        total_processed += len(records)
        # print(f"Inserted {len(records)} records")
        records_to_insert.clear()
    except Exception as e:
        print(f"Failed to insert records: {e}")


def main():
    global s3_client
    start_time = datetime.now()
    s3_client = create_s3_client()
    try:
        s3_client.head_bucket(Bucket=S3_BUCKET)
    except:
        print(f'S3 bucket {S3_BUCKET} not accessible.'
              + ' Please check your configuration.')
        return
    print(f"Starting Wikipedia data processing at {start_time}")
    parse_wikipedia_dump(
        pathWikiXML, callback=processor, check_exist=check_exist
    )
    insert_records_batch()
    end_time = datetime.now()
    duration = end_time - start_time
    print(f"Processing completed at {end_time}")
    print(f"Total duration: {duration}")
    print(f"Total records processed: {total_processed}")


if __name__ == "__main__":
    main()
