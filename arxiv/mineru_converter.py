import logging
import os
import json
import time
from document_converter_base import DocumentToMarkdownConverter
from types import SimpleNamespace
from PIL import Image
import glob
import shutil

# Import magic_pdf dependencies
try:
    from magic_pdf.data.data_reader_writer import FileBasedDataWriter, FileBasedDataReader
    from magic_pdf.data.dataset import PymuDocDataset
    from magic_pdf.model.doc_analyze_by_custom_model import doc_analyze
    from magic_pdf.config.enums import SupportedPdfParseMethod
except ImportError:
    pass

class MineruConverter(DocumentToMarkdownConverter):
    """PDF to Markdown converter using Mineru/Magic PDF."""
    
    @property
    def supports_images(self):
        """Mineru supports image extraction."""
        return True
    
    def __init__(self, use_images_subdir=False, save_debug_files=False):
        """Initialize the Mineru converter.
        
        Args:
            use_images_subdir: Whether to use a separate images/ subdirectory (default: False)
            save_debug_files: Whether to save unnecessary debug files (layout PDFs, etc.) (default: False)
        """
        super().__init__()
        # Check if magic_pdf is available
        if 'PymuDocDataset' not in globals():
            raise ImportError("magic_pdf package is not available. Install from source.")
        
        # Create temp directories for Mineru output
        self.temp_dir = os.path.join(os.getcwd(), "mineru_temp")
        self.temp_image_dir = os.path.join(self.temp_dir, "images")
        
        # Flag to control image directory structure
        self.use_images_subdir = use_images_subdir
        
        # Flag to control whether debug files are saved
        self.save_debug_files = save_debug_files
        
        # Ensure directories exist
        os.makedirs(self.temp_dir, exist_ok=True)
        os.makedirs(self.temp_image_dir, exist_ok=True)
        
    def convert(self, pdf_path):
        """Convert a PDF to markdown using Mineru/Magic PDF.
        
        Args:
            pdf_path: Path to the PDF file
            
        Returns:
            Response object with markdown and images
        """
        logging.info(f"Processing PDF with Mineru: {pdf_path}")
        
        # Reset state for reusing the converter instance
        self.markdown = None
        if hasattr(self, 'response'):
            self.response = None
        
        # Clear temp directories first to prevent carrying over files from previous operations
        logging.info("Cleaning temporary directories...")
        for file in glob.glob(os.path.join(self.temp_dir, "*")):
            if os.path.isfile(file):
                try:
                    os.remove(file)
                    logging.debug(f"Removed: {os.path.basename(file)}")
                except Exception as e:
                    logging.warning(f"Error removing {file}: {e}")
                    
        for file in glob.glob(os.path.join(self.temp_image_dir, "*")):
            if os.path.isfile(file):
                try:
                    os.remove(file)
                    logging.debug(f"Removed: {os.path.basename(file)}")
                except Exception as e:
                    logging.warning(f"Error removing {file}: {e}")
        
        # Verify the PDF file exists
        if not os.path.exists(pdf_path):
            raise FileNotFoundError(f"PDF file not found: {pdf_path}")
            
        # Verify it's a valid PDF file
        try:
            with open(pdf_path, 'rb') as f:
                header = f.read(4)
                if header != b'%PDF':
                    raise ValueError(f"File is not a valid PDF: {pdf_path}")
        except Exception as e:
            raise ValueError(f"Could not read PDF file: {e}")
        
        try:
            # Set up writers for output
            image_writer = FileBasedDataWriter(self.temp_image_dir)
            md_writer = FileBasedDataWriter(self.temp_dir)
            
            # Get pdf filename without extension for output files
            pdf_filename = os.path.basename(pdf_path)
            name_without_suffix = os.path.splitext(pdf_filename)[0]
            
            # Read PDF bytes
            reader = FileBasedDataReader("")
            pdf_bytes = reader.read(pdf_path)
            
            # Create Dataset Instance
            ds = PymuDocDataset(pdf_bytes)
            
            # Infer and process based on PDF type
            if ds.classify() == SupportedPdfParseMethod.OCR:
                logging.info("Using OCR mode for PDF processing")
                infer_result = ds.apply(doc_analyze, ocr=True)
                pipe_result = infer_result.pipe_ocr_mode(image_writer)
            else:
                logging.info("Using text extraction mode for PDF processing")
                infer_result = ds.apply(doc_analyze, ocr=False)
                pipe_result = infer_result.pipe_txt_mode(image_writer)
            
            # Generate layout PDFs as debug assets only if requested
            if self.save_debug_files:
                infer_result.draw_model(os.path.join(self.temp_dir, f"{name_without_suffix}_model.pdf"))
                pipe_result.draw_layout(os.path.join(self.temp_dir, f"{name_without_suffix}_layout.pdf"))
                pipe_result.draw_span(os.path.join(self.temp_dir, f"{name_without_suffix}_spans.pdf"))
                # Save middle JSON for debugging/analysis (not needed for embedding)
                pipe_result.dump_middle_json(md_writer, f"{name_without_suffix}_middle.json")
            
            # Get markdown content (relative to images)
            # Use "images" directory path for the markdown if configured to use subdirectory
            image_dir = "images" if self.use_images_subdir else ""
            self.markdown = pipe_result.get_markdown(image_dir)
            
            # Fix image paths - remove leading slashes from image references in markdown
            self.markdown = self.markdown.replace('](/', '](')
            
            # Dump markdown (required for embedding)
            md_path = os.path.join(self.temp_dir, f"{name_without_suffix}.md")
            pipe_result.dump_md(md_writer, f"{name_without_suffix}.md", image_dir)
            
            # Also fix the dumped markdown file
            with open(md_path, "r", encoding="utf-8") as f:
                md_content = f.read()
            
            md_content = md_content.replace('](/', '](')
            
            with open(md_path, "w", encoding="utf-8") as f:
                f.write(md_content)
            
            # Save content list JSON (needed for proper embedding)
            pipe_result.dump_content_list(md_writer, f"{name_without_suffix}_content_list.json", image_dir)
            
            # Store both inference and pipeline results in response for future use
            self.response = SimpleNamespace()
            self.response.infer_result = infer_result
            self.response.pipe_result = pipe_result
            self.response.pdf_name = name_without_suffix
            self.response.temp_dir = self.temp_dir
            self.response.temp_image_dir = self.temp_image_dir
            
            return self.response
        
        except Exception as e:
            logging.error(f"Error in Mineru conversion: {e}")
            raise
    
    def save_response(self, save_dir):
        """Save the conversion response for potential reprocessing later."""
        try:
            # Ensure directory exists
            os.makedirs(save_dir, exist_ok=True)
            
            if not hasattr(self, 'response') or not self.response:
                logging.warning("No Mineru response to save")
                return
            
            # Always save minimal metadata
            meta_path = os.path.join(save_dir, "mistral_converter.json")
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump({
                    "converter": "MineruConverter",
                    "has_images": True,
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "pdf_name": self.response.pdf_name
                }, f, indent=2)
            
            # Copy markdown files and fix image references (always needed for embedding)
            for md_file in glob.glob(os.path.join(self.temp_dir, "*.md")):
                # Read the file
                with open(md_file, "r", encoding="utf-8") as f:
                    md_content = f.read()
                
                # Fix any image references with leading slashes
                md_content = md_content.replace('](/', '](')
                
                # Write the fixed content to the destination
                dest_path = os.path.join(save_dir, os.path.basename(md_file))
                with open(dest_path, "w", encoding="utf-8") as f:
                    f.write(md_content)
                    
                logging.info(f"Copied and fixed image references in {md_file} to {save_dir}")
            
            # Copy content_list.json file (needed for embedding)
            content_list_files = glob.glob(os.path.join(self.temp_dir, f"*_content_list.json"))
            for json_file in content_list_files:
                shutil.copy(json_file, save_dir)
                logging.info(f"Copied {json_file} to {save_dir}")
            
            # Copy other JSON and PDF files only if save_debug_files is enabled
            if self.save_debug_files:
                # Copy other JSON files (excluding content_list.json which was already copied)
                for json_file in glob.glob(os.path.join(self.temp_dir, "*.json")):
                    if "_content_list.json" not in json_file:
                        shutil.copy(json_file, save_dir)
                        logging.debug(f"Copied debug file {json_file} to {save_dir}")
                
                # Copy PDF debug files
                for pdf_file in glob.glob(os.path.join(self.temp_dir, "*.pdf")):
                    shutil.copy(pdf_file, save_dir)
                    logging.debug(f"Copied debug file {pdf_file} to {save_dir}")
                
            logging.info(f"Mineru response saved to {save_dir}")
            
        except Exception as e:
            logging.error(f"Error saving Mineru response: {e}")
    
    @classmethod
    def load_response(cls, save_dir):
        """Load a previously saved response."""
        meta_path = os.path.join(save_dir, "mistral_converter.json")
        markdown_path = os.path.join(save_dir, "markdown_mineru.md")
        
        if not os.path.exists(meta_path) or not os.path.exists(markdown_path):
            return None
        
        try:
            # Read metadata
            with open(meta_path, "r", encoding="utf-8") as f:
                metadata = json.load(f)
                
            # Verify this is a Mineru converter response
            if metadata.get("converter") != "MineruConverter":
                return None
            
            # Create a new converter instance
            try:
                converter = cls()
            except ImportError:
                logging.warning("Cannot initialize MineruConverter without magic_pdf, but will try to load saved response.")
                converter = DocumentToMarkdownConverter()
                converter.__class__ = cls
            
            # Read the markdown
            with open(markdown_path, "r", encoding="utf-8") as f:
                converter.markdown = f.read()
            
            # Create a simple response object with necessary info
            converter.response = SimpleNamespace()
            converter.response.pdf_name = metadata.get("pdf_name", "unknown")
            
            logging.info(f"Loaded Mineru response from {save_dir}")
            return converter
            
        except Exception as e:
            logging.error(f"Error loading Mineru response: {e}")
            return None
    
    def extract_images(self, save_dir, prefix=""):
        """Extract and save images from the conversion response."""
        logging.info("Extracting images from Mineru response...")
        
        # Check if temp image directory exists
        if not hasattr(self, 'response') or not self.response or not hasattr(self.response, 'temp_image_dir'):
            logging.warning("No temp image directory found in response")
            return {}
        
        # Create output directory if it doesn't exist
        os.makedirs(save_dir, exist_ok=True)
        
        saved_images = {}
        
        # Check if we already have images saved (from a previous run)
        existing_images = glob.glob(os.path.join(save_dir, "*.jpg")) + \
                         glob.glob(os.path.join(save_dir, "*.jpeg")) + \
                         glob.glob(os.path.join(save_dir, "*.png")) + \
                         glob.glob(os.path.join(save_dir, "*.gif"))
        
        if existing_images:
            logging.info(f"Found {len(existing_images)} existing images in {save_dir}")
            for img_path in existing_images:
                img_id = os.path.basename(img_path)
                
                # Add multiple mappings to handle different image reference formats
                # The key is how it might appear in the markdown, the value is the actual filename
                
                # Original path with images prefix (for old-style markdown)
                saved_images[f"images/{img_id}"] = img_id
                
                # Plain filename (for new-style markdown)
                saved_images[img_id] = img_id
                
                # With leading slash (for specific markdown formats)
                saved_images[f"/{img_id}"] = img_id
            return saved_images
        
        # Copy all images from temp directory directly to save_dir
        image_count = 0
        for img_path in glob.glob(os.path.join(self.response.temp_image_dir, "*.*")):
            # Only copy image files
            if img_path.lower().endswith(('.jpg', '.jpeg', '.png', '.gif')):
                img_filename = os.path.basename(img_path)
                dest_path = os.path.join(save_dir, img_filename)
                
                try:
                    # Copy the image
                    shutil.copy(img_path, dest_path)
                    
                    # Verify the image is valid
                    test_img = Image.open(dest_path)
                    test_img.close()
                    
                    # Add to saved images dictionary
                    # Check if the markdown is using a leading slash in image references
                    # This handles both formats:
                    # 1. ![](/filename.jpg) - with leading slash
                    # 2. ![](filename.jpg) - without leading slash
                    
                    # Original path with images prefix (for old-style markdown)
                    saved_images[f"images/{img_filename}"] = img_filename
                    
                    # Plain filename (for new-style markdown)
                    saved_images[img_filename] = img_filename
                    
                    # With leading slash (for specific markdown formats)
                    saved_images[f"/{img_filename}"] = img_filename
                    image_count += 1
                    
                except Exception as e:
                    logging.error(f"Error copying image {img_path}: {e}")
        
        logging.info(f"Extracted {image_count} images from Mineru response")
        return saved_images
