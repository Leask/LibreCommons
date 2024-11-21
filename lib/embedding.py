from pymilvus import MilvusClient
from transformers import AutoModel
import torch

# Define Encoder class to handle text and image embedding generation


class Encoder:

    def __init__(self, model_name: str):

        # Initialize the model (AutoModel from transformers instead of SentenceTransformer)

        self.model = AutoModel.from_pretrained(
            model_name, trust_remote_code=True)

    def encode_text(self, text: list[str]) -> list[float]:

        # Generate embeddings for text only

        with torch.no_grad():

            text_emb = self.model.encode_text(text)

        return text_emb

    def encode_image(self, image_urls: list[str]) -> list[list[float]]:

        # Generate embeddings for images only

        with torch.no_grad():

            image_emb = self.model.encode_image(image_urls)

        return image_emb


# Initialize the encoder with the model jinaai/jina-clip-v1
model_name = "jinaai/jina-clip-v1"

encoder = Encoder(model_name)
