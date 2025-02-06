from lib.utilitas import reshape_image
from PIL import Image
from transformers import AutoModel
import time
import torch

MODEL_NAME = 'jinaai/jina-clip-v1'
BATCH_SIZE = 100
MAX_SIZE = 384
MAX_IMAGE_SIZE = (MAX_SIZE, MAX_SIZE)
DIMENSION = 768

encoder = None


class Encoder:
    def __init__(self, model_name: str, q4=False):
        # Initialize the model (AutoModel from transformers instead of SentenceTransformer)
        if torch.backends.mps.is_available():
            device = 'mps'
        elif torch.cuda.is_available():
            device = 'cuda'
        else:
            device = 'cpu'
        self.model = (AutoModel.from_pretrained(
            model_name, trust_remote_code=True, load_in_4bit=True,
        ) if q4 else AutoModel.from_pretrained(
            model_name, trust_remote_code=True, torch_dtype=torch.float16
        )).to(device).eval()
        print(f"Loaded model `{model_name}`' to {device}.")
        self.model = torch.compile(self.model, mode='max-autotune')

    def encode_text(self, text: list[str]) -> list[float]:
        # Generate embeddings for text only
        with torch.no_grad():
            text_emb = self.model.encode_text(text)
        return text_emb

    def encode_image(self, image_urls: list[str], batch_size=BATCH_SIZE) -> list[list[float]]:
        # Generate embeddings for images only
        with torch.no_grad():
            image_emb = self.model.encode_image(
                image_urls, batch_size=batch_size)
        return image_emb


def prepare_image(img):
    return Image.fromarray(reshape_image(img, size=MAX_IMAGE_SIZE, fit=False))


def init():
    global encoder
    encoder = Encoder(MODEL_NAME)


def encode(imgs):
    global encoder
    if not encoder:
        init()
    start_time = time.time()
    images = [prepare_image(img) for img in imgs]
    image_embeddings = encoder.encode_image(images, batch_size=BATCH_SIZE)
    end_time = time.time()
    c, t = len(images), end_time - start_time
    r = t / c if c != 0 else 0
    print(f'Encoded {c} images in {t:.2f} seconds, {r:.2f} sec/img.')
    return image_embeddings


__all__ = [
    'init',
    'BATCH_SIZE',
    'DIMENSION',
    'encode',
]
