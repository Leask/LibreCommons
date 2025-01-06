INPUT=/Volumes/Ann/Datasets/meta/PD12M/meta/metadata
OUTPUT=/Volumes/Ann/Datasets/download/pd12m_v3

img2dataset download --url_list $INPUT \
    --input_format parquet \
    --url_col url \
    --caption_col caption \
    --disable_all_reencoding True \
    --output_format files \
    --compute_hash md5 \
    --processes_count 8 \
    --thread_count 32 \
    --output_folder $OUTPUT
