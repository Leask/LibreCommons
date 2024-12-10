# https://huggingface.co/datasets/opendiffusionai/cc12m-a_woman/blob/main/crawl.sh

INPUT=/Volumes/Ann/Datasets/meta/cc12m_woman/meta.jsonl
OUTPUT=/Volumes/Ann/Datasets/download/cc12m_woman_jpg


img2dataset --url_list $INPUT \
    --input_format "jsonl" \
    --encode_format jpg \
    --encode_quality 9 \
    --resize_mode keep_ratio \
    --image_size 7680 \
    --resize_only_if_bigger True \
    --url_col "url" --caption_col "caption_llava_short" --output_format files \
    --compute_hash md5 \
    --output_folder $OUTPUT --processes_count 30 --thread_count 100
