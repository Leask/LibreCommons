import os
import json
import time
import torch
import logging
import argparse
import socks
import socket
import pg8000
import glob
import tarfile
import shutil
import threading
from typing import Optional
from sqlalchemy import create_engine, func
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from sqlalchemy.engine import URL
from sqlalchemy import create_engine, func, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.engine import URL
import boto3
import platform
import sys
from chunk_utils import initialize_sentence_chunker
from PIL import Image
import glob
import shutil
import tarfile
from pdf_manager import PDFManager
from db_models import Base, TsArxiv, TsProcessingNode, TsArxivEmbedText, TsArxivEmbedImage
from utils import extract_arxiv_id, setup_output_dirs
from app_utils import get_gpu_memory_info, get_node_info, check_database_tables
from s3uploader import BackgroundS3Uploader
import re
from datetime import datetime

# --- Logging Setup ---
LOG_DIR = "logs"
os.makedirs(LOG_DIR, exist_ok=True)
timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
log_filename = os.path.join(LOG_DIR, f"arxivapp_{timestamp}.log")

# Get the root logger
logger = logging.getLogger()
logger.setLevel(logging.INFO) # Set the root logger level

# Create a formatter
formatter = logging.Formatter(
    fmt="%(asctime)s %(levelname)-8s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)

# Create a file handler
file_handler = logging.FileHandler(log_filename, mode='a', encoding='utf-8')
file_handler.setFormatter(formatter)
logger.addHandler(file_handler)

# Create a stream handler for console output
stream_handler = logging.StreamHandler(sys.stdout) # Use sys.stdout for consistency
stream_handler.setFormatter(formatter)
logger.addHandler(stream_handler)

logging.info(f"Logging initialized. Log file: {log_filename}")
# --- End Logging Setup ---

def create_db_engine(db_url_obj: URL, use_socks5: bool, socks_proxy_host: str = "127.0.0.1", socks_proxy_port: int = 1055):
    """
    Creates a SQLAlchemy engine with optional SOCKS5 proxy support.

    Args:
        db_url_obj: The SQLAlchemy URL object for the database.
        use_socks5: Boolean indicating whether to use the SOCKS5 proxy.
        socks_proxy_host: The hostname or IP of the SOCKS5 proxy.
        socks_proxy_port: The port of the SOCKS5 proxy.

    Returns:
        A SQLAlchemy Engine instance.
    """
    if use_socks5:
        logging.info(f"Creating SOCKS5-proxied engine for DB via {socks_proxy_host}:{socks_proxy_port}...")
        # This creator function is specific to pg8000 and SOCKS proxying
        def creator():
            original_socket_module = socket.socket
            socks.set_default_proxy(socks.SOCKS5, socks_proxy_host, socks_proxy_port)
            socket.socket = lambda *args_sock, **kwargs_sock: socks.socksocket(*args_sock, **kwargs_sock) # Patch socket
            try:
                # pg8000.dbapi.connect will now use the patched socket.socket
                return pg8000.dbapi.connect(
                    user=db_url_obj.username,
                    password=db_url_obj.password,
                    host=db_url_obj.host, # This host is resolved through the proxy
                    port=db_url_obj.port,
                    database=db_url_obj.database,
                    timeout=10, # This timeout applies to operations after connection
                )
            finally:
                # Restore original socket behavior
                socket.socket = original_socket_module
                socks.set_default_proxy(None) # Clear default proxy
        engine = create_engine(db_url_obj, creator=creator, future=True)
    else:
        logging.info("Creating direct engine for DB (no SOCKS5 proxy)...")
        engine = create_engine(
            db_url_obj,
            connect_args={"timeout": 10},
            future=True,
        )
    return engine

if platform.system().lower().startswith("win"):
    torch.backends.cuda.enable_flash_sdp(False)
    torch.backends.cuda.enable_mem_efficient_sdp(False)

try:
    from mistral_ocr import MistralOCRConverter
except ImportError:
    pass

try:
    from pypandoc_converter import PypandocPDFConverter
except ImportError:
    pass

try:
    from markitdown_converter import MarkItDownConverter
except ImportError:
    pass

try:
    from mineru_converter import MineruConverter
except ImportError:
    pass

try:
    from jats_converter import JATSConverter
except ImportError:
    pass

try:
    from chunker_base import TextChunker
    from sentence_chunker import SentenceChunker
except ImportError:
    pass

try:
    from gemma_embedding import GemmaEmbedding
except ImportError:
    pass

try:
    from snowflake_siglip2_embedding import SnowflakeSigLIP2Embedding, prepare_content_for_embedding
except ImportError:
    pass

GLOBAL_SENTENCE_CHUNKER_GPU = None
GLOBAL_SENTENCE_CHUNKER_CPU = None

_control_chars = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F]")

def sanitize(text: str) -> str:
    """Remove chars disallowed in PostgreSQL text/varchar columns."""
    return _control_chars.sub("", text)

def get_converter(converter_type, save_dir, persistent_converter=None):
    """Initialize and return the appropriate converter based on type."""
    if converter_type == "mistral":
        if 'MistralOCRConverter' not in globals():
            logging.error("Error: MistralOCRConverter is not available.")
            logging.error("Please ensure the mistralai package is installed: pip install mistralai")
            return None
        
        converter = MistralOCRConverter.load_response(save_dir)
        if not converter:
            try:
                converter = MistralOCRConverter()
            except ValueError as e:
                logging.error(f"Error: {e}")
                return None
    elif converter_type == "pypandoc":
        if 'PypandocPDFConverter' not in globals():
            logging.error("Error: PypandocPDFConverter is not available.")
            logging.error("Please ensure pdf2docx and pypandoc_binary packages are installed: pip install pdf2docx pypandoc_binary")
            return None
            
        converter = PypandocPDFConverter.load_response(save_dir)
        if not converter:
            try:
                converter = PypandocPDFConverter()
            except ImportError as e:
                logging.error(f"Error: {e}")
                logging.error("Please ensure pdf2docx and pypandoc_binary packages are installed: pip install pdf2docx pypandoc_binary")
                return None
    elif converter_type == "markitdown":
        if 'MarkItDownConverter' not in globals():
            logging.error("Error: MarkItDownConverter is not available.")
            logging.error("Please ensure the markitdown package is installed: pip install markitdown")
            return None
            
        converter = MarkItDownConverter.load_response(save_dir)
        if not converter:
            try:
                converter = MarkItDownConverter(enable_plugins=False)
            except ImportError as e:
                logging.error(f"Error: {e}")
                logging.error("Please ensure the markitdown package is installed: pip install markitdown")
                return None
    elif converter_type == "mineru":
        if 'MineruConverter' not in globals():
            logging.error("Error: MineruConverter is not available.")
            logging.error("Please ensure the magic_pdf package is installed from source")
            return None
        
        save_debug_files = getattr(persistent_converter, 'save_debug_files', False) if persistent_converter else False
        
        if persistent_converter is not None and isinstance(persistent_converter, MineruConverter):
            logging.info("Using persistent MineruConverter instance (models remain in VRAM)")
            converter = persistent_converter
            
            if hasattr(converter, 'response'):
                converter.response = None
            if hasattr(converter, 'markdown'):
                converter.markdown = None
            
            saved_converter = MineruConverter.load_response(save_dir)
            if saved_converter:
                logging.info("Found existing Mineru response - will only extract/process, not convert")
                converter.response = saved_converter.response
                converter.markdown = saved_converter.markdown
                
            return converter
            
        try:
            converter = MineruConverter(save_debug_files=save_debug_files)
            logging.info(f"Initialized new MineruConverter with save_debug_files={save_debug_files}")
            
            saved_converter = MineruConverter.load_response(save_dir)
            if saved_converter:
                logging.info("Found existing Mineru response - will only extract/process, not convert")
                converter.response = saved_converter.response
                converter.markdown = saved_converter.markdown
        except ImportError as e:
            logging.error(f"Error: {e}")
            logging.error("Please ensure the magic_pdf package is installed from source")
            return None
    elif converter_type == "jats":
        if 'JATSConverter' not in globals():
            logging.error("Error: JATSConverter is not available.")
            logging.error("Please ensure the jats_converter module is available")
            return None
            
        converter = JATSConverter.load_response(save_dir)
        if not converter:
            try:
                converter = JATSConverter()
            except Exception as e:
                logging.error(f"Error initializing JATSConverter: {e}")
                return None
    else:
        logging.error(f"Error: Unknown converter type: {converter_type}")
        return None
    
    return converter

def process_document(file_path, arxiv_id, converter, save_dir, file_type="pdf"):
    """Process a document (PDF or NXML) to extract text and images."""
    has_existing_response = hasattr(converter, 'response') and converter.response

    if not has_existing_response:
        logging.info(f"Processing {file_type.upper()} with {converter.__class__.__name__}...")
        
        if file_type == "nxml":
            # For JATS/NXML files
            ocr_response = converter.convert(file_path)
            markdown_text = converter.markdown
        else:
            # For PDF files
            ocr_response = converter.convert(file_path)
            markdown_text = converter.markdown
        
        converter.save_response(save_dir)
    else:
        logging.info(f"Using existing {converter.__class__.__name__} response")
        ocr_response = converter.response
        markdown_text = converter.markdown

    logging.info("Extracting and saving images...")
    saved_images = converter.extract_images(save_dir, arxiv_id)
    
    converter_type = converter.__class__.__name__.replace("Converter", "").lower()
    if saved_images:
        logging.info(f"Successfully saved {len(saved_images)} images.")
        
        updated_markdown = converter.get_markdown(saved_images)
        
        logging.info(f"Updated markdown with {len(saved_images)} image references")
    else:
        logging.info("No images were extracted.")
        if not converter.supports_images:
            logging.info(f"This is expected for the {converter_type} converter which doesn't support direct image extraction.")
        updated_markdown = markdown_text
        
    markdown_filename = os.path.join(save_dir, f"markdown_{converter_type}.md")
    with open(markdown_filename, "w", encoding="utf-8") as f:
        f.write(updated_markdown)
    logging.info(f"Markdown saved to {markdown_filename}")
    
    return ocr_response, updated_markdown, saved_images, markdown_filename

def process_arxiv_document(arxiv_id, file_path, config, model=None, processor=None):
    """Process an arXiv document (PDF or NXML) and return embedding, path, content list, and metadata."""
    save_dir = setup_output_dirs(config['hash'], config['output_dir'])
    keep_artifacts = config.get('keep_artifacts', False)
    
    # Determine file type
    file_ext = os.path.splitext(file_path)[1].lower()
    if file_ext == '.nxml':
        file_type = 'nxml'
        # Force converter type to jats for NXML files
        config['converter_type'] = 'jats'
    else:
        file_type = 'pdf'
    
    converter_type = config['converter_type'].lower()
    logging.info(f"Using {converter_type} converter for {file_type.upper()} to markdown")
    
    logging.info("Checking for existing converter response...")
    
    persistent_converter = config.get('persistent_converter')
    converter = get_converter(converter_type, save_dir, persistent_converter)
    if not converter:
        logging.error(f"Failed to initialize converter of type {converter_type}")
        return None, None, None, None, None, None
    
    if converter and hasattr(converter, 'response') and converter.response:
        logging.info(f"Using existing {converter_type} response")
        ocr_response = converter.response
        markdown_text = converter.markdown
        saved_images = converter.extract_images(save_dir, arxiv_id)
        markdown_filename = os.path.join(save_dir, f"markdown_{converter_type}.md")
        with open(markdown_filename, "w", encoding="utf-8") as f:
            f.write(markdown_text)
    else:
        ocr_response, markdown_text, saved_images, markdown_filename = process_document(
            file_path, arxiv_id, converter, save_dir, file_type
        )
    
    if config['skip_embedding']:
        logging.info("Skipping embedding generation as requested")
        return None, None, None, config['source_id'], config['title'], config['url']
    
    config['use_images'] = converter.supports_images and not config.get('text_only', False)
    
    if 'embedder' in config and config['embedder'] is not None:
        embedder = config['embedder']
    else:
        logging.error("Error: No embedder provided in config. Embedder selection should be handled by ArxivManager.")
        return None, None, None, config['source_id'], config['title'], config['url']
        
    embedding, embedding_path = embedder.embed(
        ocr_response,
        saved_images,
        save_dir,
        arxiv_id=config['arxiv_id'],
        converter_type=config['converter_type'],
        use_images=config['use_images'],
        batch_size=config.get('batch_size', 4),
        max_image_size=config['max_image_size'],
        max_images=config.get('max_images', 200),
        chunker_type=config['chunker_type'],
        sentence_chunker_on_gpu=config.get('sentence_chunker_on_gpu', False),
        keep_artifacts=keep_artifacts
    )

    content_list = embedder.last_content_list
    
    logging.info("Processing complete!")
    logging.info(f"- Original file: {file_path}")
    logging.info(f"- Markdown text: {markdown_filename}")
    logging.info(f"- Converter: {converter_type}")
    logging.info(f"- Images: {len(saved_images)} extracted")
    logging.info(f"- Embedding: {'Generated' if embedding is not None else 'Failed to generate'}")
    if embedding is not None:
        logging.info(f"- Embedding path: {embedding_path}")
        logging.info(f"- Number of embeddings: {len(embedding) if isinstance(embedding, list) else 1}")
    
    return embedding, embedding_path, content_list, config['source_id'], config['title'], config['url']

class ArxivManager:
    def __init__(self, db_url=None, socks5=None, processed_ids_file='processed_ids.json', source='url', 
                internal_batch_size=1000, url_throttle_seconds=10, 
                converter_type="mistral", text_only=False, skip_embedding=False,
                max_image_size=256, batch_size=4, max_images=200, chunker_type="sentence",
                output_dir=None, use_s3=False, s3_upload_artifacts: Optional[str] = None, preload_model=True,
                sentence_chunker_on_gpu=False, pdf_only=False, embed_only=False, embedder_type="snowflake_siglip2",
                save_debug_files=False, keep_artifacts=False, category_filter=None, priority_mode=False,
                heartbeat_interval=60):
        self.app_version = "0.9.7"

        self.heartbeat_running = False
        self.heartbeat_thread = None
        self.heartbeat_interval = heartbeat_interval

        if pdf_only and embed_only:
            raise ValueError("pdf_only and embed_only cannot both be True")
            
        if pdf_only:
            skip_embedding = True
            preload_model = False
            logging.info("PDF-only mode: Embedding generation and model loading disabled")
            
        if embed_only:
            preload_model = True
            logging.info("Embed-only mode: Loading embedding model for embedding generation")
            
        if torch.cuda.is_available() and sentence_chunker_on_gpu is None:
            sentence_chunker_on_gpu = True
            logging.info("CUDA available: Defaulting to using GPU for SentenceTransformer")
            
        self.processed_ids_file = processed_ids_file
        self.source = source
        self.internal_batch_size = internal_batch_size
        self.url_throttle_seconds = url_throttle_seconds
        
        self.cache_dir = '.arxivcache'
        os.makedirs(self.cache_dir, exist_ok=True)
        
        self.converter_type = converter_type
        self.text_only = text_only
        self.skip_embedding = skip_embedding
        self.pdf_only = pdf_only
        self.max_image_size = max_image_size
        self.batch_size = batch_size
        self.max_images = max_images
        self.chunker_type = chunker_type
        self.output_dir = output_dir or "artifacts"
        self.sentence_chunker_on_gpu = sentence_chunker_on_gpu
        self.s3_upload_artifacts = s3_upload_artifacts
        self.save_debug_files = save_debug_files
        self.keep_artifacts = keep_artifacts
        self.category_filter = category_filter
        self.priority_mode = priority_mode
        self.use_s3 = use_s3  # Store use_s3 as instance variable
        logging.info(f"Priority mode: {'enabled' if self.priority_mode else 'disabled'}")

        # SOCKS proxy configuration for database connections made by ArxivManager
        self.socks_proxy_host = os.getenv("SOCKS_PROXY_HOST", "127.0.0.1")
        self.socks_proxy_port = int(os.getenv("SOCKS_PROXY_PORT", 1055))
        if "SOCKS_PROXY_HOST" not in os.environ or "SOCKS_PROXY_PORT" not in os.environ:
            logging.info(f"ArxivManager using default SOCKS proxy for DB: {self.socks_proxy_host}:{self.socks_proxy_port}. Override with SOCKS_PROXY_HOST/SOCKS_PROXY_PORT env vars.")

        # Store the general SOCKS5 preference. This will be used by _init_db and _create_s3_client
        # If socks5 is None, it means it wasn't set by CLI, so we check TAILSCALE_AUTHKEY as a fallback for DB proxy.
        # For S3, it will also check S3_USE_SOCKS5 env var.
        self._use_socks5 = socks5
        if self._use_socks5 is None: # If CLI didn't specify, check Tailscale for DB proxy auto-enable
            self._use_socks5 = bool(os.environ.get("TAILSCALE_AUTHKEY"))
            if self._use_socks5:
                logging.info("SOCKS5 proxy for DB auto-enabled due to TAILSCALE_AUTHKEY presence.")
        
        self._init_db(db_url, self._use_socks5) # Pass the resolved SOCKS5 decision for DB
        
        self.sentence_chunker = None
        if chunker_type == "sentence" and not self.skip_embedding and not pdf_only:
            try:
                cuda_available = torch.cuda.is_available()
                use_gpu = cuda_available and (sentence_chunker_on_gpu or sentence_chunker_on_gpu is None)
                
                if use_gpu:
                    self.sentence_chunker = initialize_sentence_chunker(use_cpu=False)
                    logging.info(f"SentenceTransformer model preloaded on CUDA and will remain in memory")
                    if torch.cuda.is_available():
                        device_name = torch.cuda.get_device_name(torch.cuda.current_device())
                        logging.info(f"Using GPU: {device_name}")
                else:
                    self.sentence_chunker = initialize_sentence_chunker(use_cpu=True)
                    logging.info("SentenceTransformer model preloaded on CPU and will remain in memory")
                    if cuda_available:
                        logging.info("CUDA is available but not being used for SentenceTransformer due to configuration")
            except Exception as e:
                logging.warning(f"Warning: Failed to preload SentenceTransformer model: {e}")
        elif pdf_only:
            logging.info("PDF-only mode: Skipping SentenceTransformer model initialization")
        
        self.persistent_converter = None
        if converter_type == "mineru":
            try:
                if 'MineruConverter' in globals():
                    logging.info("Initializing persistent MineruConverter instance...")
                    self.persistent_converter = MineruConverter(save_debug_files=self.save_debug_files)
                    if torch.cuda.is_available():
                        memory_after = get_gpu_memory_info()
                        logging.info("GPU memory after loading MineruConverter:")
                        logging.info(f"  Device: {memory_after['device']}")
                        logging.info(f"  Used: {memory_after['used_memory_gb']} GB")
                        logging.info(f"  Allocated: {memory_after['memory_allocated_gb']} GB")
                        logging.info("MineruConverter models will remain resident in VRAM between documents")
                    logging.info(f"MineruConverter configured with save_debug_files={self.save_debug_files}")
            except Exception as e:
                logging.warning(f"Warning: Failed to initialize persistent MineruConverter: {e}")
                self.persistent_converter = None

        self.model = None
        self.processor = None
        self.embedder_type = embedder_type
        
        self.embedder = None
        if not self.skip_embedding and not pdf_only:
            if embedder_type == "gemma3":
                from gemma_embedding import GemmaEmbedding
                self.embedder = GemmaEmbedding(model=self.model, processor=self.processor)
                logging.info(f"Initialized Gemma 3 embedder with model ID: {self.embedder.model_id}")
            elif embedder_type == "snowflake_siglip2":
                try:
                    from snowflake_siglip2_embedding import SnowflakeSigLIP2Embedding
                    self.embedder = SnowflakeSigLIP2Embedding()
                    logging.info(f"Initialized Snowflake/SigLIP2 embedder with model ID: {self.embedder.model_id}")
                except ImportError as e:
                    logging.error(f"Error loading Snowflake/SigLIP2 embedder: {e}")
                    logging.info("Falling back to Gemma 3 embedder")
                    from gemma_embedding import GemmaEmbedding
                    self.embedder = GemmaEmbedding(model=self.model, processor=self.processor)
            else:
                logging.warning(f"Unknown embedder type: {embedder_type}, falling back to snowflake_siglip2")
                from snowflake_siglip2_embedding import SnowflakeSigLIP2Embedding
                self.embedder = SnowflakeSigLIP2Embedding()
                logging.info(f"Initialized Snowflake/SigLIP2 embedder with model ID: {self.embedder.model_id}")

    def _init_db(self, db_url_obj: Optional[URL], socks5_db_proxy_enabled: bool):
        """Initializes the database engine and session for the ArxivManager."""
        if not db_url_obj:
            self.engine = None
            self.Session = None
            self.using_db = False
            self._use_socks5_for_db = False # Explicitly set if no DB URL
            self.node_id = None
            logging.info("Database URL not provided. Database operations disabled for ArxivManager.")
        else:
            try:
                # ArxivManager uses its own SOCKS proxy host/port configuration (from env vars)
                # The socks5_db_proxy_enabled flag determines if it *should* use them.
                self.engine = create_db_engine(
                    db_url_obj,
                    socks5_db_proxy_enabled,
                    self.socks_proxy_host, # From ArxivManager.__init__
                    self.socks_proxy_port  # From ArxivManager.__init__
                )
                self.Session = sessionmaker(bind=self.engine)
                self.using_db = True
                self._use_socks5_for_db = socks5_db_proxy_enabled # Store the decision
                
                self.node_id = self.get_or_create_node_record()
                logging.info(f"ArxivManager database connection initialized. Using DB: {self.using_db}, SOCKS5 for DB: {self._use_socks5_for_db}")
            except Exception as e:
                logging.exception(f"Failed to initialize database for ArxivManager: {e}")
                self.engine = None
                self.Session = None
                self.using_db = False
                self._use_socks5_for_db = False
                self.node_id = None
        
        # Initialize BackgroundS3Uploader instead of direct S3 client
        self.s3_uploader = None
        if self.use_s3 or self.s3_upload_artifacts:
            required_s3_vars = ['S3_BUCKET', 'S3_ENDPOINT', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY']
            for var in required_s3_vars:
                if var not in os.environ:
                    raise ValueError(f"Environment variable {var} is not set for S3 source")
            
            self.bucket = os.environ['S3_BUCKET']
            
            # Initialize the BackgroundS3Uploader with proper configuration
            self.s3_uploader = BackgroundS3Uploader(
                endpoint_url=os.environ['S3_ENDPOINT'],
                bucket=self.bucket,
                aws_access_key_id=os.environ['AWS_ACCESS_KEY_ID'],
                aws_secret_access_key=os.environ['AWS_SECRET_ACCESS_KEY'],
                num_workers=3,  # Configurable number of worker threads
                max_queue_size=100,  # Configurable queue size
                failure_threshold=3,  # Number of consecutive failures before pausing
                failure_timeout_minutes=5,  # Time to wait before exiting on persistent failure
                upload_timeout_seconds=120  # Timeout for individual uploads
            )
            
        if self.using_db and self.node_id:
            self.start_heartbeat_thread(self.heartbeat_interval)

            # Create S3 client with proxy support if needed
            self._create_s3_client()
        else:
            self.s3_client = None
            self.bucket = None

    def _create_s3_client(self):
        """Create an S3 client with SOCKS5 proxy support if needed."""
        # Determine if SOCKS5 should be used for S3
        use_socks5_for_s3 = bool(os.environ.get("S3_USE_SOCKS5")) or self._use_socks5
        
        # Create standard boto config with generous timeouts
        client_cfg = boto3.session.Config(
            connect_timeout=120,
            read_timeout=120,
            retries={"max_attempts": 3, "mode": "standard"},
            signature_version="s3v4",
            s3={"addressing_style": "path"},
        )
        
        # Create the S3 client
        boto_session = boto3.session.Session()
        self.s3_client = boto_session.client(
            "s3",
            endpoint_url=os.environ['S3_ENDPOINT'],
            aws_access_key_id=os.environ['AWS_ACCESS_KEY_ID'],
            aws_secret_access_key=os.environ['AWS_SECRET_ACCESS_KEY'],
            config=client_cfg,
        )
        
        # Apply SOCKS5 proxy if needed
        if use_socks5_for_s3:
            # Get proxy URL from environment or use default
            proxy_url = os.environ.get("S3_SOCKS5_PROXY", "socks5h://127.0.0.1:1055")
            logging.info(f"S3 client will use SOCKS5 proxy: {proxy_url}")
            
            try:
                # Import required modules for proxy support
                from urllib3.contrib.socks import SOCKSProxyManager
                
                # Create a SOCKS proxy pool manager with connection limits
                _socks_pool = SOCKSProxyManager(
                    proxy_url, 
                    timeout=120,
                    maxsize=5,  # Allow up to 5 connections for in-house S3
                    block=True   # Block when pool is full rather than discarding connections
                )
                
                # Patch the S3 client's HTTP session
                self.s3_client._endpoint.http_session._manager = _socks_pool
                logging.info("Patched S3 client with SOCKSProxyManager (maxsize=5, block=True)")
            except ImportError:
                logging.warning("Warning: urllib3.contrib.socks not available. SOCKS5 proxy for S3 will not work.")
                logging.warning("Try installing urllib3[socks] with: pip install urllib3[socks]")
                
    @staticmethod
    def directory_cleanup_callback(task, success):
        """
        Cleanup callback that deletes the source directory after successful upload.
        
        Args:
            task: The upload task containing information about the upload.
            success: Whether the upload was successful.
        """
        # First, let BackgroundS3Uploader's default_tar_cleanup handle the tar file
        BackgroundS3Uploader.default_tar_cleanup(task, success)
        
        # If upload failed, keep the original directory for potential retry
        if not success:
            logging.warning(f"Upload failed, keeping original directory: {task.get('original_directory_path')}")
            return
        
        # Then, delete the original directory if the upload was successful
        directory_path = task.get('original_directory_path')
        if not directory_path or not os.path.isdir(directory_path):
            logging.warning(f"Cannot delete directory, invalid path: {directory_path}")
            return
        
        try:
            logging.info(f"Removing directory after successful upload: {directory_path}")
            shutil.rmtree(directory_path)
            logging.info(f"Successfully removed directory: {directory_path}")
        except Exception as e:
            logging.error(f"Failed to remove directory {directory_path}: {str(e)}")

    def get_or_create_node_record(self):
        if not self.using_db:
            return None

        node_info = get_node_info()
        identifier = node_info['node_identifier']
        logging.info(f"Registering/Updating node: {identifier}")

        session = self.Session()
        try:
            node = session.query(TsProcessingNode).filter_by(node_identifier=identifier).first()

            if node:
                logging.info(f"Found existing node record (ID: {node.id}). Updating last_seen_at.")
                node.gpu_model = node_info.get('gpu_model')
                node.cpu_info = node_info.get('cpu_info')
                node.os_info = node_info.get('os_info')
                node.python_version = node_info.get('python_version')
                # Reset first_seen_at to mark start of current session
                node.first_seen_at = func.now()
                session.commit()
                return node.id
            else:
                logging.info("Creating new node record.")
                new_node = TsProcessingNode(
                    node_identifier=identifier,
                    hostname=node_info.get('hostname'),
                    gpu_model=node_info.get('gpu_model'),
                    cpu_info=node_info.get('cpu_info'),
                    os_info=node_info.get('os_info'),
                    python_version=node_info.get('python_version'),
                )
                session.add(new_node)
                session.commit()
                logging.info(f"Created new node record with ID: {new_node.id}")
                return new_node.id
        except Exception as e:
            session.rollback()
            logging.error(f"Error getting or creating node record: {e}")
            return None
        finally:
            session.close()

    def _update_record_status(self, new_status: str, record_id: int = None, hash_id: str = None) -> bool:
        if not self.using_db:
            logging.warning("Database not configured, cannot update record status.")
            return False
        if record_id is None and hash_id is None:
            logging.error("Error: Must provide either record_id or hash_id to update status.")
            return False
        if record_id is not None and hash_id is not None:
            logging.warning("Warning: Both record_id and hash_id provided. Using record_id.")
            hash_id = None

        session = self.Session()
        identifier_desc = f"record ID {record_id}" if record_id is not None else f"hash {hash_id}"
        try:
            if record_id is not None:
                logging.info(f"Attempting to update status for {identifier_desc} to '{new_status}'")
                record = session.get(TsArxiv, record_id)
            else:
                logging.info(f"Attempting to update status for {identifier_desc} to '{new_status}'")
                record = session.query(TsArxiv).filter(TsArxiv.hash == hash_id).first()

            if record:
                logging.info(f"Found record {record.paper_id} ({identifier_desc}) with current status: {record.processing_status}")
                allowed_transitions = {
                    'processing': ['embedding', 'converted', 'failed'],
                    'embedding': ['completed', 'failed'],
                }
                current_status = record.processing_status
                if new_status != current_status:
                    record.processing_status = new_status
                    session.commit()
                    logging.info(f"✓ Status for record {record.paper_id} ({identifier_desc}) updated to '{new_status}'.")
                    return True
                else:
                    logging.info(f"Record {record.paper_id} ({identifier_desc}) already has status '{new_status}'. No update needed.")
                    return True
            else:
                logging.warning(f"Warning: Could not find record with {identifier_desc} to update status.")
                return False
        except Exception as db_e:
            session.rollback()
            logging.exception(f"Error updating status for {identifier_desc} to '{new_status}': {db_e}")
            return False
        finally:
            session.close()

    def send_heartbeat(self):
        """Send a heartbeat to update the last_seen_at timestamp for this node."""
        if not self.using_db or not self.node_id:
            return False

        session = self.Session()
        try:
            node = session.query(TsProcessingNode).filter_by(id=self.node_id).first()
            if node:
                # Even though there's a trigger, explicitly update last_seen_at
                node.last_seen_at = func.now()
                session.commit()
                return True
        except Exception as e:
            session.rollback()
            logging.error(f"Error sending heartbeat: {e}")
        finally:
            session.close()
        
        return False

    def start_heartbeat_thread(self, interval_seconds=60):
        """Start a background thread to send periodic heartbeats."""
        if not self.using_db or not self.node_id:
            logging.info("Heartbeat disabled: database not configured or node not registered")
            return
            
        self.heartbeat_running = True
        self.heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop, 
            args=(interval_seconds,),
            daemon=True,
            name="HeartbeatThread"
        )
        self.heartbeat_thread.start()
        logging.info(f"Heartbeat thread started, interval: {interval_seconds} seconds")
        
    def _heartbeat_loop(self, interval_seconds):
        """Background loop that sends heartbeats at regular intervals."""
        logging.info(f"Heartbeat loop started with {interval_seconds} second interval")
        while self.heartbeat_running:
            try:
                self.send_heartbeat()
            except Exception as e:
                logging.error(f"Error in heartbeat loop: {e}")
            time.sleep(interval_seconds)
        logging.info("Heartbeat loop terminated")

    def _save_chunk_embeddings(self, hash_id: str, embeddings: list | torch.Tensor, content_list: list, source_id: int, title: str, url: str) -> bool:
        if not self.using_db:
            logging.warning("Database not configured, cannot save embeddings.")
            return False
        if not self.embedder:
            logging.error("Embedder not initialized, cannot determine model ID for saving embeddings.")
            return False
        if embeddings is None:
            logging.warning("No embeddings provided to save.")
            return False
        if source_id is None:
            logging.error(f"Error: source_id is None for hash {hash_id}")
            return False

        embed_list = embeddings if isinstance(embeddings, list) else [embeddings]

        if not content_list or len(embed_list) != len(content_list):
            logging.error(f"ERROR: Mismatch between embeddings ({len(embed_list)}) and content items ({len(content_list) if content_list else 0}).")
            return False

        logging.info(f"Saving {len(embed_list)} chunk embeddings for hash: {hash_id}")
        session = self.Session()
        try:
            # Clear existing embeddings for this source_id
            logging.info(f"Clearing existing embeddings for source_id: {source_id}")
            session.execute(
                text("DELETE FROM ts_arxiv_embed_text WHERE source_id = :source_id"),
                {"source_id": source_id}
            )
            session.execute(
                text("DELETE FROM ts_arxiv_embed_image WHERE source_id = :source_id"),
                {"source_id": source_id}
            )

            text_count = 0
            image_count = 0

            for idx, (emb, content) in enumerate(zip(embed_list, content_list)):
                content_type = content.get("type", "unknown")
                logging.debug(f"Item {idx}: Processing {content_type} content")

                if content_type == "text":
                    chunk_index = text_count
                    text_count += 1
                    chunk_text = sanitize(content.get("text", ""))
                    preview = chunk_text[:100]
                    orig_size = len(chunk_text)
                    # Convert PyTorch tensor to NumPy array for halfvec
                    vector = emb.cpu().tolist()
                    if len(vector) != 768:
                        logging.warning(f"Warning: Text embedding has unexpected dimension {len(vector)} != 768")
                        continue
                    model_id = self.embedder.get_model_id_for_content(content_type)
                    new_embed = TsArxivEmbedText(
                        source_id=source_id,
                        title=title,
                        url=url,
                        content_type=content_type,
                        chunk_index=chunk_index,
                        chunk_text=chunk_text,
                        vector=vector,
                        model=model_id,
                        app_version=self.app_version,
                        original_size=orig_size,
                        hash=hash_id
                    )
                    session.add(new_embed)
                    logging.debug(f"Item {idx}: Added text embedding (chunk {chunk_index}, version {self.app_version})")
                elif content_type == "image":
                    chunk_index = image_count
                    image_count += 1
                    img_path = content.get("image_path", "")
                    chunk_text = os.path.basename(img_path) if img_path else ""
                    try:
                        if img_path and os.path.exists(img_path):
                            img = Image.open(img_path)
                            orig_size = img.width * img.height
                        else:
                            orig_size = 0
                    except Exception as img_e:
                        orig_size = 0
                        logging.warning(f"Image chunk {chunk_index}: Failed to open image '{img_path}', Size set to 0. Error: {img_e}")
                    # Convert PyTorch tensor to NumPy array for halfvec
                    vector = emb.cpu().tolist()
                    if len(vector) != 1152:
                        logging.warning(f"Warning: Image embedding has unexpected dimension {len(vector)} != 1152")
                        continue
                    model_id = self.embedder.get_model_id_for_content(content_type)
                    new_embed = TsArxivEmbedImage(
                        source_id=source_id,
                        title=title,
                        url=url,
                        content_type=content_type,
                        chunk_index=chunk_index,
                        chunk_text=chunk_text,
                        vector=vector,
                        model=model_id,
                        app_version=self.app_version,
                        original_size=orig_size,
                        hash=hash_id
                    )
                    session.add(new_embed)
                    logging.debug(f"Item {idx}: Added image embedding (chunk {chunk_index}, version {self.app_version})")
                else:
                    logging.warning(f"Item {idx}: Unknown content type '{content_type}', skipping")
                    continue

            session.commit()
            logging.info(f"Database commit successful: {text_count} text, {image_count} image embeddings saved for {hash_id} with app version {self.app_version}")
            return True
        except Exception as e:
            session.rollback()
            logging.exception(f"Database error saving embeddings for {hash_id}: {str(e)} - Rolling back changes")
            return False
        finally:
            session.close()

    def _batched_in_query(self, session, model, field, values):
        from itertools import islice
        _CHUNK = 1_000
        it = iter(values)
        while True:
            batch = list(islice(it, _CHUNK))
            if not batch:
                break
            for (row_id,) in (session.query(model.id).filter(field.in_(batch))):
                yield row_id

    def get_unprocessed_records(self, total_limit=None):
        if not self.using_db:
            logging.warning("Database access disabled, cannot fetch records.")
            return

        submitted_count = 0
        remaining = total_limit if total_limit else float('inf')

        while remaining > 0:
            batch_size = min(self.internal_batch_size, remaining)
            session = self.Session()
            records_to_process = []
            try:
                with session.begin():
                    query = session.query(TsArxiv)\
                        .filter(TsArxiv.processing_status == 'pending')

                    if self.category_filter:
                        logging.info(f"Applying category filter: {self.category_filter}")
                        query = query.filter(TsArxiv.categories_flat.contains([self.category_filter]))

                    if self.priority_mode:
                        logging.info("Applying priority filter: priority < 500")
                        query = query.filter(TsArxiv.priority < 500)

                    query = query.limit(batch_size).with_for_update(skip_locked=True)

                    locked_records = query.all()

                    if not locked_records:
                        logging.info("No more pending records found.")
                        break

                    logging.info(f"Locked {len(locked_records)} records for processing.")
                    current_time = func.now()

                    for record in locked_records:
                        record.processing_status = 'processing'
                        record.processing_started_at = current_time
                        record.processing_node_id = self.node_id
                        logging.info(f"Updating record {record.paper_id} to 'processing'")
                        records_to_process.append(record)
                    logging.info("Committing transaction for batch...")
                logging.info(f"Batch committed: {len(records_to_process)} records updated to 'processing'")

                for record in records_to_process:
                    yield record
                    submitted_count += 1
                    remaining -= 1
                    if remaining <= 0:
                        break

                logging.info(f"Submitted {submitted_count} records so far...")

                if len(locked_records) < batch_size and total_limit is None:
                     logging.info("Submitted fewer records than batch size, likely end of queue or contention.")
                     break

            except Exception as e:
                logging.error(f"Error submitting or updating records: {e}")
                break
            finally:
                session.close()

        logging.info(f"Finished submitting records. Total submitted in this run: {submitted_count}")

    def start_processing(self, batch_size=None):
        # Loop continuously until no more records are found
        while True:
            logging.info(f"\n=== Starting new batch of up to {batch_size} records ===")
            
            # Create a list to store our records
            records_to_process = []
            
            # Get SQLAlchemy record objects and copy the needed attributes
            for db_record in self.get_unprocessed_records(total_limit=batch_size):
                # Create a record copy with just the attributes we need
                class RecordCopy:
                    def __init__(self, original):
                        self.paper_id = original.paper_id
                        self.hash = original.hash
                        self.id = original.id
                        self.title = original.title
                        self.url = original.url
                
                records_to_process.append(RecordCopy(db_record))
            
            # If no records were found in this iteration, we're done
            if not records_to_process:
                logging.info("No more pending records available. Exiting.")
                break
            
            # Create a new PDFManager for each batch
            pdf_manager = PDFManager(
                s3_client=self.s3_client,
                bucket=self.bucket,
                cache_dir=self.cache_dir,
                url_throttle_seconds=self.url_throttle_seconds,
                use_socks5=self._use_socks5,
                max_download_threads=3
            )
            
            # Process all records in this batch
            logging.info(f"Processing batch of {len(records_to_process)} records...")
            pdf_manager.start(records_to_process, self.process_downloaded_record)
            
            logging.info(f"=== Completed batch of {len(records_to_process)} records ===")

    def get_converted_records(self, total_limit=None):
        """Get records that have been converted but not yet embedded."""
        if not self.using_db:
            logging.warning("Database access disabled, cannot fetch converted records.")
            return

        submitted_count = 0
        remaining = total_limit if total_limit else float('inf')

        while remaining > 0:
            batch_size = min(self.internal_batch_size, remaining)
            session = self.Session()
            records_to_process = []
            try:
                with session.begin():
                    query = session.query(TsArxiv)\
                        .filter(TsArxiv.processing_status == 'converted')

                    if self.category_filter:
                        logging.info(f"Applying category filter: {self.category_filter}")
                        query = query.filter(TsArxiv.categories_flat.contains([self.category_filter]))

                    if self.priority_mode:
                        logging.info("Applying priority filter: priority < 500")
                        query = query.filter(TsArxiv.priority < 500)

                    query = query.limit(batch_size).with_for_update(skip_locked=True)

                    locked_records = query.all()

                    if not locked_records:
                        logging.info("No more converted records found.")
                        break

                    logging.info(f"Locked {len(locked_records)} converted records for embedding.")
                    current_time = func.now()

                    for record in locked_records:
                        record.processing_status = 'embedding'
                        record.processing_started_at = current_time
                        record.processing_node_id = self.node_id
                        logging.info(f"Updating record {record.paper_id} to 'embedding'")
                        records_to_process.append(record)
                    logging.info("Committing transaction for batch...")
                logging.info(f"Batch committed: {len(records_to_process)} records updated to 'embedding'")

                for record in records_to_process:
                    yield record
                    submitted_count += 1
                    remaining -= 1
                    if remaining <= 0:
                        break

                logging.info(f"Submitted {submitted_count} records so far...")

                if len(locked_records) < batch_size and total_limit is None:
                    logging.info("Submitted fewer records than batch size, likely end of queue or contention.")
                    break

            except Exception as e:
                logging.error(f"Error submitting or updating records: {e}")
                break
            finally:
                session.close()

        logging.info(f"Finished submitting records. Total submitted in this run: {submitted_count}")

    def download_and_extract_artifact(self, record):
        """Download and extract artifact tar file from S3 for a given record."""
        if not self.s3_client or not self.bucket or not self.s3_upload_artifacts:
            raise ValueError("S3 client, bucket, and s3_upload_artifacts must be configured")
        
        artifact_key = f'{self.s3_upload_artifacts}/artifacts_{record.hash}.tar'
        local_tar_path = os.path.join(self.cache_dir, f"artifacts_{record.hash}.tar")
        extract_dir = os.path.join(self.output_dir, f"artifacts_{record.hash}")
        
        # Create extract directory if it doesn't exist
        if os.path.exists(extract_dir):
            logging.info(f"Cleaning existing extract directory: {extract_dir}")
            shutil.rmtree(extract_dir)
        os.makedirs(extract_dir, exist_ok=True)
        
        logging.info(f"Downloading artifact tar from S3: {artifact_key}")
        try:
            self.s3_client.download_file(self.bucket, artifact_key, local_tar_path)
            
            logging.info(f"Extracting tar file to {extract_dir}")
            with tarfile.open(local_tar_path) as tar:
                # The tar contains a subdirectory with the hash name - extract but then move files up
                # from artifacts_HASH/files to just artifacts_HASH/
                members = tar.getmembers()
                
                # Extract to a temporary location
                temp_extract_dir = os.path.join(self.cache_dir, f"temp_extract_{record.hash}")
                if os.path.exists(temp_extract_dir):
                    shutil.rmtree(temp_extract_dir)
                os.makedirs(temp_extract_dir, exist_ok=True)
                
                tar.extractall(path=temp_extract_dir)
                
                # Now move the files from the nested directory up to our target directory
                nested_dir = os.path.join(temp_extract_dir, f"artifacts_{record.hash}")
                if os.path.exists(nested_dir) and os.path.isdir(nested_dir):
                    # Move all files from nested_dir to extract_dir
                    for item in os.listdir(nested_dir):
                        src = os.path.join(nested_dir, item)
                        dst = os.path.join(extract_dir, item)
                        shutil.move(src, dst)
                    logging.info(f"Moved files from nested directory structure to {extract_dir}")
                else:
                    logging.warning(f"Warning: Expected nested directory not found: {nested_dir}")
                    # Just move everything from temp_extract_dir to extract_dir
                    for item in os.listdir(temp_extract_dir):
                        src = os.path.join(temp_extract_dir, item)
                        dst = os.path.join(extract_dir, item)
                        shutil.move(src, dst)
                
                # Clean up the temporary extraction directory
                shutil.rmtree(temp_extract_dir)
            
            logging.info(f"Artifact successfully downloaded and extracted to {extract_dir}")
            
            # Clean up tar file
            os.remove(local_tar_path)
            
            # Log contents of extract_dir for debugging
            if os.path.exists(extract_dir):
                try:
                    logging.info(f"Contents of extract_dir '{extract_dir}' after extraction for record {record.hash if record else 'Unknown'}: {os.listdir(extract_dir)}")
                except Exception as e_list_extract:
                    logging.error(f"Could not list contents of '{extract_dir}' after extraction for record {record.hash if record else 'Unknown'}: {e_list_extract}")
            else:
                logging.warning(f"Extract directory '{extract_dir}' for record {record.hash if record else 'Unknown'} does not exist after extraction attempt.")
            
            return extract_dir
        except Exception as e:
            logging.error(f"Error downloading/extracting artifact for record {record.hash if record else 'Unknown'}: {str(e)}")
            if os.path.exists(local_tar_path):
                os.remove(local_tar_path)
            raise

    def process_converted_records(self, batch_size=None):
        """Process records that have been converted but not yet embedded."""
        if not self.using_db:
            logging.warning("Database access disabled, cannot process converted records.")
            return
            
        if self.skip_embedding:
            logging.warning("Embedding is disabled, cannot process converted records.")
            return
            
        if not self.s3_client or not self.bucket or not self.s3_upload_artifacts:
            logging.error("S3 client, bucket, and s3_upload_artifacts must be configured for embedding-only mode.")
            return
        
        # Loop continuously until no more records are found
        while True:
            logging.info(f"\n=== Starting new batch of up to {batch_size} converted records ===")
            
            # Create a list to store our records
            records_to_process = []
            
            # Get SQLAlchemy record objects and copy the needed attributes
            for db_record in self.get_converted_records(total_limit=batch_size):
                # Create a record copy with just the attributes we need
                class RecordCopy:
                    def __init__(self, original):
                        self.paper_id = original.paper_id
                        self.hash = original.hash
                        self.id = original.id
                        self.title = original.title
                        self.url = original.url
                
                records_to_process.append(RecordCopy(db_record))
            
            # If no records were found in this iteration, we're done
            if not records_to_process:
                logging.info("No more converted records available. Exiting.")
                break
            
            # Process all records in this batch
            processed_count = len(records_to_process)
            for record in records_to_process:
                self._process_single_converted_record(record)
            
            logging.info(f"=== Completed batch of {processed_count} converted records ===")
            
            # If no records were processed in this iteration, we're done
            if processed_count == 0:
                logging.info("No more converted records available. Exiting.")
                break

    def _process_single_converted_record(self, record):
        """Process a single record that has been converted but not yet embedded."""
        try:
            logging.info(f"=== Processing converted record {record.paper_id} for embedding ===")
            
            # Download and extract artifact from S3
            try:
                artifact_dir = self.download_and_extract_artifact(record)
            except FileNotFoundError as e:
                logging.warning(f"Skipping record {record.paper_id}: {str(e)}")
                logging.error(f"Marking record {record.paper_id} as 'failed' due to missing artifact.")
                self._update_record_status(new_status='failed', record_id=record.id)
                return
            
            # Read metadata from artifact
            meta_path = os.path.join(artifact_dir, "meta.json")
            if os.path.isfile(meta_path):
                with open(meta_path) as fh:
                    meta = json.load(fh)
                source_id, title, url = (
                    meta.get("source_id"), meta.get("title"), meta.get("url"))
            else:
                # Fallback to record data if meta.json not found
                source_id, title, url = record.id, record.title, record.url
                logging.warning(f"Warning: meta.json not found in artifact for record {record.paper_id}, using record data")
            
            # Find markdown file and determine original converter type
            logging.info(f"Looking for markdown files in: {artifact_dir} for record {record.paper_id} (pattern: markdown_*.md)") # Changed to INFO
            if os.path.exists(artifact_dir):
                try:
                    logging.info(f"Contents of '{artifact_dir}' for record {record.paper_id}: {os.listdir(artifact_dir)}") # Changed to INFO
                except Exception as e_list_record:
                    logging.error(f"Could not list contents of '{artifact_dir}' for record {record.paper_id}: {e_list_record}")
            else:
                logging.warning(f"Artifact directory '{artifact_dir}' for record {record.paper_id} does not exist when trying to find markdown.")
                
            markdown_files = glob.glob(os.path.join(artifact_dir, "markdown_*.md"))
            if not markdown_files:
                logging.warning(f"No markdown files found in {artifact_dir} for record {record.paper_id}. Skipping.")
                self._update_record_status(new_status='failed', record_id=record.id)
                return
            main_markdown_file = markdown_files[0]
            logging.info(f"Using markdown file: {main_markdown_file} for record {record.paper_id}")

            # Try to determine the original converter from metadata files
            original_converter_type = None
            converter_meta_files = glob.glob(os.path.join(artifact_dir, "*_converter.json"))
            if converter_meta_files:
                try:
                    with open(converter_meta_files[0], 'r') as cmf:
                        converter_meta = json.load(cmf)
                    original_converter_type = converter_meta.get("converter", "unknown").lower().replace("converter", "")
                    logging.info(f"Determined original converter type as '{original_converter_type}' from {converter_meta_files[0]}")
                except Exception as e:
                    logging.warning(f"Could not read converter type from {converter_meta_files[0]}: {e}. Falling back.")
            
            if not original_converter_type: # Fallback if not found in meta
                # Infer from markdown filename, e.g., markdown_mineru.md -> mineru
                md_filename_base = os.path.basename(main_markdown_file)
                if md_filename_base.startswith("markdown_") and md_filename_base.endswith(".md"):
                    original_converter_type = md_filename_base[len("markdown_"):-len(".md")]
                    logging.info(f"Inferred original converter type as '{original_converter_type}' from markdown filename.")
                else:
                    original_converter_type = "unknown" # Default if cannot infer
                    logging.warning(f"Could not infer converter type for {main_markdown_file}, using 'unknown'.")

            # Find image files
            image_files = {}
            img_extensions = ['.jpg', '.jpeg', '.png', '.gif']
            for ext in img_extensions:
                for img_file in glob.glob(os.path.join(artifact_dir, f"*{ext}")):
                    img_id = os.path.basename(img_file).split('.')[0]
                    image_files[img_id] = os.path.basename(img_file)
            
            logging.info(f"Found {len(image_files)} images in {artifact_dir}")
            
            # Create OCR response from markdown
            class OCRPage:
                def __init__(self, page_num):
                    self.page_num = page_num
                    self.markdown = ""
            
            class OCRResponse:
                def __init__(self):
                    self.pages = []
            
            ocr_response = OCRResponse()
            
            with open(main_markdown_file, 'r', encoding='utf-8') as f:
                markdown_content = f.read()
            
            page = OCRPage(1)
            page.markdown = markdown_content
            ocr_response.pages.append(page)
            
            # Generate embeddings
            logging.info("Generating embeddings from downloaded artifact...")
            embedding, embedding_path = self.embedder.embed(
                ocr_response,
                image_files,
                artifact_dir,
                arxiv_id=record.paper_id,
                converter_type=original_converter_type, # Use determined original converter type
                use_images=not self.text_only and bool(image_files),
                batch_size=self.batch_size,
                max_image_size=self.max_image_size,
                max_images=self.max_images,
                chunker_type=self.chunker_type,
                sentence_chunker_on_gpu=self.sentence_chunker_on_gpu,
                keep_artifacts=self.keep_artifacts
            )
            
            content_list = self.embedder.last_content_list
            
            if embedding is None:
                logging.error(f"Failed to generate embeddings for {record.paper_id}")
                self._update_record_status(new_status='failed', record_id=record.id)
                return
            
            # Save embeddings to database
            save_successful = self._save_chunk_embeddings(
                record.hash, embedding, content_list, source_id, title, url
            )
            
            if not save_successful:
                logging.error(f"Error saving embeddings for {record.paper_id}")
                self._update_record_status(new_status='failed', record_id=record.id)
                return
            
            # Update record status
            self._update_record_status(new_status='completed', record_id=record.id)
            
            # Clean up artifact directory unless keeping artifacts
            if not self.keep_artifacts:
                logging.info(f"Cleaning up artifact directory: {artifact_dir}")
                shutil.rmtree(artifact_dir)
            
            logging.info(f"=== Successfully processed converted record {record.paper_id} ===")
            
        except Exception as e:
            logging.exception(f"Error processing converted record {record.paper_id}: {str(e)}")
            self._update_record_status(new_status='failed', record_id=record.id)

    def process_downloaded_record(self, record, file_path):
        """Process a downloaded file (PDF or NXML)."""
        logging.info(f"=== Starting process_downloaded_record for paper_id={record.paper_id} ===")
        
        # Detect file type
        file_ext = os.path.splitext(file_path)[1].lower()
        if file_ext == '.nxml':
            # Force converter type to jats for NXML files
            original_converter_type = self.converter_type
            self.converter_type = 'jats'
            logging.info(f"Detected NXML file, switching converter from {original_converter_type} to jats")
        
        try:
            config = {
                'arxiv_id': record.paper_id,
                'hash': record.hash,
                'source_id': record.id,
                'title': record.title,
                'url': record.url,
                'text_only': self.text_only,
                'skip_embedding': self.skip_embedding,
                'max_image_size': self.max_image_size,
                'batch_size': self.batch_size,
                'max_images': self.max_images,
                'output_dir': self.output_dir,
                'converter_type': self.converter_type,
                'chunker_type': self.chunker_type,
                'sentence_chunker_on_gpu': self.sentence_chunker_on_gpu,
                'persistent_converter': self.persistent_converter,
                'embedder': self.embedder,
                'keep_artifacts': self.keep_artifacts,
                's3_upload_artifacts': self.s3_upload_artifacts
            }
            logging.debug(f"Configuration: {config}")

            if not self.pdf_only:
                logging.info(f"Attempting to mark record {record.paper_id} as 'embedding'...")
                if not self._update_record_status(new_status='embedding', record_id=record.id):
                    logging.warning(f"Warning: Failed to mark record {record.paper_id} as 'embedding'. Proceeding anyway.")
                else:
                    logging.info(f"Successfully marked record {record.paper_id} as 'embedding'.")

            logging.info("Processing ArXiv document...")
            embedding, embedding_path, content_list, source_id, title, url = process_arxiv_document(
                record.paper_id, file_path, config,
                model=self.model, processor=self.processor
            )

            if embedding is None and not self.pdf_only:
                raise Exception("process_arxiv_document failed to generate embeddings")
            elif self.pdf_only:
                # Make sure S3 upload is mandatory in PDF-only mode
                if not self.s3_upload_artifacts or not self.s3_uploader:
                    raise ValueError("PDF-only mode requires s3_upload_artifacts to be configured")
                
                save_dir = os.path.join(self.output_dir, f"artifacts_{record.hash}")
                if os.path.exists(save_dir) and os.path.isdir(save_dir):
                    # Add metadata file for downstream embedding process
                    meta = {"source_id": record.id, "title": record.title, "url": record.url}
                    with open(os.path.join(save_dir, "meta.json"), "w") as f:
                        json.dump(meta, f, indent=2)
                        
                    logging.info(f"Queueing directory {save_dir} for upload to S3")
                    # Queue the directory for background upload
                    task_id = self.s3_uploader.queue_upload(
                        key=f'{self.s3_upload_artifacts}/{os.path.basename(save_dir)}.tar',
                        directory_path=save_dir,
                        cleanup_callback=self.directory_cleanup_callback
                    )
                    logging.info(f"Queued upload task {task_id} for directory: {save_dir}")
                    
                    # Update database status to 'converted'
                    logging.info("PDF-only mode: Updating record as 'converted'")
                    self._update_record_status(new_status='converted', record_id=record.id)
                    logging.info("=== Finished process_downloaded_record successfully (PDF only) ===")
                    return None
                else:
                    logging.warning(f"No artifacts directory found for upload: {save_dir}")
                    raise Exception(f"Failed to create artifacts directory: {save_dir}")
        
            if embedding is not None and self.using_db:
                logging.info("Embeddings successfully generated, proceeding to database storage")
                save_successful = self._save_chunk_embeddings(
                        record.hash, embedding, content_list,
                        source_id, title, url
                )

                if not save_successful:
                    logging.error(f"Error saving embeddings for {record.paper_id}. Marking as failed.")
                    self._update_record_status(new_status='failed', record_id=record.id)
                    logging.info("=== Finished process_downloaded_record with embedding save errors ===")
                    return None

            # Only upload if s3_upload_artifacts is enabled and we have the uploader
            if self.s3_upload_artifacts and self.s3_uploader:
                save_dir = os.path.join(self.output_dir, f"artifacts_{record.hash}")
                if os.path.exists(save_dir) and os.path.isdir(save_dir):
                    logging.info(f"Queueing directory {save_dir} for upload to S3")
                    
                    # Queue the directory for background upload using BackgroundS3Uploader
                    task_id = self.s3_uploader.queue_upload(
                        key=f'{self.s3_upload_artifacts}/{os.path.basename(save_dir)}.tar',
                        directory_path=save_dir,
                        # Use our custom cleanup callback that also removes the source directory
                        cleanup_callback=self.directory_cleanup_callback if not self.keep_artifacts else None
                    )
                    logging.info(f"Queued upload task {task_id} for directory: {save_dir}")
                else:
                    logging.warning(f"No artifacts directory found for upload: {save_dir}")
            else:
                # If no upload, delete directory if embedding is enabled and keep_artifacts is False
                if not self.pdf_only and not self.keep_artifacts:
                    save_dir = os.path.join(self.output_dir, f"artifacts_{record.hash}")
                    if os.path.exists(save_dir) and os.path.isdir(save_dir):
                        logging.info(f"Deleting artifacts directory: {save_dir}")
                        shutil.rmtree(save_dir)

            if embedding is not None and self.using_db:
                logging.info(f"Attempting to mark record {record.paper_id} as 'completed'...")
                self._update_record_status(new_status='completed', record_id=record.id)

            if self.pdf_only and os.path.isdir(os.path.join(self.output_dir, f"artifacts_{record.hash}")):
                meta = {"source_id": record.id, "title": record.title, "url": record.url}
                with open(os.path.join(self.output_dir, f"artifacts_{record.hash}", "meta.json"), "w") as f:
                    json.dump(meta, f, indent=2)

            logging.info("=== Finished process_downloaded_record successfully ===")
            return embedding
        except Exception as e:
            logging.exception(f"Error in process_downloaded_record for {record.paper_id}: {str(e)}")

            logging.error(f"Attempting to mark record {record.paper_id} as 'failed'...")
            self._update_record_status(new_status='failed', record_id=record.id)

            logging.info("=== Finished process_downloaded_record with errors ===")
            return None
        finally:
            # Restore original converter type if it was changed
            if file_ext == '.nxml' and 'original_converter_type' in locals():
                self.converter_type = original_converter_type

    def process_url(self, arxiv_url, hash_id=None):
        try:
            if arxiv_url.startswith("http"):
                arxiv_id = extract_arxiv_id(arxiv_url)
            else:
                arxiv_id = arxiv_url
            
            logging.info(f"Using arXiv ID: {arxiv_id}")
            
            hash_id = hash_id or arxiv_id.replace(".", "_")

            # Query TsArxiv for metadata
            source_id, title, url = None, None, None
            if self.using_db:
                session = self.Session()
                try:
                    arxiv_record = session.query(TsArxiv).filter(TsArxiv.paper_id == arxiv_id).first()
                    if arxiv_record:
                        source_id = arxiv_record.id
                        title = arxiv_record.title
                        url = arxiv_record.url
                    else:
                        logging.warning(f"Warning: No TsArxiv record found for paper_id {arxiv_id}. Using default values.")
                        title = arxiv_id
                        url = f"https://arxiv.org/abs/{arxiv_id}"
                finally:
                    session.close()

            class MockRecord:
                def __init__(self, paper_id, hash_val, source_id, title, url):
                    self.paper_id = paper_id
                    self.hash = hash_val
                    self.id = source_id
                    self.title = title
                    self.url = url
            
            mock_record = MockRecord(arxiv_id, hash_id, source_id, title, url)
            
            pdf_manager = PDFManager(
                s3_client=self.s3_client,
                bucket=self.bucket,
                cache_dir=self.cache_dir,
                url_throttle_seconds=self.url_throttle_seconds,
                use_socks5=self._use_socks5,
                max_download_threads=1
            )
            pdf_manager.start_downloading([mock_record], lambda rec, pdf: self.process_downloaded_record(rec, pdf))
            
            return None
        except Exception as e:
            logging.error(f"Error processing URL {arxiv_url}: {e}")
            return None

    def shutdown(self):
        """
        Properly shut down the ArxivManager, including any background tasks.
        """
        # Stop the heartbeat thread if it's running
        if hasattr(self, 'heartbeat_running') and self.heartbeat_running:
            logging.info("Stopping heartbeat thread...")
            self.heartbeat_running = False
            if hasattr(self, 'heartbeat_thread') and self.heartbeat_thread:
                self.heartbeat_thread.join(timeout=2)
                logging.info("Heartbeat thread stopped.")
        
        if self.s3_uploader:
            logging.info("Waiting for S3 uploads to complete...")
            self.s3_uploader.wait_for_completion()
            self.s3_uploader.shutdown(wait=True)
            logging.info("S3 uploader has been shut down.")

def handle_embed_only_mode(args: argparse.Namespace, manager: ArxivManager):
    """Handles the logic for --embed_only mode (processing local artifacts)."""
    logging.info("Starting embed-only mode for local artifacts.")
    input_dir = args.output_dir or "artifacts" # In embed_only, output_dir is the input
    output_dir_for_embedded = args.embedded_dir # Where to move/save if keep_artifacts

    os.makedirs(output_dir_for_embedded, exist_ok=True)

    if not manager.embedder:
        logging.error("Embedder not initialized in ArxivManager. Cannot proceed with embed-only mode.")
        return

    artifact_dirs = glob.glob(os.path.join(input_dir, "artifacts_*"))
    
    if not artifact_dirs:
        logging.warning(f"No artifact directories found in {input_dir}")
        return
            
    logging.info(f"Found {len(artifact_dirs)} artifact directories to process in {input_dir}")
    
    for idx, artifact_dir in enumerate(artifact_dirs, 1):
        try:
            hash_id = os.path.basename(artifact_dir).replace("artifacts_", "")
            logging.info(f"Processing {idx}/{len(artifact_dirs)}: {hash_id} from {artifact_dir}")
            
            # Check if embedding already exists (e.g., in the target embedded_dir or source)
            # This check might need refinement based on where exactly embeddings are stored.
            # For now, assume if it's moved to embedded_dir, it's done.
            target_artifact_path_in_embedded_dir = os.path.join(output_dir_for_embedded, os.path.basename(artifact_dir))
            if os.path.exists(target_artifact_path_in_embedded_dir) and glob.glob(os.path.join(target_artifact_path_in_embedded_dir, "embedding_*.pt")):
                logging.info(f"Embedding already processed and found in {target_artifact_path_in_embedded_dir}. Skipping.")
                if artifact_dir != target_artifact_path_in_embedded_dir and not args.keep_artifacts: # Cleanup source if it's different and not keeping
                     logging.info(f"Deleting original artifact directory after confirming processed: {artifact_dir}")
                     shutil.rmtree(artifact_dir)
                continue

            if glob.glob(os.path.join(artifact_dir, "embedding_*.pt")):
                logging.info(f"Embedding .pt file already exists in source artifact directory: {artifact_dir}")
                if args.keep_artifacts:
                    logging.info(f"Moving to {output_dir_for_embedded}")
                    if os.path.exists(target_artifact_path_in_embedded_dir): # Should not happen if previous check worked
                        shutil.rmtree(target_artifact_path_in_embedded_dir)
                    shutil.move(artifact_dir, target_artifact_path_in_embedded_dir)
                elif artifact_dir != target_artifact_path_in_embedded_dir: # Only delete if not already in target and not keeping
                    logging.info(f"Deleting source artifacts directory as embedding exists: {artifact_dir}")
                    shutil.rmtree(artifact_dir)
                continue
            
            logging.info(f"Looking for markdown files in: {artifact_dir} (pattern: markdown_*.md) for hash {hash_id}") # Changed to INFO
            if os.path.exists(artifact_dir):
                try:
                    logging.info(f"Contents of '{artifact_dir}' for hash {hash_id}: {os.listdir(artifact_dir)}") # Changed to INFO
                except Exception as e_list_handle:
                    logging.error(f"Could not list contents of '{artifact_dir}' for hash {hash_id}: {e_list_handle}")
            else:
                logging.warning(f"Artifact directory '{artifact_dir}' does not exist when trying to find markdown for hash {hash_id}.")

            final_markdown_files = glob.glob(os.path.join(artifact_dir, "markdown_*.md"))
            if not final_markdown_files:
                logging.warning(f"No final markdown files found in {artifact_dir} for {hash_id}, conversion may be incomplete. Skipping.")
                continue
            main_markdown_file = final_markdown_files[0]
            logging.info(f"Using markdown file: {main_markdown_file} for {hash_id}")

            # Try to determine the original converter from metadata files
            original_converter_type_embed_only = None
            converter_meta_files_embed_only = glob.glob(os.path.join(artifact_dir, "*_converter.json"))
            if converter_meta_files_embed_only:
                try:
                    with open(converter_meta_files_embed_only[0], 'r') as cmf_eo:
                        converter_meta_eo = json.load(cmf_eo)
                    original_converter_type_embed_only = converter_meta_eo.get("converter", "unknown").lower().replace("converter", "")
                    logging.info(f"Determined original converter type as '{original_converter_type_embed_only}' from {converter_meta_files_embed_only[0]} for {hash_id}")
                except Exception as e_eo:
                    logging.warning(f"Could not read converter type from {converter_meta_files_embed_only[0]} for {hash_id}: {e_eo}. Falling back.")
            
            if not original_converter_type_embed_only: # Fallback if not found in meta
                md_filename_base_eo = os.path.basename(main_markdown_file)
                if md_filename_base_eo.startswith("markdown_") and md_filename_base_eo.endswith(".md"):
                    original_converter_type_embed_only = md_filename_base_eo[len("markdown_"):-len(".md")]
                    logging.info(f"Inferred original converter type as '{original_converter_type_embed_only}' from markdown filename for {hash_id}.")
                else:
                    original_converter_type_embed_only = args.converter # Fallback to current arg if all else fails
                    logging.warning(f"Could not infer converter type for {main_markdown_file}, using current arg '{args.converter}' for {hash_id}.")
            
            image_files = {}
            img_extensions = ['.jpg', '.jpeg', '.png', '.gif']
            for ext in img_extensions:
                for img_file_path in glob.glob(os.path.join(artifact_dir, f"*{ext}")): # Iterate over full paths
                    # Ensure it's a file and not a directory (like resized_for_embedding)
                    if os.path.isfile(img_file_path):
                        img_filename = os.path.basename(img_file_path)
                        img_id = img_filename.split('.')[0] # Or a more robust way to get ID
                        image_files[img_id] = img_filename # Store filename, relative to artifact_dir
            
            logging.info(f"Found {len(image_files)} images in {artifact_dir}")

            # Reconstruct OCRResponse-like object
            class OCRPage:
                def __init__(self, page_num, markdown_content):
                    self.page_num = page_num
                    self.markdown = markdown_content
            
            class OCRResponse:
                def __init__(self, pages_list):
                    self.pages = pages_list
            
            with open(main_markdown_file, 'r', encoding='utf-8') as f:
                markdown_content = f.read()
            ocr_response_obj = OCRResponse([OCRPage(1, markdown_content)])
            
            source_id, title, url = None, None, None
            meta_path = os.path.join(artifact_dir, "meta.json")
            if os.path.isfile(meta_path):
                with open(meta_path) as fh:
                    meta = json.load(fh)
                source_id, title, url = meta.get("source_id"), meta.get("title"), meta.get("url")
            elif manager.using_db:
                session = manager.Session()
                try:
                    arxiv_record = session.query(TsArxiv).filter(TsArxiv.hash == hash_id).first()
                    if arxiv_record:
                        source_id, title, url = arxiv_record.id, arxiv_record.title, arxiv_record.url
                    else:
                        logging.warning(f"No DB record found for hash {hash_id} in embed_only mode.")
                finally:
                    session.close()
            
            if not title: title = hash_id # Fallback title

            if manager.using_db and source_id:
                logging.info(f"Attempting to mark record with hash {hash_id} (source_id {source_id}) as 'embedding'...")
                manager._update_record_status(new_status='embedding', record_id=source_id)

            logging.info(f"Embedding with {manager.embedder_type} for {hash_id}")
            embedding, embedding_path = manager.embedder.embed(
                ocr_response_obj,
                image_files, # Pass the dict of image_id: filename
                artifact_dir, # save_dir for embedder is the current artifact_dir
                arxiv_id=hash_id,
                converter_type=original_converter_type_embed_only, # Use determined original converter type
                use_images=not args.text_only and bool(image_files),
                batch_size=manager.batch_size, # Use manager's configured batch size
                max_image_size=args.max_image_size,
                max_images=args.max_images,
                chunker_type=args.chunker,
                sentence_chunker_on_gpu=args.sentence_chunker_on_gpu,
                keep_artifacts=args.keep_artifacts,
            )
            
            content_list = manager.embedder.last_content_list
            
            if embedding is not None:
                logging.info(f"Generated embedding for {hash_id}.")
                if manager.using_db and source_id:
                    save_successful = manager._save_chunk_embeddings(hash_id, embedding, content_list, source_id, title, url)
                    if save_successful:
                        manager._update_record_status(new_status='completed', record_id=source_id)
                    else:
                        logging.error(f"Failed to save embeddings for {hash_id} to DB.")
                        manager._update_record_status(new_status='failed', record_id=source_id)
                        # Decide if we should keep or delete artifact_dir on DB save failure
                        if not args.keep_artifacts:
                             logging.info(f"Deleting artifact directory due to DB save failure and not keeping artifacts: {artifact_dir}")
                             shutil.rmtree(artifact_dir)
                        continue # Move to next artifact

                if args.s3_upload_artifacts and manager.s3_uploader:
                    logging.info(f"Queueing directory {artifact_dir} for S3 upload to {args.s3_upload_artifacts}")
                    manager.s3_uploader.queue_upload(
                        key=f'{args.s3_upload_artifacts}/{os.path.basename(artifact_dir)}.tar',
                        directory_path=artifact_dir,
                        cleanup_callback=manager.directory_cleanup_callback if not args.keep_artifacts else None
                    )
                elif args.keep_artifacts:
                    logging.info(f"Moving processed artifacts from {artifact_dir} to {output_dir_for_embedded}")
                    if os.path.exists(target_artifact_path_in_embedded_dir):
                         shutil.rmtree(target_artifact_path_in_embedded_dir) # Remove if exists to avoid error
                    shutil.move(artifact_dir, target_artifact_path_in_embedded_dir)
                elif not args.keep_artifacts and os.path.exists(artifact_dir): # Ensure it exists before deleting
                    logging.info(f"Deleting source artifact directory as processing is complete and not keeping artifacts: {artifact_dir}")
                    shutil.rmtree(artifact_dir)
            else:
                logging.warning(f"Failed to generate embedding for {hash_id}.")
                if manager.using_db and source_id:
                    manager._update_record_status(new_status='failed', record_id=source_id)
                # Optionally delete artifact_dir if embedding failed and not keeping
                if not args.keep_artifacts and os.path.exists(artifact_dir):
                    logging.info(f"Deleting artifact directory due to embedding failure and not keeping artifacts: {artifact_dir}")
                    shutil.rmtree(artifact_dir)

        except Exception as e:
            logging.exception(f"Error processing artifact directory {artifact_dir}: {e}")
            if manager.using_db and source_id: # Try to mark as failed if we had a source_id
                manager._update_record_status(new_status='failed', record_id=source_id)

def main():
    parser = argparse.ArgumentParser(description="Process arXiv papers to generate embeddings.")
    
    parser.add_argument('--batch_size', type=int, default=50, help='Total number of records to process')
    parser.add_argument('--source', choices=['s3', 'url'], default='s3', help='Source for PDFs')
    parser.add_argument('--url_throttle_seconds', type=float, default=10, help='Throttle time between URL downloads')
    parser.add_argument('--no_db', action='store_true', help='Do not use database to get records')
    
    parser.add_argument('--arxiv_url', type=str, help='URL of a specific arXiv paper to process (bypasses DB)')
    parser.add_argument('--hash_id', type=str, help='Custom hash ID for the output directory (used with --arxiv_url)')
    
    parser.add_argument('--text_only', action='store_true', help='Use only text content (no images) for embedding')
    parser.add_argument('--skip_embedding', action='store_true', help='Skip embedding generation (OCR processing only)')
    parser.add_argument('--pdf_only', action='store_true', help='Process PDF to markdown only (no embedding, no model loading)')
    parser.add_argument('--embed_only', action='store_true', help='Process only embedding generation on existing artifacts (no PDF conversion)')
    parser.add_argument('--max_image_size', type=int, default=256, help='Max dimension for images before resizing')
    parser.add_argument('--batch_size_gemma', type=int, default=4, help='Batch size for Gemma embedding generation')
    parser.add_argument('--max_images', type=int, default=10, help='Maximum number of images to include in embedding')
    parser.add_argument('--output_dir', type=str, default=None, help='Base directory for output artifacts')
    parser.add_argument('--keep_artifacts', action='store_true', help='Keep artifact files after embedding (default: delete them)')
    parser.add_argument('--embedded_dir', type=str, default="artifacts-embedded", help='Directory to save artifacts to when using --keep_artifacts')
    parser.add_argument('--converter', type=str, choices=['mistral', 'pypandoc', 'markitdown', 'mineru', 'jats'], default='mistral',
                      help='PDF/NXML to markdown converter to use (default: mistral)')
    parser.add_argument('--chunker', type=str, choices=['sentence', 'paragraph'], default='sentence',
                      help='Text chunking strategy (default: sentence)')
    parser.add_argument('--s3_upload_artifacts', type=str, metavar='S3_DIR', help='Tar and upload artifact directories to the specified directory in S3 bucket')
    parser.add_argument('--save_debug_files', action='store_true', help='Save unnecessary debug files')
    
    parser.add_argument('--embedder', type=str, choices=['gemma3', 'snowflake_siglip2'], default='snowflake_siglip2',
                      help='Embedding backend to use (default: snowflake_siglip2)')
    
    parser.add_argument('--no_preload_model', action='store_true', 
                      help='Do not preload embedding model at startup (load on demand)')
    parser.add_argument('--sentence_chunker_on_gpu', action='store_true', default=None,
                      help='Run SentenceTransformer model on GPU instead of CPU')
    parser.add_argument('--sentence_chunker_on_cpu', dest='sentence_chunker_on_gpu', action='store_false',
                      help='Force SentenceTransformer model to run on CPU even if CUDA is available')
    parser.add_argument('--socks5', dest='socks5', action='store_true', help='Route database traffic through localhost:1055 SOCKS5')
    parser.add_argument('--no-socks5', dest='socks5', action='store_false')
    parser.add_argument('--process_converted', action='store_true',
                      help='Process records in "converted" state for embedding')
    parser.set_defaults(socks5=None)

    parser.add_argument('--category', type=str, default=None,
                      help='Filter records to process by this specific category (e.g., cs.LG)')
    parser.add_argument('--priority', action='store_true', help='Process records with priority < 500')
    parser.add_argument('--heartbeat_interval', type=int, default=60,
                      help='Interval in seconds between heartbeat updates (default: 60)')
    parser.add_argument('--local_file', type=str, help='Path to a local file (PDF or NXML) to process')

    args = parser.parse_args()

    if args.local_file:
        logging.info(f"Processing local file: {args.local_file}")
        # Detect file type
        file_ext = os.path.splitext(args.local_file)[1].lower()
        
        # Use the filename without extension as a unique identifier
        hash_id = os.path.basename(args.local_file).split('.')[0]
        output_dir = args.output_dir or 'output'
        
        # Determine converter type
        if file_ext == '.nxml':
            converter_type = 'jats'
            logging.info(f"Detected NXML file, using JATS converter")
        else:
            converter_type = args.converter or 'mineru'  # Default to 'mineru' if not specified
            logging.info(f"Using {converter_type} converter for {file_ext} file")

        # Configuration for processing
        config = {
            'hash': hash_id,
            'output_dir': output_dir,
            'converter_type': converter_type,
            'skip_embedding': True,  # Skip embedding generation
            'arxiv_id': hash_id,
            'source_id': None,
            'title': hash_id,
            'url': None,
            'persistent_converter': None,
        }

        # Process the local file
        process_arxiv_document(hash_id, args.local_file, config)
        logging.info(f"Output saved to {output_dir}/artifacts_{hash_id}")
        return

    if args.pdf_only:
        args.skip_embedding = True
        args.no_preload_model = True
        logging.info("PDF-only mode: Embedding generation and model loading disabled")
        
    if args.embed_only:
        args.pdf_only = False
        args.no_preload_model = False
        logging.info("Embed-only mode: Skipping PDF conversion, only generating embeddings")
    
    # Determine if a database connection is intended for ArxivManager
    # ArxivManager will use DB if not --no_db, and not processing a single URL/local_file,
    # OR if --embed_only or --process_converted is used (as these imply DB interaction for results).
    db_url_obj_for_manager = None
    should_attempt_db_for_manager = (
        not args.no_db and
        (
            (not args.arxiv_url and not args.local_file) or 
            args.embed_only or 
            args.process_converted
        )
    )

    if should_attempt_db_for_manager:
        required_env_vars = ['POSTGRES_HOST', 'POSTGRES_PORT', 'POSTGRES_USER', 'POSTGRES_PASSWORD', 'POSTGRES_DB']
        missing_vars = [var for var in required_env_vars if var not in os.environ]
        if missing_vars:
            logging.warning(f"Missing PostgreSQL environment variables: {', '.join(missing_vars)}. Database operations will be disabled for ArxivManager.")
        else:
            try:
                db_url_obj_for_manager = URL.create(
                    drivername='postgresql+pg8000',
                    username=os.environ['POSTGRES_USER'],
                    password=os.environ['POSTGRES_PASSWORD'],
                    host=os.environ['POSTGRES_HOST'],
                    port=int(os.environ['POSTGRES_PORT']),
                    database=os.environ['POSTGRES_DB']
                )
                logging.info(f"Database URL configured for ArxivManager: {db_url_obj_for_manager.render_as_string(hide_password=True)}")

                # Perform an initial database table check if DB URL is configured
                # This check uses its own SOCKS5 logic based on args or Tailscale env var.
                # ArxivManager will manage its own SOCKS5 connection based on its 'socks5' param.
                socks5_for_initial_check = args.socks5
                if socks5_for_initial_check is None: # Autodetect if not explicitly set
                    socks5_for_initial_check = bool(os.environ.get("TAILSCALE_AUTHKEY"))
                    logging.info(f"SOCKS5 autodetect for initial DB check: {'Enabled' if socks5_for_initial_check else 'Disabled'}")
                
                initial_socks_host = os.getenv("SOCKS_PROXY_HOST", "127.0.0.1")
                initial_socks_port = int(os.getenv("SOCKS_PROXY_PORT", 1055))

                logging.info("Performing initial database table check...")
                initial_engine = create_db_engine(db_url_obj_for_manager, socks5_for_initial_check, initial_socks_host, initial_socks_port)
                if initial_engine:
                    try:
                        check_database_tables(initial_engine)
                    except Exception as e_check:
                        logging.error(f"Error during initial database table check: {e_check}")
                    finally:
                        initial_engine.dispose() # Dispose of the temporary engine
                else:
                    logging.error("Failed to create engine for initial database check.")

            except Exception as e:
                logging.exception(f"Error during initial database setup or check: {e}. ArxivManager DB operations may be affected.")
                db_url_obj_for_manager = None # Ensure manager doesn't try to use a faulty setup

    else:
        logging.info("Database operations not configured or not required for ArxivManager based on CLI arguments.")

    manager = ArxivManager(
        db_url=db_url_obj_for_manager, # Pass the SQLAlchemy URL object or None
        socks5=args.socks5, # This tells ArxivManager if IT should use SOCKS5 for its connection
        source=args.source,
        internal_batch_size=1000,
        url_throttle_seconds=args.url_throttle_seconds,
        converter_type=args.converter,
        text_only=args.text_only,
        skip_embedding=args.skip_embedding,
        max_image_size=args.max_image_size,
        batch_size=args.batch_size_gemma,
        max_images=args.max_images,
        chunker_type=args.chunker,
        output_dir=args.output_dir,
        use_s3=(args.source == 's3' or args.s3_upload_artifacts is not None),
        s3_upload_artifacts=args.s3_upload_artifacts,
        preload_model=not args.no_preload_model,
        sentence_chunker_on_gpu=args.sentence_chunker_on_gpu,
        pdf_only=args.pdf_only,
        embed_only=args.embed_only,
        embedder_type=args.embedder,
        save_debug_files=args.save_debug_files,
        keep_artifacts=args.keep_artifacts,
        category_filter=args.category,
        priority_mode=args.priority,
        heartbeat_interval=args.heartbeat_interval
    )

    try:
        if args.process_converted: # Prioritize this if specified
            logging.info("Processing records in 'converted' state (from S3 if applicable) for embedding.")
            manager.process_converted_records(batch_size=args.batch_size)
        elif args.embed_only: # Handle local embed_only if not processing 'converted' state
            handle_embed_only_mode(args, manager)
        elif args.arxiv_url:
            logging.info(f"Processing single URL: {args.arxiv_url}")
            manager.process_url(args.arxiv_url, hash_id=args.hash_id)
        elif not args.embed_only:
            if manager.using_db:
                logging.info(f"Processing pending records in batches of {args.batch_size}.")
                manager.start_processing(batch_size=args.batch_size)
            else:
                logging.error("Error: Either specify --arxiv_url, --embed_only, or configure database access")
                logging.error("Database access requires environment variables: POSTGRES_HOST, POSTGRES_PORT, POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB")
        
        if hasattr(manager, 'embedder') and manager.embedder is not None:
            logging.info(f"Cleaning up {manager.embedder_type} embedder resources...")
            if torch.cuda.is_available():
                memory_before = get_gpu_memory_info()
                logging.info(f"GPU memory before {manager.embedder_type} cleanup:")
                logging.info(f"  Used: {memory_before['used_memory_gb']} GB")
                logging.info(f"  Allocated: {memory_before['memory_allocated_gb']} GB")
                
            del manager.embedder
            if hasattr(manager, 'model') and manager.model is not None:
                del manager.model
            if hasattr(manager, 'processor') and manager.processor is not None:
                del manager.processor
            
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                memory_after = get_gpu_memory_info()
                logging.info(f"GPU memory after {manager.embedder_type} cleanup (keeping SentenceTransformer):")
                logging.info(f"  Used: {memory_after['used_memory_gb']} GB")
                logging.info(f"  Allocated: {memory_after['memory_allocated_gb']} GB")
                logging.info(f"  Memory freed: {memory_before['memory_allocated_gb'] - memory_after['memory_allocated_gb']} GB")
                logging.info(f"  SentenceTransformer model remains in memory: {memory_after['memory_allocated_gb']} GB")
    except KeyboardInterrupt:
        logging.info("Interrupted by user. Shutting down gracefully...")
    finally:
        # Ensure proper shutdown
        if 'manager' in locals():
            manager.shutdown()

if __name__ == '__main__':
    import glob
    main()
