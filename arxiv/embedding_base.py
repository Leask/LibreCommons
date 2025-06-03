from __future__ import annotations

"""embedding_base.py
~~~~~~~~~~~~~~~~~~~~
A light‑weight abstraction layer that hides the concrete details of *how* an
embedding is produced.  All back‑ends (Gemma, OpenAI, MiniLM, etc.) **must**
sub‑class :class:`EmbeddingBase` and implement the abstract hooks.  This allows
`arxivapp.py` to interact with *any* embedder via a consistent façade:

    >>> embedder = GemmaEmbedding()
    >>> vec, pt_path = embedder.embed(
    ...     ocr_response,
    ...     saved_images,
    ...     save_dir,
    ...     resized_dir,
    ...     arxiv_id="1234.5678",
    ...     converter_type="mistral",
    ...     use_images=True,
    ...     batch_size=4,
    ... )

This decouples the main application from the underlying model and makes it
trivial to plug in additional back‑ends later.
"""

import logging # Added
import os      # Added
import base64  # Added
import io      # Added
from PIL import Image # Added
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Tuple, Optional, Union # Added Optional and Union
import json
import time
import torch


class EmbeddingBase(ABC):
    """Abstract interface all embedding back‑ends must implement."""

    #: Short lowercase identifier stored in filenames / DB rows (override).
    NAME: str = "abstract"

    # ------------------------------------------------------------------
    # Construction & model initialisation
    # ------------------------------------------------------------------
    def __init__(self, model_id: str | None = None, device: str | None = None) -> None:
        self.model_id = model_id or self.default_model_id()
        self.device = device or "auto"
        self.last_content_list = None  # Track the content list for database storage
        self._load()  # delegate to concrete subclass
        
    def get_model_id_for_content(self, content_type: str) -> str:
        """Return the model ID to use for the given content type.
        This base implementation just returns the default model ID.
        Specialized embedders can override this to return different model IDs
        for different content types (e.g., text vs image)."""
        return self.model_id

    # ------------------------------------------------------------------
    # Abstract hooks (must be implemented)
    # ------------------------------------------------------------------
    @classmethod
    @abstractmethod
    def default_model_id(cls) -> str:
        """Return the default HuggingFace model ID (or similar identifier)."""

    @abstractmethod
    def _load(self) -> None:
        """Create heavy model / processor objects and keep them as attributes."""

    @abstractmethod
    def prepare_content(
        self,
        ocr_response: Any,
        saved_images: Dict[str, str],
        save_dir: str,
        # resized_dir removed - embedder implementation handles if needed
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """Convert raw OCR output + image paths into a model‑specific list of
        content dictionaries.  Concrete back‑ends decide what this list looks
        like (Gemma follows the LLM‑Vision chat template format, others might
        simply concatenate text, etc.)."""

    @abstractmethod
    def _get_embedding(
        self,
        content_list: List[Dict[str, Any]],
        **kwargs,
    ) -> torch.Tensor:
        """Run the model forward pass and return a **1‑D** torch tensor."""

    # ------------------------------------------------------------------
    # Public convenience façade – override only if you need special logic
    # ------------------------------------------------------------------
    def embed(
        self,
        ocr_response: Any,
        saved_images: Dict[str, str],
        save_dir: str,
        *,
        arxiv_id: str,
        converter_type: str,
        chunker_type: str = "sentence",
        sentence_chunker_on_gpu: bool = False,
        keep_artifacts: bool = True, # Added
        **kwargs,
    ) -> Tuple[Optional[Union[torch.Tensor, List[torch.Tensor]]], Optional[Union[str, List[str]]]]:
        """
        High-level one-stop shop for preparing content, generating embeddings,
        and saving artifacts.
        """
        # 1. Model-specific content preparation
        content_list = self.prepare_content(
            ocr_response,
            saved_images,
            save_dir,
            **kwargs, # Pass all other kwargs like use_images, max_image_size, etc.
        )

        # 2. Apply chunking to the content list if needed
        try:
            from chunk_utils import maybe_chunk_content # Local import to avoid circularity at module level
            content_list = maybe_chunk_content(
                content_list,
                chunker_type,
                use_sentence_chunker_on_cpu=not sentence_chunker_on_gpu,
                chunk_size=kwargs.get('chunk_size', 2048) # Use provided or default chunk_size
            )
        except ImportError as e:
            logging.warning(f"Warning: Could not apply chunking: {e}")
            
        self.last_content_list = content_list # Store for DB operations

        # 3. HTML Visualization and Console Map (if keeping artifacts)
        if keep_artifacts:
            model_specific_info_html = "" # Subclasses can override a method to provide this
            if hasattr(self, 'get_model_specific_html_info'):
                model_specific_info_html = self.get_model_specific_html_info()
            
            create_content_structure_html(content_list, save_dir, self.NAME, model_specific_info_html)
            print_content_map(content_list, save_dir, self.NAME)

        # 4. Forward pass to get embedding(s)
        try:
            embeddings = self._get_embedding(content_list, **kwargs)
            if embeddings is None: # Explicit check if _get_embedding failed
                 logging.error(f"Failed to generate embeddings for {arxiv_id} with {self.NAME}.")
                 return None, None
        except Exception as e:
            logging.exception(f"Error during _get_embedding for {arxiv_id} with {self.NAME}: {e}")
            return None, None

        # 5. Persist to disk (if keeping artifacts)
        saved_embedding_paths = []
        
        # Determine mode based on actual content after preparation and chunking
        actual_has_images = any(item.get("type") == "image" for item in content_list)
        mode = "with_images" if actual_has_images else "text_only"

        base_parts = ["embedding", arxiv_id, converter_type if converter_type else "unknown", self.NAME, mode]

        if keep_artifacts:
            if isinstance(embeddings, list): # Multiple embeddings (e.g., per chunk)
                for idx, emb_tensor in enumerate(embeddings):
                    fname = "_".join(base_parts + [f"chunk{idx}"]) + ".pt"
                    pt_path = Path(save_dir) / fname
                    torch.save(emb_tensor, pt_path)
                    saved_embedding_paths.append(str(pt_path))
                logging.info(f"Saved {len(embeddings)} embedding chunks to {save_dir}")
                final_pt_path_or_list = saved_embedding_paths
            elif isinstance(embeddings, torch.Tensor): # Single embedding tensor
                fname = "_".join(base_parts) + ".pt"
                pt_path = Path(save_dir) / fname
                torch.save(embeddings, pt_path)
                saved_embedding_paths.append(str(pt_path))
                logging.info(f"Saved single embedding to {pt_path}")
                final_pt_path_or_list = str(pt_path)
            else:
                logging.error(f"Unexpected embedding type from _get_embedding: {type(embeddings)}")
                return embeddings, None # Return raw embeddings if type is unexpected

            # Metadata
            meta = {
                "arxiv_id": arxiv_id,
                "converter": converter_type,
                "embedder_name": self.NAME,
                "model_id": self.model_id, # Main model_id
                "text_model_id": self.get_model_id_for_content("text"), # Specific model for text
                "image_model_id": self.get_model_id_for_content("image"),# Specific model for image
                "mode": mode,
                "content_items": len(content_list),
                "chunks": len(embeddings) if isinstance(embeddings, list) else 1,
                "embedding_dim": embeddings[0].shape[0] if isinstance(embeddings, list) and embeddings else (embeddings.shape[0] if isinstance(embeddings, torch.Tensor) else 0),
                "includes_images": actual_has_images,
                "requested_images": kwargs.get('use_images', True),
                "batch_size": kwargs.get('batch_size'),
                "max_image_size": kwargs.get('max_image_size'),
                "max_pixels": kwargs.get('max_pixels'), # For Snowflake/SigLIP
                "total_images_in_content": sum(1 for item in content_list if item["type"] == "image"),
                "timestamp": int(time.time()),
            }
            meta_path = Path(save_dir) / ("_".join(base_parts) + "_meta.json")
            with open(meta_path, "w", encoding="utf-8") as fh:
                json.dump(meta, fh, indent=2)
            logging.info(f"Embedding metadata saved to {meta_path}")
        else: # Not keeping artifacts
            final_pt_path_or_list = None
            if isinstance(embeddings, list):
                final_pt_path_or_list = None # No paths if not saved
            elif isinstance(embeddings, torch.Tensor):
                final_pt_path_or_list = None # No path if not saved


        return embeddings, final_pt_path_or_list


# Helper functions for artifact generation, moved from specific embedders

def print_content_map(content_list: List[Dict[str, Any]], save_dir: str, embedder_name: str):
    """Print a summary map of the content being passed to an embedder."""
    text_blocks = sum(1 for item in content_list if item["type"] == "text")
    text_chars = sum(len(item["text"]) for item in content_list if item["type"] == "text")
    images = sum(1 for item in content_list if item["type"] == "image")
    
    logging.info(f"\n=== CONTENT MAP FOR {embedder_name.upper()} EMBEDDING (AFTER CHUNKING) ===")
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
                img_path = item.get("image_path", "")
                if not img_path:
                    logging.warning(f"{'IMAGE':<10} {'NO PATH':<15} {item.get('id', 'Unknown ID')}")
                    continue

                img = Image.open(img_path)
                size_kb = os.path.getsize(img_path) / 1024
                img_name = os.path.basename(img_path)
                
                # Get original size if possible (assuming save_dir is the artifact root)
                orig_path = os.path.join(save_dir, img_name) # This might need adjustment if save_dir isn't the root
                orig_size_str = ""
                if os.path.exists(orig_path) and orig_path != img_path: # Check if it's a resized version
                    try:
                        orig_img = Image.open(orig_path)
                        orig_size_str = f" [resized from {orig_img.width}x{orig_img.height}]"
                        orig_img.close()
                    except Exception: # nosec
                        pass # Ignore if original image can't be opened
                
                logging.info(f"{'IMAGE':<10} {img.width}x{img.height:<10} {img_name} ({size_kb:.1f} KB){orig_size_str}")
                img.close()
            except FileNotFoundError:
                logging.warning(f"{'IMAGE':<10} {'NOT FOUND':<15} {item.get('image_path', 'No path provided')}")
            except Exception as e:
                logging.warning(f"{'IMAGE':<10} {'ERROR':<15} {os.path.basename(item.get('image_path', 'Unknown'))} - {str(e)}")
    
    logging.info("-" * 75)
    logging.info(f"SUMMARY: {text_blocks} text blocks ({text_chars:,} chars), {images} images")
    logging.info(f"Total content items: {len(content_list)}")
    logging.info("=" * 75 + "\n")


def create_content_structure_html(content_list: List[Dict[str, Any]], save_dir: str, embedder_name: str, model_info_html: str = ""):
    """Create a human-viewable HTML representation of the content structure.
    
    Args:
        content_list: The list of content items.
        save_dir: Directory to save the HTML file.
        embedder_name: Name of the embedder (e.g., "gemma3", "snowflake_siglip2").
        model_info_html: Optional HTML string detailing model specifics for the header.
    """
    html_path = os.path.join(save_dir, f"{embedder_name}_input_structure.html")
    
    html_head = f"""<!DOCTYPE html>
    <html>
    <head>
        <title>{embedder_name.upper()} Input Content Structure</title>
        <style>
            body {{ font-family: Arial, sans-serif; line-height: 1.6; max-width: 1200px; margin: 0 auto; padding: 20px; color: #333; }}
            h1 {{ color: #2c3e50; border-bottom: 2px solid #eee; padding-bottom: 10px; }}
            .content-item {{ margin-bottom: 30px; border: 1px solid #ddd; border-radius: 5px; overflow: hidden; }}
            .item-header {{ background-color: #f8f9fa; padding: 10px 15px; border-bottom: 1px solid #ddd; font-weight: bold; display: flex; justify-content: space-between; }}
            .item-body {{ padding: 15px; }}
            .text-content {{ white-space: pre-wrap; font-family: monospace; background-color: #f7f7f9; border: 1px solid #e1e1e8; padding: 15px; border-radius: 4px; overflow-x: auto; }}
            .image-content {{ text-align: center; }}
            .image-content img {{ max-width: 100%; max-height: 600px; border: 1px solid #eee; }}
            .metadata {{ color: #666; font-size: 0.9em; margin-top: 10px; }}
            .sequence-number {{ background-color: #2c3e50; color: white; border-radius: 50%; width: 25px; height: 25px; display: inline-flex; align-items: center; justify-content: center; margin-right: 10px; }}
            .item-type {{ color: #2c3e50; }}
            .summary {{ background-color: #f8f9fa; border: 1px solid #ddd; border-radius: 5px; padding: 15px; margin-bottom: 30px; }}
            .model-specific-info {{ background-color: #e9ecef; border-left: 4px solid #007bff; padding: 10px 15px; margin-bottom: 20px; }}
        </style>
    </head>
    <body>
        <h1>{embedder_name.upper()} Input Content Structure</h1>
    """
    
    text_count = sum(1 for item in content_list if item["type"] == "text")
    text_chars = sum(len(item["text"]) for item in content_list if item["type"] == "text")
    image_count = sum(1 for item in content_list if item["type"] == "image")
    
    summary_html = f"""
        <div class="summary">
            <h2>Content Summary</h2>
            <p>This document shows the content structure being sent to {embedder_name.upper()} for embedding generation.</p>
            <ul>
                <li><strong>Total content items:</strong> {len(content_list)}</li>
                <li><strong>Text blocks:</strong> {text_count} (total {text_chars:,} characters)</li>
                <li><strong>Images:</strong> {image_count}</li>
            </ul>
            <p><em>Items are shown in the exact sequence they are sent to the model.</em></p>
        </div>
    """
    
    items_html = ""
    for i, item in enumerate(content_list):
        item_type_display = item.get("type", "unknown").upper()
        item_header_details = ""
        item_body_html = ""

        if item["type"] == "text":
            text_content = item["text"]
            text_len = len(text_content)
            escaped_text = text_content.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            item_header_details = f"{text_len:,} characters"
            item_body_html = f'<div class="text-content">{escaped_text}</div>'
        elif item["type"] == "image":
            try:
                img_path = item.get("image_path", "")
                if not img_path or not os.path.exists(img_path):
                    raise FileNotFoundError(f"Image path not found or invalid: {img_path}")
                
                width, height = Image.open(img_path).size
                original_id = item.get("id", "Unknown")
                
                buffered = io.BytesIO()
                Image.open(img_path).save(buffered, format="PNG") # Save as PNG for broad compatibility
                img_str = base64.b64encode(buffered.getvalue()).decode()
                data_uri = f"data:image/png;base64,{img_str}"
                
                item_header_details = f"{width}x{height} pixels"
                item_body_html = f"""
                    <div class="image-content">
                        <img src="{data_uri}" alt="Image {i+1} ({original_id})">
                        <div class="metadata">Original image ID: {original_id}</div>
                    </div>
                """
            except Exception as e:
                item_header_details = "Error"
                item_body_html = f'<div class="text-content">Error processing image {item.get("id", "Unknown")}: {str(e)}</div>'
        
        items_html += f"""
        <div class="content-item">
            <div class="item-header">
                <div><span class="sequence-number">{i+1}</span><span class="item-type">{item_type_display}</span></div>
                <div>{item_header_details}</div>
            </div>
            <div class="item-body">{item_body_html}</div>
        </div>
        """
    
    html_footer = "</body></html>"
    full_html = html_head + model_info_html + summary_html + items_html + html_footer
    
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(full_html)
    logging.info(f"Created {embedder_name} input structure visualization at {html_path}")
