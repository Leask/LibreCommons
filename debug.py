#!/usr/bin/env python3

from lib.caption import caption_images

if __name__ == '__main__':
    result = caption_images([
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458078.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458079.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458080.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458081.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458082.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458083.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458084.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458085.jpg'},
        # {'id': 1, 'processed_storage_id': 's3/testing-01/pd12m_v3/00245/002458086.jpg'},
        # {'id': 1, 'processed_storage_id': 's3/testing-01/pd12m_v3/00245/002458087.jpg'},
        # {'id': 1, 'processed_storage_id': 's3/testing-01/pd12m_v3/00245/002458088.jpg'},
        # {'id': 1, 'processed_storage_id': 's3/testing-01/pd12m_v3/00245/002458089.jpg'},
        # {'id': 1, 'processed_storage_id': 's3/testing-01/pd12m_v3/00245/002458090.jpg'},
        # {'id': 1, 'processed_storage_id': 's3/testing-01/pd12m_v3/00245/002458092.jpg'},
        # {'id': 1, 'processed_storage_id': 's3/testing-01/pd12m_v3/00245/002458093.jpg'},
        # {'id': 1, 'processed_storage_id': 's3/testing-01/pd12m_v3/00245/002458094.jpg'},
        # {'id': 1, 'processed_storage_id': 's3/testing-01/pd12m_v3/00245/002458095.jpg'},
        # {'id': 1, 'processed_storage_id': 's3/testing-01/pd12m_v3/00245/002458096.jpg'},
        # {'id': 1, 'processed_storage_id': 's3/testing-01/pd12m_v3/00245/002458097.jpg'},
    ])
    print(result)
