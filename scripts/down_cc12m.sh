INPUT=/Volumes/Ann/Datasets/meta/cc12m/meta.tsv
OUTPUT=/Volumes/Ann/Datasets/download/cc12m_jpg


img2dataset --url_list $INPUT \
    --input_format "tsv" \
    --encode_format jpg \
    --encode_quality 9 \
    --resize_mode keep_ratio \
    --image_size 7680 \
    --resize_only_if_bigger True \
    --url_col "url" \
    --caption_col "caption" \
    --output_format files \
    --compute_hash md5 \
    --output_folder $OUTPUT --processes_count 16 --thread_count 64
