import os
import time
import yaml
import csv
import torch
import torchdata
from io import BytesIO
from pathlib import Path
from s3torchconnector import S3MapDataset, S3IterableDataset
from torch.utils.data import DataLoader, Dataset, default_collate
from vllm import SamplingParams
from torch.utils.data.datapipes.iter import  IterableWrapper
import re
import os
from PIL import Image, ImageDraw
from vllm import LLM, SamplingParams

Image.MAX_IMAGE_PIXELS = None

#DATASET_URI="s3://testing-01/download/cc12m"
DATASET_URI="s3://testing-01/pd12m_v3/00015"
REGION = "us-east-1"
TEMP_DIR = "/home/leask/Desktop/dataset"
SAVE_DEBUG_OUTPUT = True


def img_collate(batch):
    processed_batch = []
    # Create a dummy black image of size 384x384
    #dummy_image = Image.new('RGB', (512, 512), color='black')
    for object in batch:
        #print("object.key:", object.key)
        try:
            _, tail = os.path.split(object.key)
            temp_filename = os.path.join(TEMP_DIR, tail)
            if object.key.endswith(".json"):
                continue
            if object.key.endswith(".txt"):
                if SAVE_DEBUG_OUTPUT:
                    content = object.read()
                    with open(temp_filename, "wb") as f:
                        f.write(content)
            else:
                #TODO: add more image format converter, including webp and other format which not support by PIL
                content = object.read()
                image_pil = Image.open(BytesIO(content))
                max_size = 512
                width, height = image_pil.size
                scale = max_size / max(width, height)
                # Only resize if the image is larger than max_size
                if scale < 1:
                    new_width = int(width * scale)
                    new_height = int(height * scale)
                    image_pil = image_pil.resize((new_width, new_height), Image.Resampling.LANCZOS)
                processed_batch.append((image_pil, object.key))
                if SAVE_DEBUG_OUTPUT:
                    with open(temp_filename, "wb") as f:
                        f.write(content)
        except Exception as e:
            print(f"Error processing {object.key}: {str(e)}")
            # Add dummy image with error key when processing fails
            #processed_batch.append((dummy_image, f"ERROR_{object.key}"))
    return processed_batch


    with open('clip_sim.csv', 'w', newline='') as csvfile:
        fieldnames = ['img', 'og', 'qwen2_long', 'qwen25_long','qwen2_short','qwen25_short', 'og_text', 'qwen2_long_text', 'qwen25_long_text', 'qwen2_short_text', 'qwen25_short_text']
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(result)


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

def main():
    model_name = "/home/leask/Desktop/Qwen2-VL-7B-Instruct"
    # model_name = "/data1/models/Qwen2.5-VL-7B-Instruct"
    tmpl_dict = load_all_prompts_tmpl()

    llm = load_model(model_name)


    iterable_dataset = S3IterableDataset.from_prefix(DATASET_URI, region=REGION)
    dataset = IterableWrapper(iterable_dataset)
    #batch_size = 64
    batch_size = 8
    dataloader = DataLoader(
            dataset=dataset,
            batch_size=batch_size,
            shuffle=False,
            drop_last=False,
            num_workers=1,
            collate_fn=img_collate,
        )

    sampling_params = SamplingParams(temperature=0.1,
                                     max_tokens=512,
                                     stop_token_ids=None)


    batch_items = []
    for batch_idx, batch in enumerate(dataloader, start=1):
        print(f"\nBatch {batch_idx}:")
        print(f"Batch size: {len(batch)}")

        images, keys = zip(*batch)  # Unzip the batch into separate lists

        # print(images)

        inputs = build_prompt_input(tmpl_dict, images)

        start_time = time.time()

        outputs = llm.generate(inputs, sampling_params=sampling_params)
        # #transformers
        # outputs = llm.generate(
        #     **inputs,
        #     temperature=0.6,
        #     max_new_tokens=300,
        #     do_sample=True,
        #     suppress_tokens=None,
        #     use_cache=True,
        #     top_k=None,
        #     top_p=0.9
        # )

        end_time = time.time()
        processing_time = end_time - start_time
        print(f"Batch {batch_idx} {len(images)} images processing time: {processing_time:.2f} seconds")
        print(f"Average time per image: {processing_time/len(images):.2f}")

        for image_idx, o in enumerate(outputs):
           output_text = o.outputs[0].text
           filename = Path(keys[image_idx])
           _, tail = os.path.split(filename.with_suffix('.qwen25.yaml'))
           temp_filename = os.path.join(TEMP_DIR, tail)
           long, short = extract_captions(output_text)
           with open(temp_filename, 'w') as yamlf:
               yaml.dump({"long":long, "short":short}, yamlf, width=float("inf"))

        if batch_idx >= 45*8:  # Only show first 3 batches
            break

def extract_captions(text):
    long_match = re.search(r'^.*caption\.long:\s*(.*?)\s*$', text, re.MULTILINE)
    short_match = re.search(r'^.*caption\.short:\s*(.*?)\s*$', text, re.MULTILINE)
    long = long_match.group(1).strip('"').strip() if long_match else None
    short = short_match.group(1).strip('"').strip() if short_match else None
    return long, short

def load_all_prompts_tmpl(tmpl_dir = "./prompts"):
    tmpl_dict = {}
    for filename in os.listdir(tmpl_dir):
        if filename.endswith(".txt"):
            filepath = os.path.join(tmpl_dir, filename)
            with open(filepath, "r") as f:
                content = f.read()
                tmpl_dict[filename] = content
    return tmpl_dict

if __name__ == "__main__":
    main()
