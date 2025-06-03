import logging
import os
import json
from types import SimpleNamespace
import time as import_time

from document_converter_base import DocumentToMarkdownConverter

class PypandocPDFConverter(DocumentToMarkdownConverter):
    """PDF to Markdown converter using pdf2docx and pypandoc.
    
    This converter doesn't support image extraction, only text conversion.
    """
    
    @property
    def supports_images(self):
        """Pypandoc does not support image extraction."""
        return False
    
    def __init__(self):
        """Initialize the Pypandoc PDF converter."""
        super().__init__()
        # Check if required libraries are installed
        try:
            import pdf2docx
            import pypandoc
        except ImportError as e:
            raise ImportError(f"Required package not found: {e}. Please install pdf2docx and pypandoc_binary.")
    
    def convert(self, pdf_path):
        """Convert a PDF to markdown using pdf2docx and pypandoc.
        
        Args:
            pdf_path: Path to the PDF file
            
        Returns:
            Response object with markdown content
        """
        import pdf2docx
        import pypandoc
        from pdf2docx import Converter
        
        # Create temporary docx file
        base_name = os.path.splitext(os.path.basename(pdf_path))[0]
        temp_dir = os.path.dirname(pdf_path) or "."
        docx_path = os.path.join(temp_dir, f"{base_name}_temp.docx")
        
        logging.info(f"Converting PDF to DOCX: {pdf_path} -> {docx_path}")
        
        try:
            # Convert PDF to DOCX
            cv = Converter(pdf_path)
            cv.convert(docx_path, 
                      infer_table_structure=True,  # Preserve table structure
                      use_text_flow=True,          # Maintain logical text flow
                      line_tol=2,                  # Fine-tune table line detection
                      joint_tol=2)                 # Fine-tune table joint detection
            cv.close()
            
            # Convert DOCX to Markdown
            logging.info(f"Converting DOCX to Markdown")
            extra_args = ['--columns=1000', '--wrap=preserve']  # Widen tables, preserve wrapping
            self.markdown = pypandoc.convert_file(docx_path, 'md', extra_args=extra_args)
            
            # Create a simple response object
            self.response = SimpleNamespace()
            self.response.pages = [SimpleNamespace(markdown=self.markdown, index=0, images=[])]
            
            # Clean up temporary file
            if os.path.exists(docx_path):
                os.remove(docx_path)
                logging.info(f"Removed temporary file: {docx_path}")
            
            return self.response
            
        except Exception as e:
            logging.error(f"Error converting PDF: {e}")
            if os.path.exists(docx_path):
                os.remove(docx_path)
            raise
    
    def save_response(self, save_dir):
        """Save the conversion result (markdown only, no complex response).
        
        Args:
            save_dir: Directory to save the response
        """
        if not self.markdown:
            raise ValueError("No conversion result to save. Call convert() first.")
        
        os.makedirs(save_dir, exist_ok=True)
        
        # Save just the markdown text
        markdown_path = os.path.join(save_dir, "pypandoc_markdown.md")
        with open(markdown_path, "w", encoding="utf-8") as f:
            f.write(self.markdown)
        
        # Save a simple metadata file
        meta_path = os.path.join(save_dir, "pypandoc_converter.json")
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump({
                "converter": "PypandocPDFConverter",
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
        meta_path = os.path.join(save_dir, "pypandoc_converter.json")
        markdown_path = os.path.join(save_dir, "pypandoc_markdown.md")
        
        if not os.path.exists(meta_path) or not os.path.exists(markdown_path):
            return None
        
        try:
            with open(markdown_path, "r", encoding="utf-8") as f:
                markdown_text = f.read()
            
            # Create new converter instance
            converter = cls()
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
        """Extract images (stub implementation - this converter doesn't support images).
        
        Args:
            save_dir: Directory to save images
            prefix: Optional prefix for image filenames
            
        Returns:
            Empty dictionary (no images)
        """
        logging.info("Image extraction not supported by PypandocPDFConverter")
        return {}
