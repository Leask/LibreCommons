"""Sentence-based text chunker with embedding support."""

import logging
from sentence_transformers import SentenceTransformer
import os
import nltk
from nltk.tokenize import PunktSentenceTokenizer
import re
import torch
from typing import List, Optional

from chunker_base import TextChunker

class SentenceChunker(TextChunker):
    """Text chunker that splits documents into chunks based on sentence boundaries.
    
    Uses NLTK for sentence tokenization and SentenceTransformer for embeddings.
    """
    
    MODEL = 'Alibaba-NLP/gte-Qwen2-1.5B-instruct'
    
    def __init__(self, model_name: str = None, max_seq_length: int = 8192, 
                 model_cache_dir: str = None, nltk_data_dir: str = None,
                 use_gpu: bool = True):
        """Initialize the sentence chunker.
        
        Args:
            model_name: Name of the SentenceTransformer model to use (default: gte-Qwen2-1.5B-instruct)
            max_seq_length: Maximum sequence length for the model
            model_cache_dir: Custom directory to store model files (default: user cache)
            nltk_data_dir: Custom directory to store NLTK data (default: user home)
            use_gpu: Whether to use GPU for model inference (if available)
        """
        self.model_name = model_name or self.MODEL
        self.max_seq_length = max_seq_length
        self.model_cache_dir = model_cache_dir or os.path.join(os.path.dirname(__file__), "models")
        self.nltk_data_dir = nltk_data_dir or os.path.join(os.path.dirname(__file__), "nltk_data")
        self.use_gpu = use_gpu
        self.model = None
        self.nltk_ready = False
        
    def _ensure_initialized(self):
        """Ensure NLTK and the model are initialized and loaded to device."""
        # Create directories if they don't exist
        os.makedirs(self.nltk_data_dir, exist_ok=True)
        os.makedirs(self.model_cache_dir, exist_ok=True)
        
        # Set environment variables to control cache locations
        original_hf_home = os.environ.get('HF_HOME')
        original_transformers_cache = os.environ.get('TRANSFORMERS_CACHE')
        original_hf_modules_cache = os.environ.get('HF_MODULES_CACHE')
        
        try:
            # Override HuggingFace cache directories with our project-specific ones
            os.environ['HF_HOME'] = self.model_cache_dir
            os.environ['TRANSFORMERS_CACHE'] = os.path.join(self.model_cache_dir, 'transformers')
            os.environ['HF_MODULES_CACHE'] = os.path.join(self.model_cache_dir, 'modules')
            
            # Create all needed subdirectories
            os.makedirs(os.environ['TRANSFORMERS_CACHE'], exist_ok=True)
            os.makedirs(os.environ['HF_MODULES_CACHE'], exist_ok=True)
            
            if not self.nltk_ready:
                logging.info(f"Downloading NLTK punkt tokenizer data to {self.nltk_data_dir}...")
                nltk.download('punkt', download_dir=self.nltk_data_dir)
                nltk.data.path.insert(0, self.nltk_data_dir)
                
                # Initialize our own tokenizer
                self.tokenizer = PunktSentenceTokenizer()
                
                self.nltk_ready = True
                logging.info("NLTK data downloaded successfully")
            
            if self.model is None:
                logging.info(f"Initializing SentenceTransformer model: {self.model_name}")
                logging.info(f"Using model cache directory: {self.model_cache_dir}")
                
                # Determine device based on availability and user preference
                device = "cpu"
                if self.use_gpu and torch.cuda.is_available():
                    device = "cuda"
                    logging.info(f"Using CUDA for SentenceTransformer model")
                else:
                    logging.info(f"Using CPU for SentenceTransformer model")
                
                logging.info(f"SentenceTransformer will use device: {device}")
                
                # Initialize the model and move to device
                self.model = SentenceTransformer(
                    self.model_name, 
                    trust_remote_code=True,
                    cache_folder=self.model_cache_dir,
                    device=device  # Use specified device
                )
                self.model.max_seq_length = self.max_seq_length
                
                # The following line was causing warnings if torch._C._set_per_process_memory_fraction didn't exist.
                # It's an internal attribute and its availability/necessity can vary.
                # if device == "cuda" and hasattr(torch, '_C') and hasattr(torch._C, '_set_per_process_memory_fraction'):
                #     try:
                #         torch._C._set_per_process_memory_fraction(0.8)
                #     except Exception as e_mem_frac:
                #         logging.warning(f"Could not set per_process_memory_fraction: {e_mem_frac}")
                
                logging.info(f"Model initialized with max_seq_length: {self.max_seq_length} on {device}")
                
                # Run a warm-up encoding to ensure all components are loaded
                if device == "cuda":
                    logging.info("Running warm-up encoding to initialize CUDA kernels...")
                    self.model.encode(["Warming up the model"], device="cuda", convert_to_tensor=True)
                    logging.info(f"Warm-up complete on device: {self.model.device}")
                else:
                    logging.info("Skipping warm-up encoding on CPU device")
                
        finally:
            # Restore original environment variables if they existed
            if original_hf_home is not None:
                os.environ['HF_HOME'] = original_hf_home
            elif 'HF_HOME' in os.environ:
                del os.environ['HF_HOME']
                
            if original_transformers_cache is not None:
                os.environ['TRANSFORMERS_CACHE'] = original_transformers_cache
            elif 'TRANSFORMERS_CACHE' in os.environ:
                del os.environ['TRANSFORMERS_CACHE']
                
            if original_hf_modules_cache is not None:
                os.environ['HF_MODULES_CACHE'] = original_hf_modules_cache
            elif 'HF_MODULES_CACHE' in os.environ:
                del os.environ['HF_MODULES_CACHE']
    
    def chunk(self, document: str, size: int = 2048, overlap: int = 1, 
              join: bool = True) -> List[str]:
        """Split document into semantically meaningful chunks based on sentences.
        
        Args:
            document: The text document to split into chunks
            size: Target maximum size for each chunk
            overlap: Number of sentences to overlap between consecutive chunks
            join: Whether to join the chunk fragments into strings
            
        Returns:
            List of text chunks
        """
        self._ensure_initialized()
        chunks, max_len = [], int(size / 3)
        sentences = self.tokenizer.tokenize(document)
        
        for i in range(len(sentences)):
            subs = []
            # Handle long sentences by splitting on whitespace
            if len(sentences[i]) > max_len:
                for word in re.split(r'\s+', sentences[i]):
                    if len(subs) and len(subs[-1]) + 1 + len(word) < max_len:
                        subs[-1] += f' {word}'
                    else:
                        subs.append(word)
            else:
                subs.append(sentences[i])
                
            # Add sentence fragments to chunks
            for j in range(len(subs)):
                if len(chunks) and len(' '.join(chunks[-1])) + len(subs[j]) < size:
                    chunks[-1].append(subs[j])
                else:
                    chunks.append((
                        chunks[-1][-overlap:] if len(chunks) else []
                    ) + [subs[j]])
                    
        return [' '.join(chunk) for chunk in chunks] if join else chunks
    
    def encode(self, chunks: List[str]) -> List[List[float]]:
        """Encode chunks using the SentenceTransformer model.
        
        Args:
            chunks: List of text chunks to encode
            
        Returns:
            List of embeddings as nested lists of floats
        """
        self._ensure_initialized()
        
        show_progress = len(chunks) > 10  # Show progress for large batches
        
        # Use GPU-optimized encoding if available and enabled
        if self.use_gpu and torch.cuda.is_available():
            # First get tensor output on GPU
            device = "cuda"
            embeddings_tensor = self.model.encode(
                chunks,
                device=device,
                convert_to_tensor=True,  # Keep as tensor on GPU initially
                show_progress_bar=show_progress
            )
            
            # Then convert to CPU and list format only at the end
            return embeddings_tensor.cpu().numpy().tolist()
        else:
            # Default behavior for CPU
            device = "cpu"
            return self.model.encode(
                chunks,
                device=device,
                show_progress_bar=show_progress
            ).tolist()
    
    def process(self, document: str, size: int = 2048, overlap: int = 1):
        """Process document into chunks and generate embeddings.
        
        Args:
            document: Text document to process
            size: Target maximum size for each chunk
            overlap: Number of sentences to overlap
            
        Returns:
            List of dictionaries with 'chunk' and 'embedding' keys
        """
        return super().process(document, size, overlap)
