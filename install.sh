pip install -r requirements.txt
# need developing version to run qwen2.5 on vllm
pip install git+https://github.com/huggingface/transformers accelerate
# mac only:
# https://github.com/pytorch/pytorch/issues/77764
# pip install --upgrade --pre torch torchvision torchaudio --index-url https://download.pytorch.org/whl/nightly/cpu
