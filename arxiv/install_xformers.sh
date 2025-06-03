pip install wheel
# Install xformers from source for compatibility with PyTorch nightly
# Set TORCH_CUDA_ARCH_LIST if running and building on different GPU types
pip install ninja
pip install -v -U git+https://github.com/facebookresearch/xformers.git@main#egg=xformers
