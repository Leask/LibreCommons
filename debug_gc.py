from google.cloud import storage

import os
os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = "/Users/leask/dotfiles/keys/google_credentials_ii.json"


def download_gcs_file(bucket_name, source_blob_name, destination_file_name):
    """从 Google Cloud Storage 下载文件"""

    # 初始化 GCS 客户端
    client = storage.Client()

    # 获取存储桶（Bucket）
    bucket = client.bucket(bucket_name)

    # 获取文件（Blob）
    blob = bucket.blob(source_blob_name)

    # 下载文件
    blob.download_to_filename(destination_file_name)

    print(f"文件 {source_blob_name} 已成功下载至 {destination_file_name}")


# 示例调用
download_gcs_file(
    # id                | 435
    # paper_id          | 0704.0340
    # submitter         | ["Fam Le Kien"]
    # authors           | ["Fam Le Kien", "S. Dutta Gupta", "", "K. Hakuta"]
    # title             | Phonon-mediated decay of an atom in a surface-induced potential
    # comments          | 14 pages, 15 figures
    # journal_ref       |
    # doi               |
    # report_no         |
    # categories        | ["quant-ph"]
    # versions          | ["v1"]
    # hash              | 275cea6d339008254b631dca2d1af3e7
    # url               | https://arxiv.org/pdf/0704.0340
    # origin_storage_id | s3://testing-01/arxiv/275cea6d339008254b631dca2d1af3e7.pdf
    # created_at        | 2025-03-12 13:32:15.944803
    # updated_at        | 2025-03-12 13:32:15.886982

    #  '//arxiv-dataset/arxiv/quant-ph/pdf/9809/9809035v1.pdf'
    "arxiv-dataset", "arxiv/arxiv/pdf/0704/0704.0340v1.pdf", "9809110v1.pdf")
