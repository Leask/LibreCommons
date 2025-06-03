import logging
import os
import json
from types import SimpleNamespace
import time as import_time

from document_converter_base import DocumentToMarkdownConverter

class MarkItDownConverter(DocumentToMarkdownConverter):
    """PDF to Markdown converter using MarkItDown.
    
    This converter doesn't support image extraction directly,
    but MarkItDown does extract images in its own format.
    """
    
    @property
    def supports_images(self):
        """MarkItDown may support images but we don't extract them directly."""
        return False
    
    def __init__(self, enable_plugins=False):
        """Initialize the MarkItDown converter.
        
        Args:
            enable_plugins: Whether to enable MarkItDown plugins
        """
        super().__init__()
        self.enable_plugins = enable_plugins
        # Check if required libraries are installed
        try:
            from markitdown import MarkItDown
        except ImportError as e:
            raise ImportError(f"Required package not found: {e}. Please install markitdown.")
        
        self.md = MarkItDown(enable_plugins=self.enable_plugins)
    
    def convert(self, pdf_path):
        """Convert a PDF to markdown using MarkItDown.
        
        Args:
            pdf_path: Path to the PDF file
            
        Returns:
            Response object with markdown content
        """
        try:
            logging.info(f"Processing PDF with MarkItDown: {pdf_path}")
            
            # Convert PDF to Markdown using MarkItDown
            result = self.md.convert(pdf_path)
            
            # Get the markdown content
            self.markdown = result.text_content
            
            # Create a simple response object to maintain consistency with other converters
            self.response = SimpleNamespace()
            self.response.pages = [SimpleNamespace(markdown=self.markdown, index=0, images=[])]
            
            return self.response
        except Exception as e:
            logging.error(f"Error converting PDF with MarkItDown: {e}")
            raise
    
    def save_response(self, save_dir):
        """Save the conversion result.
        
        Args:
            save_dir: Directory to save the response
        """
        if not self.markdown:
            raise ValueError("No conversion result to save. Call convert() first.")
        
        os.makedirs(save_dir, exist_ok=True)
        
        # Save just the markdown text
        markdown_path = os.path.join(save_dir, "markitdown_markdown.md")
        with open(markdown_path, "w", encoding="utf-8") as f:
            f.write(self.markdown)
        
        # Save a simple metadata file
        meta_path = os.path.join(save_dir, "markitdown_converter.json")
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump({
                "converter": "MarkItDownConverter",
                "enable_plugins": self.enable_plugins,
                "has_images": False,
                "timestamp": import_time.strftime("%Y-%m-%d %H:%M:%S")
            }, f, indent=2)
        
        logging.info(f"Saved conversion result to {markdown_path}")
    
    @classmethod
    def load_response(cls, save_dir):
        """Load a previously saved conversion result.
        
        Args:
            save_dir: Directory containing the saved response
            
        Returns:
            An instance of the converter with loaded response or None
        """
        meta_path = os.path.join(save_dir, "markitdown_converter.json")
        markdown_path = os.path.join(save_dir, "markitdown_markdown.md")
        
        if not os.path.exists(meta_path) or not os.path.exists(markdown_path):
            return None
        
        try:
            # Load metadata to get enable_plugins setting
            with open(meta_path, "r", encoding="utf-8") as f:
                metadata = json.load(f)
            enable_plugins = metadata.get("enable_plugins", False)
            
            # Load markdown content
            with open(markdown_path, "r", encoding="utf-8") as f:
                markdown_text = f.read()
            
            # Create new converter instance
            converter = cls(enable_plugins=enable_plugins)
            converter.markdown = markdown_text
            
            # Create simple response object
            converter.response = SimpleNamespace()
            converter.response.pages = [SimpleNamespace(markdown=markdown_text, index=0, images=[])]
            
            logging.info(f"Loaded conversion result from {markdown_path}")
            return converter
        except Exception as e:
            logging.error(f"Error loading conversion result: {e}")
            return None
    
    def extract_images(self, save_dir, prefix=""):
        """Extract images (stub implementation - we don't directly extract images).
        
        Args:
            save_dir: Directory to save images
            prefix: Optional prefix for image filenames
            
        Returns:
            Empty dictionary (no images)
        """
        logging.info("Image extraction not directly supported by MarkItDownConverter")
        return {}
