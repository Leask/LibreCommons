# Use an official PyTorch image with CUDA 12.1 and Python 3.11
# Note: Previous tags were not found, using 2.3.1 instead.
FROM pytorch/pytorch:2.3.1-cuda12.1-cudnn8-runtime

# Set the working directory in the container
WORKDIR /app

# Install system dependencies required by requirements.txt (git for transformers, mediainfo)
# Also install build-essential for potential C extensions during pip install
# Install libgl1-mesa-glx and libglib2.0-0 for OpenCV dependencies
RUN apt-get update && \
    apt-get install -y --no-install-recommends git mediainfo build-essential libgl1-mesa-glx libglib2.0-0 && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Copy the requirements file into the container at /app
COPY requirements.txt ./

# Install any needed packages specified in requirements.txt
# Using --no-cache-dir reduces image size
RUN pip install --no-cache-dir -r requirements.txt

# Copy the rest of the application code into the container at /app
# This assumes your Dockerfile is in the root of your project
# and includes run_embedding_image_worker.py, workflows/, lib/, etc.
COPY . .

# Run run_embedding_image_worker.py when the container launches
CMD ["python", "run_embedding_image_worker.py"]
