#!/usr/bin/env python3

from lib.embedding import MAX_SIZE, encode_image, encode_text
from lib.preprocess import process
from lib.s3 import download_file, get_url_by_key
from lib.utilitas import Image, json_dumps, sha256
from lib.dataset import get_dataset
from lib.deduplicate import search_similar_siglip
from torch.utils.data import Dataset, DataLoader
from lib.s3 import get_url_by_key
import os
import tempfile

dummy_image = Image.new('RGB', (MAX_SIZE, MAX_SIZE), color='black')


class ImageListDataset(Dataset):
    def __init__(self, images):
        self.images = images

    def __len__(self):
        return len(self.images)

    def __getitem__(self, idx):
        return self.images[idx]


def img_collate(meta_items):
    task_hash = sha256(json_dumps(meta_items))
    temp_path = tempfile.TemporaryDirectory(suffix=f'-{task_hash}')
    images = []
    for meta in meta_items:
        s3_address = meta['processed_storage_id']
        url = get_url_by_key(s3_address)
        filename = os.path.join(temp_path.name, f"{sha256(s3_address)}.jpg")
        snapshot = f"[{meta['id']}] {url}"
        print(f'🖼️ Fetching image: {snapshot} => {filename}')
        try:
            download_file(s3_address, filename)
            ps_result = process(filename, max_size=MAX_SIZE,
                                in_pil=False)  # TODO: in_pil=True
            images.append(
                {'id': meta['id'], 'image': ps_result['processed_image']}
            )
        except Exception as e:
            print(f'❌ ({snapshot}) {e}')
            images.append({'id': None, 'image': dummy_image})
    return images


if __name__ == '__main__':
    ds = get_dataset('alpha')

    # print(end_res[0])
    # SIMILARITY_THRESHOLD = 0.1
    # resp = search_similar_siglip(
    #     ds,  end_res[0], threshold=SIMILARITY_THRESHOLD)

    # end_res = encode_text(['human using notebook'])
    # print(end_res)
    # resp = ds.query(
    #     """
    #     SELECT id, vector_siglip,
    #     (vector_siglip <=> %s) as distance,
    #     ((2 - (vector_siglip <=> %s)) / 2) as similarity,
    #     processed_storage_id
    #     FROM ii_alpha
    #     ORDER BY vector_siglip <=> %s
    #     LIMIT 1000
    #     """,
    #     (end_res[0], end_res[0], end_res[0])
    # )
    # for item in resp:
    #     print(item['id'], get_url_by_key(item['processed_storage_id']))
    # exit()
    image_list = [
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458078.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458079.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458080.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458081.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458082.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458083.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458084.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458085.jpg'},
        {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458086.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458087.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458088.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458089.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458090.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458092.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458093.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458094.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458095.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458096.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458097.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458078.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458079.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458080.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458081.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458082.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458083.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458084.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458085.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458086.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458087.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458088.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458089.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458090.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458092.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458093.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458094.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458095.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458096.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458097.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458078.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458079.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458080.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458081.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458082.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458083.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458084.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458085.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458086.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458087.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458088.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458089.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458090.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458092.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458093.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458094.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458095.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458096.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458097.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458078.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458079.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458080.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458081.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458082.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458083.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458084.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458085.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458086.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458087.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458088.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458089.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458090.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458092.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458093.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458094.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458095.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458096.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458097.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458078.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458079.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458080.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458081.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458082.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458083.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458084.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458085.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458086.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458087.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458088.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458089.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458090.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458092.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458093.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458094.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458095.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458096.jpg'},
        # {'id': 1, 'processed_storage_id': 's3://testing-01/pd12m_v3/00245/002458097.jpg'},

    ]

    dataloader = DataLoader(
        dataset=ImageListDataset(image_list),
        batch_size=len(image_list),
        shuffle=False,
        drop_last=False,
        num_workers=len(image_list),
        collate_fn=img_collate,
    )

    ids, imgs, result = [], [], {}
    for _, images in enumerate(dataloader):
        _ids, _imgs = zip(*((item['id'], item['image']) for item in images))
        ids.extend(_ids)
        imgs.extend(_imgs)
    end_res = encode_image(imgs)
    print(end_res.shape, end_res.dtype)
    print(end_res)
