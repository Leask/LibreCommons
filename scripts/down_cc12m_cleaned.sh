INPUT=/Volumes/Ann/Datasets/meta/cc12m_cleaned/meta.jsonl
OUTPUT=/Volumes/Ann/Datasets/download/cc12m_cleaned_v3

img2dataset download --url_list $INPUT \
    --input_format jsonl \
    --url_col url \
    --caption_col caption_llava \
    --disable_all_reencoding True \
    --output_format files \
    --compute_hash md5 \
    --processes_count 16 \
    --thread_count 64 \
    --output_folder $OUTPUT
