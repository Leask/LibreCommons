pip install -r requirements.txt
# need developing version to run qwen2.5 on vllm
pip install git+https://github.com/huggingface/transformers accelerate
pip install --upgrade --pre torch torchvision torchaudio --index-url https://download.pytorch.org/whl/nightly/cpu
