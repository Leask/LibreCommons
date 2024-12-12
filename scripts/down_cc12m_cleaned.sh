INPUT=/Volumes/Ann/Datasets/meta/cc12m_cleaned/meta.jsonl
OUTPUT=/Volumes/Ann/Datasets/download/cc12m_cleaned_jpg


img2dataset --url_list $INPUT \
    --input_format "jsonl" \
    --encode_format jpg \
    --encode_quality 9 \
    --resize_mode keep_ratio \
    --image_size 7680 \
    --resize_only_if_bigger True \
    --url_col "url" \
    --caption_col "caption_llava" \
    --output_format files \
    --compute_hash md5 \
    --output_folder $OUTPUT --processes_count 16 --thread_count 64
