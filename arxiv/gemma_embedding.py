import os, io, json, torch, base64, gc
import logging
from PIL import Image
from chunk_utils import maybe_chunk_content

try:
    from transformers import AutoProcessor, Gemma3ForConditionalGeneration
except ImportError:
    # Not failing here allows the code to run if mistral is not available
    logging.warning("Unable to import Gemma3ForConditionalGeneration. Gemma 3 inference will not be available in this run.")
    pass

# 🔝  after imports
from embedding_base import EmbeddingBase

class GemmaEmbedding(EmbeddingBase):
    """Concrete EmbeddingBase back‑end for Google Gemma‑3 4B‑IT."""
    NAME = "gemma3"

    def __init__(self, model=None, processor=None,
                 model_id: str | None = None, device: str | None = None,
                 chunk_size: int = 40000):
        # keep any pre‑loaded objects the caller hands us
        self.model = model
        self.processor = processor
        self.chunk_size = chunk_size
        self.last_content_list = None  # Store the last processed content list for database storage
        super().__init__(model_id=model_id, device=device)

    # ------------------------------------------------------------------ #
    # EmbeddingBase mandatory hooks
    # ------------------------------------------------------------------ #
    @classmethod
    def default_model_id(cls) -> str:
        return "google/gemma-3-4b-it"
        
    def get_model_id_for_content(self, content_type: str) -> str:
        """Return the model ID for any content type.
        Gemma 3 uses the same model for all content types."""
        return self.model_id

    def _load(self) -> None:
        # re‑use your existing helper
        self.model, self.processor = load_gemma_model(self.model_id)

    # just forward to the helpers you already had
    def prepare_content(self, ocr_response, saved_images, save_dir, **kwargs):
        # resized_dir is handled within prepare_content_for_gemma
        return prepare_content_for_gemma(
            ocr_response, saved_images, save_dir, **kwargs
        )

    def _get_embedding(self, content_list, **kwargs):
        # Store the content list for potential use in database storage
        self.last_content_list = content_list
        
        return get_embedding(
            content_list,
            self.processor,
            self.model,
            batch_size=kwargs.get("batch_size", 4),
            max_image_size=kwargs.get("max_image_size", 256),
        )
        
    def _generate_embedding_with_content(self, content_list, arxiv_id, save_dir, **kwargs):
        """Helper for embed_only mode that accepts a pre-prepared content list.
        
        This allows us to save the content information for database storage.
        """
        # Store the content list for potential use in database storage
        self.last_content_list = content_list
        
        # Generate embeddings
        embs = get_embedding(
            content_list,
            self.processor,
            self.model,
            batch_size=kwargs.get("batch_size", 4),
            max_image_size=kwargs.get("max_image_size", 256)
        )
        # This method is now primarily for the _get_embedding hook.
        # Saving logic is handled by the base class's embed method.
        return embs # Return the raw embeddings

    # optional fast‑path that keeps your rich HTML / meta saving logic

    def embed(
        self,
        ocr_response,
        saved_images: dict,
        save_dir: str,
        # resized_dir removed - handled internally by prepare_content_for_gemma
        *,
        arxiv_id: str,
        converter_type: str,
        use_images: bool = True,
        batch_size: int = 4,
        max_image_size: int = 256,
        max_images: int | None = None,
        chunker_type: str = "sentence",
        sentence_chunker_on_gpu: bool = False,
        chunk_size: int | None = None,
        keep_artifacts: bool = True, # Add keep_artifacts flag
    ) -> tuple:
        # Use instance chunk_size if not provided in method call
        chunk_size = chunk_size or self.chunk_size
        logging.info(f"Using chunk size of {chunk_size} characters for {self.NAME} embedder")
        
        # 1) Prepare raw content (resized_dir created inside if needed)
        content_list = prepare_content_for_gemma(
            ocr_response,
            saved_images,
            save_dir,
            # resized_dir removed
            use_images=use_images,
            max_image_size=max_image_size,
            max_images=max_images,
        )

        # 2) **Chunk** with configurable size
        content_list = maybe_chunk_content(
            content_list,
            chunker_type,
            use_sentence_chunker_on_cpu=not sentence_chunker_on_gpu,
            chunk_size=chunk_size
        )
        
        # Store the content list for database operations
        self.last_content_list = content_list # Ensure it's set before calling super

        # Call the base class's embed method which now handles artifact generation
        return super().embed(
            ocr_response=ocr_response,
            saved_images=saved_images,
            save_dir=save_dir,
            arxiv_id=arxiv_id,
            converter_type=converter_type,
            chunker_type=chunker_type,
            sentence_chunker_on_gpu=sentence_chunker_on_gpu,
            keep_artifacts=keep_artifacts,
            # Pass Gemma-specific or other relevant kwargs from the original call
            use_images=use_images,
            batch_size=batch_size,
            max_image_size=max_image_size,
            max_images=max_images,
            chunk_size=chunk_size
        )

def prepare_content_for_gemma(ocr_response, saved_images, save_dir,
                              use_images=True, max_image_size=256, max_images=None):
    content_list = []
    resized_dir = None # Initialize resized_dir path
    resized_dir_created = False
    logging.info("=== Starting prepare_content_for_gemma ===")
    logging.info(f"Configuration: use_images={use_images}, saved_images_count={len(saved_images) if saved_images else 0}, "
          f"max_image_size={max_image_size}, max_images={max_images}")
    
    # Process text content
    logging.info("Processing OCR text content...")
    for page in ocr_response.pages:
        markdown = page.markdown
        if markdown and markdown.strip():
            logging.debug(f"Page {page.page_num}: Adding text content ({len(markdown)} characters)")
            content_list.append({"type": "text", "text": markdown})
        else:
            logging.debug(f"Page {page.page_num}: No valid text content found")
    
    # Process image content
    if use_images and saved_images:
        logging.info(f"Processing images: Found {len(saved_images)} images")
        image_count = 0
        
        for img_id, img_filename in saved_images.items():
            if max_images is not None and image_count >= max_images:
                logging.info(f"Limit reached: Processed {max_images} images, skipping remaining")
                break

            img_path = os.path.join(save_dir, img_filename)
            logging.debug(f"Handling image: {img_filename} (ID: {img_id})")

            if not os.path.exists(img_path):
                logging.error(f"Error: Image file {img_path} not found")
                continue
                
            try:
                img = Image.open(img_path)
                orig_width, orig_height = img.size
                logging.debug(f"Original size: {orig_width}x{orig_height}")
                resized_path = img_path # Default to original path
                if orig_width > max_image_size or orig_height > max_image_size:
                    # Define and create resized_dir only when needed
                    if not resized_dir_created:
                        resized_dir = os.path.join(save_dir, "resized_for_gemma")
                        os.makedirs(resized_dir, exist_ok=True)
                        resized_dir_created = True
                        logging.info(f"Created directory for resized images: {resized_dir}")

                    if orig_width > orig_height:
                        new_width = min(orig_width, max_image_size)
                        new_height = int(orig_height * (new_width / orig_width))
                    else:
                        new_height = min(orig_height, max_image_size)
                        new_width = int(orig_width * (new_height / orig_height))
                    img = img.resize((new_width, new_height), Image.LANCZOS)
                    logging.debug(f"Resized to: {new_width}x{new_height}")

                    resized_path = os.path.join(resized_dir, img_filename)
                    img.save(resized_path)
                else:
                    # If no resize needed, still copy to resized_dir if it was created for consistency?
                    # Or just use the original path? Let's use original path if no resize.
                    logging.debug("Image within size limits, using original path.")
                    resized_path = img_path # Use original path

                content_list.append({
                    "type": "image",
                    # Use the potentially resized path
                    "image_path": resized_path,
                    "id": img_id
                })
                image_count += 1
                logging.debug(f"Image added: {img_filename} (Path: {resized_path})")
            except Exception as e:
                logging.error(f"Error processing image {img_id}: {str(e)}")
    else:
        logging.info("Image processing skipped: " + 
              ("Text-only mode enabled" if not use_images else "No images provided"))
    
    text_count = sum(1 for item in content_list if item['type'] == 'text')
    image_count = sum(1 for item in content_list if item['type'] == 'image')
    logging.info(f"Summary: Prepared {len(content_list)} items ({text_count} text, {image_count} images)")
    logging.info("=== Finished prepare_content_for_gemma ===")
    return content_list

def create_content_structure_html(content_list, save_dir):
    """Create a human-viewable HTML representation of the content structure passed to Gemma 3.
    
    This function is called after chunking to show the final content structure.
    """
    html_path = os.path.join(save_dir, "gemma_input_structure.html")
    
    html_head = """<!DOCTYPE html>
    <html>
    <head>
        <title>Gemma 3 Input Content Structure</title>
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
        </style>
    </head>
    <body>
        <h1>Gemma 3 Input Content Structure</h1>
    """
    
    # Start with summary
    text_count = sum(1 for item in content_list if item["type"] == "text")
    text_chars = sum(len(item["text"]) for item in content_list if item["type"] == "text")
    image_count = sum(1 for item in content_list if item["type"] == "image")
    
    summary = f"""
        <div class="summary">
            <h2>Content Summary</h2>
            <p>This document shows the exact content structure being sent to Gemma 3 for embedding generation.</p>
            <ul>
                <li><strong>Total content items:</strong> {len(content_list)}</li>
                <li><strong>Text blocks:</strong> {text_count} (total {text_chars:,} characters)</li>
                <li><strong>Images:</strong> {image_count}</li>
            </ul>
            <p><em>Items are shown in the exact sequence they are sent to the model.</em></p>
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
                </div>
                <div>{width}x{height} pixels</div>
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
    
    full_html = html_head + summary + items_html + html_footer
    
    # Write the complete HTML to file
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(full_html)
    
    logging.info(f"Created Gemma 3 input structure visualization at {html_path}")

# This function is now effectively the core of _get_embedding for Gemma
def get_embedding(content_list, processor, model, max_image_size=256, **kwargs):
    """
    Generate embeddings for a list of content items (text or images).
    
    Args:
        content_list (list): List of content items, each with a 'type' and content data.
        processor: Preprocessor for formatting inputs (e.g., chat template).
        model: Model to generate embeddings.
        max_image_size (int, optional): Maximum image dimension. Defaults to 256.
        **kwargs: Additional keyword arguments (e.g., batch_size), ignored if unused.
    
    Returns:
        list: List of embeddings for each content item.
    """
    all_embeddings = []
    
    logging.info("=== Starting get_embedding ===")
    logging.info(f"Processing {len(content_list)} content items individually")
    
    for idx, item in enumerate(content_list):
        logging.debug(f"Processing item {idx + 1}/{len(content_list)}: {item['type']}")
        
        try:
            # Prepare the content as a message for the processor
            message = {"role": "user", "content": [item]}
            inputs = processor.apply_chat_template(
                [message],
                add_generation_prompt=False,
                tokenize=True,
                return_dict=True,
                return_tensors="pt"
            ).to(model.device, dtype=torch.bfloat16)
            
            # Generate embedding
            with torch.no_grad():
                outputs = model(**inputs, output_hidden_states=True)
            
            hidden_state = outputs.hidden_states[-1]
            embedding = hidden_state.mean(dim=1).squeeze(0).cpu()
            all_embeddings.append(embedding)
            logging.debug(f"Successfully generated embedding for item {idx + 1}")
            
            # Clean up to manage memory
            del outputs, hidden_state, inputs
            import gc
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                
        except Exception as e:
            logging.error(f"Error processing item {idx + 1}: {str(e)}")
    
    if not all_embeddings:
        raise ValueError("Failed to generate any embeddings.")
    
    logging.info(f"Summary: Generated {len(all_embeddings)} embeddings")
    logging.info("=== Finished get_embedding ===")
    return all_embeddings

def load_gemma_model(model_id="google/gemma-3-4b-it"):
    """Load the Gemma 3 model and processor."""
    logging.info(f"Loading Gemma 3 model from {model_id}...")
    
    # Try to clear CUDA cache before loading model
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
        
    # Set PyTorch memory allocation to be more aggressive
    os.environ['PYTORCH_CUDA_ALLOC_CONF'] = 'expandable_segments:True'
    
    model = Gemma3ForConditionalGeneration.from_pretrained(
        model_id, 
        device_map="auto",
        torch_dtype=torch.bfloat16  # Use bfloat16 to save memory
    ).eval()
    processor = AutoProcessor.from_pretrained(model_id)
    
    return model, processor

def print_content_map(content_list, save_dir):
    """Print a summary map of the content being passed to Gemma."""
    text_blocks = sum(1 for item in content_list if item["type"] == "text")
    text_chars = sum(len(item["text"]) for item in content_list if item["type"] == "text")
    images = sum(1 for item in content_list if item["type"] == "image")
    
    logging.info("\n=== CONTENT MAP FOR GEMMA 3 EMBEDDING (AFTER CHUNKING) ===")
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

# The generate_and_save_embedding function is removed as its logic is now in EmbeddingBase.embed
# The create_content_structure_html and print_content_map functions are also removed as they are in EmbeddingBase
