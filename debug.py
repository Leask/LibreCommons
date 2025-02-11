from lib.utilitas import inspect_file, json_dumps
from lib.preprocess import process

import re
import os
from PIL import Image, ImageDraw
from vllm import LLM, SamplingParams


def extract_captions(text):
    long_match = re.search(r'^.*caption\.long:\s*(.*?)\s*$', text, re.MULTILINE)
    short_match = re.search(r'^.*caption\.short:\s*(.*?)\s*$', text, re.MULTILINE)
    long = long_match.group(1).strip('"').strip() if long_match else None
    short = short_match.group(1).strip('"').strip() if short_match else None
    return long, short

def load_model(model_name="Qwen/Qwen2-VL-7B-Instruct"):
    llm = LLM(
        model=model_name,
        max_model_len=7000,
        max_num_seqs=5,
		gpu_memory_utilization=0.97,
        # Note - mm_processor_kwargs can also be passed to generate/chat calls
        #mm_processor_kwargs={
        #    "min_pixels": 28 * 28,
        #    "max_pixels": 1024 * 28 * 28,
        #},
        disable_mm_preprocessor_cache=True,
        enforce_eager=True
        #disable_mm_preprocessor_cache=args.disable_mm_preprocessor_cache,
    )

    return llm


def load_all_prompts_tmpl(tmpl_dir = "./prompts"):
    tmpl_dict = {}
    for filename in os.listdir(tmpl_dir):
        if filename.endswith(".txt"):
            filepath = os.path.join(tmpl_dir, filename)
            with open(filepath, "r") as f:
                content = f.read()
                tmpl_dict[filename] = content
    return tmpl_dict


def build_prompt_input(tmpl_dict, images):
    question = tmpl_dict["image_question_base.txt"]
    placeholder = "<|image_pad|>"
    prompt = ("<|im_start|>system\nYou are a helpful assistant.<|im_end|>\n"
              f"<|im_start|>user\n<|vision_start|>{placeholder}<|vision_end|>"
              f"{question}<|im_end|>\n"
              "<|im_start|>assistant\n")

    inputs = []
    for image in images:
        item = {"prompt": prompt,
        "multi_modal_data": {
            "image": image
        }}
        inputs.append(item)
    return inputs

