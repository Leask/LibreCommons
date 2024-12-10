# https://huggingface.co/datasets/opendiffusionai/cc12m-a_woman/blob/main/crawl.sh

INPUT=cc12m-woman-subset.jsonl.gz
OUTPUT=woman-imgs

img2dataset --url_list $INPUT  --input_format "jsonl.gz"\
    --encode_format png --encode_quality 9 \
    --url_col "url" --caption_col "caption_llava_short" --output_format files \
    --compute_hash md5 \
    --output_folder $OUTPUT --processes_count 30 --thread_count 100 \
     --resize_mode no
# Alternative last line:
#   --resize_mode keep_ratio --image_size 512 --min_image_size 300 --resize_only_if_bigger True

#             --enable_wandb True
# consider also doing:
#  find . -name *.png -size  -200 |xargs rm
