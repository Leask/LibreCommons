import logging
import os
import io
import json
import torch
import base64
import math
from PIL import Image
from chunk_utils import maybe_chunk_content
from embedding_base import EmbeddingBase

try:
    from sentence_transformers import SentenceTransformer
    from transformers import AutoModel, AutoProcessor
except ImportError:
    logging.warning("Unable to import SentenceTransformer or AutoModel. Snowflake/SigLIP embedding will not be available.")
    pass

class SnowflakeSigLIP2Embedding(EmbeddingBase):
    """Concrete EmbeddingBase back-end that uses Snowflake for text and SigLIP2 for images."""
    NAME = "snowflake_siglip2"
    
    def __init__(self, model=None, processor=None, 
                 text_model_id=None, image_model_id=None, 
                 device=None, chunk_size=2048):
        # Keep any pre-loaded objects the caller hands us
        self.text_model = model  # Snowflake model for text
        self.image_model = None  # SigLIP2 model for images
        self.processor = processor  # SigLIP2 processor
        self.chunk_size = chunk_size
        self.last_content_list = None  # Store the last processed content list for database storage

        # Set up model IDs with defaults if not provided
        self.text_model_id = text_model_id or self.default_text_model_id()
        self.image_model_id = image_model_id or self.default_image_model_id()
        
        # Combined model ID for database storage
        self.model_id = f"text:{self.text_model_id},img:{self.image_model_id}"
        
        super().__init__(model_id=self.model_id, device=device)
    
    @classmethod
    def default_model_id(cls) -> str:
        """Return the default model ID for compatibility with base class."""
        return f"text:{cls.default_text_model_id()},img:{cls.default_image_model_id()}"
    
    @classmethod
    def default_text_model_id(cls) -> str:
        """Return the default Snowflake text model ID."""
        return "Snowflake/snowflake-arctic-embed-m-v2.0"
    
    @classmethod
    def default_image_model_id(cls) -> str:
        """Return the default SigLIP2 image model ID."""
        return "google/siglip2-so400m-patch16-naflex"
        
    def get_model_id_for_content(self, content_type: str) -> str:
        """Return the appropriate model ID based on content type."""
        if content_type == "text":
            return self.text_model_id
        elif content_type == "image":
            return self.image_model_id
        return self.model_id  # Fallback to combined ID
    
    def _load(self) -> None:
        """Load the Snowflake and SigLIP2 models."""
        logging.info(f"Loading Snowflake text model from {self.text_model_id}...")
        
        # Try to clear CUDA cache before loading models
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        
        # Load Snowflake model if not provided
        if self.text_model is None:
            if torch.cuda.is_available():
                self.text_model = SentenceTransformer(self.text_model_id, trust_remote_code=True, device="cuda")
                logging.info(f"Loaded Snowflake text model on CUDA: {self.text_model_id}")
            else:
                self.text_model = SentenceTransformer(self.text_model_id, trust_remote_code=True)
                logging.info(f"Loaded Snowflake text model on CPU: {self.text_model_id}")
            logging.info(f"Loaded Snowflake text model: {self.text_model_id}")
        
        # Load SigLIP2 model
        logging.info(f"Loading SigLIP2 image model from {self.image_model_id}...")
        self.image_model = AutoModel.from_pretrained(
            self.image_model_id,
            device_map="auto",
            torch_dtype=torch.bfloat16  # Use bfloat16 to save memory
        ).eval()
        
        # Load SigLIP2 processor if not provided
        if self.processor is None:
            self.processor = AutoProcessor.from_pretrained(self.image_model_id)
            logging.info(f"Loaded SigLIP2 processor: {self.image_model_id}")
    
    def prepare_content(
        self,
        ocr_response,
        saved_images,
        save_dir,
        **kwargs
    ) -> list:
        """Prepare content list from OCR response and images.
        This override checks if the main embed() method already prepared the raw content.
        """
        if hasattr(self, '_current_raw_content_list') and self._current_raw_content_list is not None:
            # This assumes that if _current_raw_content_list exists, it's the correct one
            # for the current operation, prepared by the main embed() method.
            logging.debug("SnowflakeSigLIP2Embedding.prepare_content: Reusing raw content list from embed() method.")
            return self._current_raw_content_list

        # Fallback to normal preparation if not called from within our own embed() flow
        # or if _current_raw_content_list is not set.
        logging.debug("SnowflakeSigLIP2Embedding.prepare_content: Performing full raw content preparation.")
        return prepare_content_for_embedding(
            ocr_response,
            saved_images,
            save_dir,
            use_images=kwargs.get('use_images', True),
            max_pixels=kwargs.get('max_pixels', 512*512),
            max_image_size=kwargs.get('max_image_size', None),
            max_images=kwargs.get('max_images', None)
        )
    
    def _get_embedding(self, content_list, **kwargs):
        """Get embeddings for content using appropriate model for each type."""
        # Store the content list for potential use in database storage
        self.last_content_list = content_list
        
        return get_embedding(
            content_list,
            self.text_model,
            self.image_model,
            self.processor,
            batch_size=kwargs.get("batch_size", 4),
            max_pixels=kwargs.get("max_pixels", 512*512),
            max_image_size=kwargs.get("max_image_size", None),
        )
    
    def embed(
        self,
        ocr_response,
        saved_images: dict,
        save_dir: str,
        *,
        arxiv_id: str,
        converter_type: str,
        use_images: bool = True,
        batch_size: int = 4,
        max_image_size: int = None,
        max_pixels: int = 512*512,
        max_images: int | None = None,
        chunker_type: str = "sentence",
        sentence_chunker_on_gpu: bool = False,
        chunk_size: int | None = None,
        keep_artifacts: bool = True, # Add keep_artifacts flag
    ) -> tuple:
        """Custom implementation of embed method for combined model approach."""
        # Use instance chunk_size if not provided in method call
        chunk_size = chunk_size or self.chunk_size
        logging.info(f"Using chunk size of {chunk_size} characters for {self.NAME} embedder")
        
        # 1) Prepare raw content
        # Store the raw content list on self so prepare_content override can reuse it
        # This ensures prepare_content_for_embedding (and its logs) runs only once.
        self._current_raw_content_list = prepare_content_for_embedding(
            ocr_response,
            saved_images,
            save_dir,
            use_images=use_images,
            max_pixels=max_pixels,
            max_image_size=max_image_size,
            max_images=max_images,
        )
        # self._current_raw_content_list now holds the raw content.
        # We will let the base class (EmbeddingBase) handle the chunking.
        # Set self.last_content_list to None to ensure EmbeddingBase.embed performs chunking.
        self.last_content_list = None

        # Call the base class's embed method. It will:
        # 1. Call self.prepare_content() (our override, which returns _current_raw_content_list).
        # 2. Call maybe_chunk_content() on that raw list.
        # 3. Set self.last_content_list to the now-chunked list.
        # 4. Proceed with _get_embedding_with_progress(self.last_content_list, ...).
        # 5. If keep_artifacts is True, it might call its own print_content_map.
        result = super().embed(
            ocr_response=ocr_response, # Pass necessary args for base class's prepare_content
            saved_images=saved_images, # Pass necessary args for base class's prepare_content
            save_dir=save_dir,
            arxiv_id=arxiv_id,
            converter_type=converter_type,
            chunker_type=chunker_type, # Passed for base class logic if any
            sentence_chunker_on_gpu=sentence_chunker_on_gpu, # Passed for base class logic
            keep_artifacts=keep_artifacts, # Crucial for base class's artifact generation
            # Pass Snowflake/SigLIP-specific or other relevant kwargs
            use_images=use_images,
            batch_size=batch_size,
            max_image_size=max_image_size,
            max_pixels=max_pixels,
            max_images=max_images,
            chunk_size=chunk_size # Pass chunk_size used
        )

        # After super().embed() has run, self.last_content_list should be populated by the base class
        # with the chunked content. We always call our specific print_content_map here
        # to ensure the user sees the detailed output for Snowflake/SigLIP2.
        if self.last_content_list:
            print_content_map(self.last_content_list, save_dir)
        else:
            logging.warning("self.last_content_list not set after super().embed(), cannot print content map from SnowflakeSigLIP2Embedding.")
        
        # Clean up the temporary attribute
        if hasattr(self, '_current_raw_content_list'):
            del self._current_raw_content_list
            
        return result
        
    def get_model_specific_html_info(self) -> str:
        """Provides HTML snippet for model details for Snowflake/SigLIP2."""
        return f"""
        <div class="model-specific-info">
            <h3>Model Configuration</h3>
            <p><strong>Text Model:</strong> <span class="text-model">{self.text_model_id}</span></p>
            <p><strong>Image Model:</strong> <span class="image-model">{self.image_model_id}</span></p>
            <p><em>This hybrid approach uses specialized models for each content type.</em></p>
        </div>
        """

def get_patch_count(W, H, patch_size=16):
    """Calculate the number of patches for given dimensions."""
    return math.ceil(W / patch_size) * math.ceil(H / patch_size)

def resize_for_patches(W, H, max_patches=1024, patch_size=16):
    """Resize dimensions to satisfy the patch count constraint while preserving aspect ratio."""
    if get_patch_count(W, H, patch_size) <= max_patches:
        return W, H  # No need to resize

    # Binary search for the largest s in [0,1] such that get_patch_count(floor(s*W), floor(s*H)) <= max_patches
    low = 0
    high = 1.0
    best_W = 0
    best_H = 0
    for _ in range(30):  # 30 iterations for precision
        mid = (low + high) / 2
        W_mid = max(1, math.floor(mid * W))
        H_mid = max(1, math.floor(mid * H))
        patches = get_patch_count(W_mid, H_mid, patch_size)
        if patches <= max_patches:
            best_W = W_mid
            best_H = H_mid
            low = mid
        else:
            high = mid
    return best_W, best_H

def prepare_content_for_embedding(
    ocr_response,
    saved_images,
    save_dir,
    use_images=True,
    max_pixels=512 * 512,
    max_image_size=None,
    max_images=None,
):
    """Convert OCR response + images into a unified content_list."""

    from PIL import Image
    # ————————————————————— TEXT ————————————————————— #
    content_list: list[dict] = []
    logging.info("=== prepare_content_for_embedding ===")
    logging.info(f"  use_images={use_images}  images={len(saved_images) if saved_images else 0}")

    # --- NORMALISE OCR RESPONSE ------------------------------------------
    if hasattr(ocr_response, "pages"):  # classic Mineru & Mistral
        markdown_pages = [
            (p.page_num, getattr(p, "markdown", "").strip())
            for p in ocr_response.pages
        ]
    elif hasattr(ocr_response, "markdown"):  # new Mineru SimpleNamespace
        markdown_pages = [(1, ocr_response.markdown.strip())]
    elif hasattr(ocr_response, "text"):      # very old helpers
        markdown_pages = [(1, getattr(ocr_response, "text").strip())]
    else:
        logging.warning("WARNING: Unrecognised OCR response shape – no text will be embedded")
        markdown_pages = []

    # --- ADD TEXT CHUNKS --------------------------------------------------
    for pg_num, markdown in markdown_pages:
        if markdown:
            logging.debug(f"  text: page {pg_num}  len={len(markdown)}")
            content_list.append({"type": "text", "text": markdown})
        else:
            logging.debug(f"  page {pg_num}: empty markdown")

    # ————————————————————— IMAGES ————————————————————— #
    if use_images and saved_images:
        logging.info(f"  processing {len(saved_images)} images")
        image_count = 0
        for img_id, img_filename in saved_images.items():
            if max_images is not None and image_count >= max_images:
                logging.info(f"  reached max_images={max_images}")
                break

            img_path = os.path.join(save_dir, img_filename)
            if not os.path.isfile(img_path):
                logging.warning(f"  missing file: {img_path}")
                continue

            try:
                img = Image.open(img_path)
                orig_w, orig_h = img.size
                # ---------- resize to patch grid ----------
                new_w, new_h = resize_for_patches(orig_w, orig_h)
                if (new_w, new_h) != (orig_w, orig_h):
                    img = img.resize((new_w, new_h), Image.LANCZOS)
                    img.save(img_path)              # overwrite in place
                patches = get_patch_count(new_w, new_h)
                logging.debug(f"  img {img_filename}: {orig_w}x{orig_h} → {new_w}x{new_h}  patches={patches}")

                content_list.append({
                    "type": "image",
                    "image_path": img_path,
                    "id": img_id,
                })
                image_count += 1
            except Exception as e:
                logging.error(f"  ERROR reading {img_filename}: {e}")
    else:
        logging.info("  image processing skipped")

    txt = sum(1 for c in content_list if c["type"] == "text")
    img = sum(1 for c in content_list if c["type"] == "image")
    logging.info(f"  summary: {txt} text • {img} image")
    return content_list

def get_embedding(content_list, text_model, image_model, image_processor, **kwargs):
    """
    Generate embeddings for content items using the appropriate model for each type.
    
    Args:
        content_list: List of content items (text or images)
        text_model: Snowflake model for text embedding
        image_model: SigLIP2 model for image embedding
        image_processor: SigLIP2 processor for preparing images
        **kwargs: Additional keyword arguments including:
            - max_image_size: Maximum image dimension (for compatibility)
            - max_pixels: Maximum total pixel count (preferred for SigLIP2)
            - batch_size: Batch size for processing
    
    Returns:
        list: List of embeddings for each content item
    """
    all_embeddings = []
    
    logging.info("=== Starting get_embedding with Snowflake (text) and SigLIP2 (images) ===")
    logging.info(f"Processing {len(content_list)} content items")
    
    # Collect all text items for batch processing with Snowflake
    text_items = []
    text_indices = []
    
    # First pass: identify text items for batch processing
    for idx, item in enumerate(content_list):
        if item['type'] == 'text':
            text_items.append(item['text'])
            text_indices.append(idx)
    
    # Process text items in batch if there are any
    if text_items:
        logging.info(f"Batch processing {len(text_items)} text items with Snowflake")
        try:
            device = "cuda" if torch.cuda.is_available() else "cpu"
            text_embeddings = text_model.encode(text_items, device=device)
            
            # Add text embeddings to the result list at their original positions
            for i, orig_idx in enumerate(text_indices):
                # Create a placeholder in the result list if needed
                while len(all_embeddings) <= orig_idx:
                    all_embeddings.append(None)
                
                # Convert numpy array to torch tensor for consistency
                embedding = torch.tensor(text_embeddings[i])
                all_embeddings[orig_idx] = embedding
                logging.debug(f"Successfully generated text embedding for item {orig_idx}")
        except Exception as e:
            logging.error(f"Error batch processing text with Snowflake: {str(e)}")
    
    # Process each image item with SigLIP2
    for idx, item in enumerate(content_list):
        if item['type'] == 'image':
            logging.debug(f"Processing image item {idx}")
            try:
                # Load the image
                image = Image.open(item['image_path'])
                
                # Process the image with SigLIP2
                inputs = image_processor(images=[image], return_tensors="pt").to(image_model.device)
                
                # Generate embedding
                with torch.no_grad():
                    embedding = image_model.get_image_features(**inputs)
                
                # Add to embeddings list
                # Create a placeholder in the result list if needed
                while len(all_embeddings) <= idx:
                    all_embeddings.append(None)
                    
                all_embeddings[idx] = embedding.squeeze(0).cpu()
                logging.debug(f"Successfully generated image embedding for item {idx}")
                
                # Clean up to manage memory
                del inputs, embedding
                # Consider calling gc.collect() and torch.cuda.empty_cache() once after the loop 
                # if memory issues are observed, rather than after every image.
                # import gc
                # gc.collect()
                # if torch.cuda.is_available():
                #     torch.cuda.empty_cache()
            except Exception as e:
                logging.error(f"Error processing image {idx}: {str(e)}")
    
    # Verify all items have embeddings
    for idx, embedding in enumerate(all_embeddings):
        if embedding is None:
            logging.warning(f"WARNING: No embedding generated for item {idx} ({content_list[idx]['type']})")
    
    # Filter out any None values (should not happen if everything worked correctly)
    all_embeddings = [e for e in all_embeddings if e is not None]
    
    if not all_embeddings:
        raise ValueError("Failed to generate any embeddings.")
    
    logging.info(f"Summary: Generated {len(all_embeddings)} embeddings")
    logging.info("=== Finished get_embedding ===")
    return all_embeddings

def print_content_map(content_list, save_dir):
    """Print a summary map of the content being embedded."""
    text_blocks = sum(1 for item in content_list if item["type"] == "text")
    text_chars = sum(len(item["text"]) for item in content_list if item["type"] == "text")
    images = sum(1 for item in content_list if item["type"] == "image")
    
    logging.info("\n=== CONTENT MAP FOR SNOWFLAKE/SIGLIP2 EMBEDDING (AFTER CHUNKING) ===")
    logging.info(f"{'TYPE':<10} {'SIZE':<15} {'CONTENT/DETAILS':<50}")
    logging.info("-" * 75)
    
    for item in content_list:
        if item["type"] == "text":
            preview = item["text"][:50].replace("\n", " ")
            if len(item["text"]) > 50:
                preview += "..."
            logging.info(f"{'TEXT':<10} {len(item['text'])} chars      {preview}")
        elif item["type"] == "image":
            try:
                img = Image.open(item["image_path"])
                size_kb = os.path.getsize(item["image_path"]) / 1024
                img_name = os.path.basename(item["image_path"])
                
                # Get original size if possible
                orig_path = os.path.join(save_dir, img_name)
                orig_size = ""
                if os.path.exists(orig_path) and orig_path != item["image_path"]:
                    orig_img = Image.open(orig_path)
                    orig_size = f" [resized from {orig_img.width}x{orig_img.height}]"
                    orig_img.close()
                
                logging.info(f"{'IMAGE':<10} {img.width}x{img.height:<10} {img_name} ({size_kb:.1f} KB){orig_size}")
                img.close()
            except Exception as e:
                logging.warning(f"{'IMAGE':<10} {'ERROR':<15} {os.path.basename(item['image_path'])} - {str(e)}")
    
    logging.info("-" * 75)
    logging.info(f"SUMMARY: {text_blocks} text blocks ({text_chars:,} chars), {images} images")
    logging.info(f"Total content items: {len(content_list)}")
    logging.info("=" * 75 + "\n")

def create_content_structure_html(content_list, save_dir, text_model_id=None, image_model_id=None):
    """Create a human-viewable HTML representation of the content structure used for embedding.
    
    This function is called after chunking to show the final content structure
    with details about which model is used for each content type.
    """
    html_path = os.path.join(save_dir, "snowflake_siglip2_input_structure.html")
    
    html_head = """<!DOCTYPE html>
    <html>
    <head>
        <title>Snowflake/SigLIP2 Input Content Structure</title>
        <style>
            body {{
                font-family: Arial, sans-serif;
                line-height: 1.6;
                max-width: 1200px;
                margin: 0 auto;
                padding: 20px;
                color: #333;
            }}
            h1 {{
                color: #2c3e50;
                border-bottom: 2px solid #eee;
                padding-bottom: 10px;
            }}
            .content-item {{
                margin-bottom: 30px;
                border: 1px solid #ddd;
                border-radius: 5px;
                overflow: hidden;
            }}
            .item-header {{
                background-color: #f8f9fa;
                padding: 10px 15px;
                border-bottom: 1px solid #ddd;
                font-weight: bold;
                display: flex;
                justify-content: space-between;
            }}
            .item-body {{
                padding: 15px;
            }}
            .text-content {{
                white-space: pre-wrap;
                font-family: monospace;
                background-color: #f7f7f9;
                border: 1px solid #e1e1e8;
                padding: 15px;
                border-radius: 4px;
                overflow-x: auto;
            }}
            .image-content {{
                text-align: center;
            }}
            .image-content img {{
                max-width: 100%;
                max-height: 600px;
                border: 1px solid #eee;
            }}
            .metadata {{
                color: #666;
                font-size: 0.9em;
                margin-top: 10px;
            }}
            .sequence-number {{
                background-color: #2c3e50;
                color: white;
                border-radius: 50%;
                width: 25px;
                height: 25px;
                display: inline-flex;
                align-items: center;
                justify-content: center;
                margin-right: 10px;
            }}
            .item-type {{
                color: #2c3e50;
            }}
            .summary {{
                background-color: #f8f9fa;
                border: 1px solid #ddd;
                border-radius: 5px;
                padding: 15px;
                margin-bottom: 30px;
            }}
            .model-info {{
                background-color: #e1f5fe;
                border-left: 4px solid #03a9f4;
                padding: 10px 15px;
                margin-bottom: 20px;
            }}
            .text-model {{
                color: #0d47a1;
            }}
            .image-model {{
                color: #1b5e20;
            }}
            .model-badge {{
                display: inline-block;
                padding: 3px 8px;
                border-radius: 4px;
                font-size: 0.8em;
                margin-left: 10px;
            }}
            .text-badge {{
                background-color: #e3f2fd;
                color: #0d47a1;
                border: 1px solid #bbdefb;
            }}
            .image-badge {{
                background-color: #e8f5e9;
                color: #1b5e20;
                border: 1px solid #c8e6c9;
            }}
        </style>
    </head>
    <body>
        <h1>Snowflake/SigLIP2 Input Content Structure</h1>
    """
    
    # Use default model IDs if not provided
    if not text_model_id:
        text_model_id = "Snowflake/snowflake-arctic-embed-m-v2.0"
    if not image_model_id:
        image_model_id = "google/siglip2-so400m-patch16-naflex"
    
    # Start with model information
    model_info = f"""
        <div class="model-info">
            <h3>Model Configuration</h3>
            <p><strong>Text Model:</strong> <span class="text-model">{text_model_id}</span></p>
            <p><strong>Image Model:</strong> <span class="image-model">{image_model_id}</span></p>
            <p><em>This hybrid approach uses specialized models for each content type.</em></p>
        </div>
    """
    
    # Add summary information
    text_count = sum(1 for item in content_list if item["type"] == "text")
    text_chars = sum(len(item["text"]) for item in content_list if item["type"] == "text")
    image_count = sum(1 for item in content_list if item["type"] == "image")
    
    summary = f"""
        <div class="summary">
            <h2>Content Summary</h2>
            <p>This document shows the content structure being used for embedding generation.</p>
            <ul>
                <li><strong>Total content items:</strong> {len(content_list)}</li>
                <li><strong>Text blocks:</strong> {text_count} (total {text_chars:,} characters)</li>
                <li><strong>Images:</strong> {image_count}</li>
            </ul>
            <p><em>Text items are processed with Snowflake, images with SigLIP2.</em></p>
        </div>
    """
    
    # Process each content item
    items_html = ""
    for i, item in enumerate(content_list):
        if item["type"] == "text":
            # Handle text items
            text_content = item["text"]
            text_len = len(text_content)
            
            # Escape HTML entities
            text_content = text_content.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            
            items_html += f"""
        <div class="content-item">
            <div class="item-header">
                <div>
                    <span class="sequence-number">{i+1}</span>
                    <span class="item-type">TEXT</span>
                    <span class="model-badge text-badge">Snowflake</span>
                </div>
                <div>{text_len:,} characters</div>
            </div>
            <div class="item-body">
                <div class="text-content">{text_content}</div>
            </div>
        </div>
            """
        elif item["type"] == "image":
            # Handle image items
            try:
                image = item["image_path"]
                width, height = Image.open(image).size
                original_id = item.get("id", "Unknown")
                patch_count = get_patch_count(width, height)
                
                # Convert image to base64 for embedding in HTML
                buffered = io.BytesIO()
                Image.open(image).save(buffered, format="PNG")
                img_str = base64.b64encode(buffered.getvalue()).decode()
                data_uri = f"data:image/png;base64,{img_str}"
                
                items_html += f"""
        <div class="content-item">
            <div class="item-header">
                <div>
                    <span class="sequence-number">{i+1}</span>
                    <span class="item-type">IMAGE</span>
                    <span class="model-badge image-badge">SigLIP2</span>
                </div>
                <div>{width}x{height} pixels ({patch_count} patches)</div>
            </div>
            <div class="item-body">
                <div class="image-content">
                    <img src="{data_uri}" alt="Image {i+1}">
                    <div class="metadata">Original image ID: {original_id}</div>
                </div>
            </div>
        </div>
                """
            except Exception as e:
                items_html += f"""
        <div class="content-item">
            <div class="item-header">
                <div>
                    <span class="sequence-number">{i+1}</span>
                    <span class="item-type">IMAGE</span>
                    <span class="model-badge image-badge">SigLIP2</span>
                </div>
                <div>Error</div>
            </div>
            <div class="item-body">
                <div class="text-content">Error processing image: {str(e)}</div>
            </div>
        </div>
                """
    
    # Combine all HTML parts
    html_footer = """
    </body>
    </html>
    """
    
    full_html = html_head + model_info + summary + items_html + html_footer
    
    # Write the complete HTML to file
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(full_html)
    
    logging.info(f"Created Snowflake/SigLIP2 input structure visualization at {html_path}")

# The generate_and_save_embedding function is removed as its logic is now in EmbeddingBase.embed
# The create_content_structure_html and print_content_map functions are also removed as they are in EmbeddingBase
