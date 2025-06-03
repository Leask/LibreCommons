# chunk_utils.py

import logging
import os, glob
import torch
from chunker_base import TextChunker
from sentence_chunker import SentenceChunker
from typing import List, Dict, Any

# Persistent singletons
_GLOBAL_SENTENCE_CHUNKER_CPU = None
_GLOBAL_SENTENCE_CHUNKER_GPU = None

def initialize_sentence_chunker(force: bool = False, use_cpu: bool = False):
    """Move SentenceChunker init here so no circular imports."""
    global _GLOBAL_SENTENCE_CHUNKER_CPU, _GLOBAL_SENTENCE_CHUNKER_GPU
    
    # Check if CUDA is available
    cuda_available = torch.cuda.is_available()
    if cuda_available and not use_cpu:
        logging.info("CUDA is available - initializing GPU sentence chunker")
        if _GLOBAL_SENTENCE_CHUNKER_GPU is None or force:
            _GLOBAL_SENTENCE_CHUNKER_GPU = SentenceChunker(
                model_cache_dir=os.path.join("models"),
                nltk_data_dir=os.path.join("nltk_data"),
                use_gpu=True
            )
            _GLOBAL_SENTENCE_CHUNKER_GPU._ensure_initialized()
            if hasattr(_GLOBAL_SENTENCE_CHUNKER_GPU.model, 'device'):
                logging.info(f"SentenceChunker initialized with model on device: {_GLOBAL_SENTENCE_CHUNKER_GPU.model.device}")
        return _GLOBAL_SENTENCE_CHUNKER_GPU
    else:
        if use_cpu:
            logging.info("Using CPU sentence chunker as requested")
        elif not cuda_available:
            logging.info("CUDA not available - falling back to CPU sentence chunker")
            
        if _GLOBAL_SENTENCE_CHUNKER_CPU is None or force:
            _GLOBAL_SENTENCE_CHUNKER_CPU = SentenceChunker(
                model_cache_dir=os.path.join("models"),
                nltk_data_dir=os.path.join("nltk_data"),
                use_gpu=False
            )
            _GLOBAL_SENTENCE_CHUNKER_CPU._ensure_initialized()
        return _GLOBAL_SENTENCE_CHUNKER_CPU


def maybe_chunk_content(
    content_list: List[Dict[str, Any]],
    chunker_type: str,
    use_sentence_chunker_on_cpu: bool = True,
    chunk_size: int = 2048  # Default chunk size
) -> List[Dict[str, Any]]:
    """
    Chunk content into smaller pieces based on the specified chunker type and size.
    
    Args:
        content_list: List of content items (text or images).
        chunker_type: Type of chunking ("sentence" or paragraph-based).
        use_sentence_chunker_on_cpu: Whether to use CPU for sentence chunking.
        chunk_size: Maximum characters per chunk (default: 2048).
    
    Returns:
        List of chunked content items.
    """
    if not content_list:
        return content_list

    logging.info(f"Using chunk size of {chunk_size} characters for {chunker_type} chunker")

    if chunker_type == "sentence":
        # Initialize sentence chunker (assuming this function exists)
        sc = initialize_sentence_chunker(use_cpu=use_sentence_chunker_on_cpu)
        new = []
        for item in content_list:
            if item["type"] == "text":
                text = item["text"]
                # Chunk text into sentences with specified size
                chunks = sc.chunk(text, size=chunk_size, overlap=1)
                logging.debug(f"SentenceChunker: Split text block of {len(text)} chars into {len(chunks)} chunks")
                for c in chunks:
                    new.append({"type": "text", "text": c})
            else:
                new.append(item)  # Pass through non-text items (e.g., images)
        return new
    else:
        # Paragraph-level chunking
        logging.info(f"Using paragraph chunker with chunk size {chunk_size}")
        new = []
        for item in content_list:
            if item["type"] == "text" and len(item["text"]) > chunk_size:
                text = item["text"]
                paras = text.split("\n\n")
                chunks, cur = [], ""
                for p in paras:
                    if len(cur) + len(p) + 2 < chunk_size:  # +2 for "\n\n"
                        cur += p + "\n\n"
                    else:
                        chunks.append(cur.strip())
                        cur = p + "\n\n"
                if cur:
                    chunks.append(cur.strip())
                logging.debug(f"Paragraph chunker: Split text block of {len(text)} chars into {len(chunks)} chunks")
                for c in chunks:
                    new.append({"type": "text", "text": c})
            else:
                new.append(item)  # Pass through small text or non-text items
        return new
