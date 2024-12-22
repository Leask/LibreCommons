INPUT=/Volumes/Ann/Datasets/meta/cc12m/meta.tsv
OUTPUT=/Volumes/Ann/Datasets/download/cc12m_v2

img2dataset download --url_list $INPUT \
    --input_format "tsv" \
    --url_col "url" \
    --caption_col "caption" \
    --resize_mode no \
    --skip_reencode True \
    --output_format files \
    --compute_hash md5 \
    --output_folder $OUTPUT --processes_count 16 --thread_count 64
