import logging
import os
import json
import base64
from mistralai import Mistral
from types import SimpleNamespace
from PIL import Image
import io
import glob
import time as import_time  # Added for timestamps

from document_converter_base import DocumentToMarkdownConverter

class MistralOCRConverter(DocumentToMarkdownConverter):
    """PDF to Markdown converter using Mistral OCR API."""
    
    @property
    def supports_images(self):
        """Mistral OCR supports image extraction."""
        return True
    
    def __init__(self, api_key=None):
        """Initialize the Mistral OCR converter.
        
        Args:
            api_key: Mistral API key (if None, will look for MISTRAL_API_KEY env var)
        """
        super().__init__()
        self.api_key = api_key or os.environ.get("MISTRAL_API_KEY")
        if not self.api_key:
            raise ValueError("Mistral API key is required. Set MISTRAL_API_KEY environment variable or pass api_key.")
        self.client = Mistral(api_key=self.api_key)
        
    def convert(self, pdf_path):
        """Convert a PDF to markdown using Mistral OCR.
        
        Args:
            pdf_path: Path to the PDF file
            
        Returns:
            Response object with markdown and images
        """
        logging.info(f"Processing PDF with Mistral OCR: {pdf_path}")
        client = self.client
            
        # Upload the PDF file
        logging.info(f"Uploading PDF file...")
        with open(pdf_path, "rb") as f:
            uploaded_file = client.files.upload(
                file={
                    "file_name": os.path.basename(pdf_path),
                    "content": f,
                },
                purpose="ocr",
            )
            
        # Get a signed URL for the uploaded file
        signed_url = client.files.get_signed_url(file_id=uploaded_file.id, expiry=1)
        
        # Make the OCR API call with include_image_base64=True parameter
        logging.info("Processing PDF with Mistral OCR API (this may take a few minutes)...")
        
        # Call the Mistral OCR API with the key parameter for image extraction
        self.response = client.ocr.process(
            model="mistral-ocr-latest",
            document={
                "type": "document_url",
                "document_url": signed_url.url,
            },
            include_image_base64=True  # This is the critical parameter for image extraction
        )
        
        # Count images in the response for logging
        image_count = sum(
            len(page.images) if hasattr(page, "images") else 0 
            for page in self.response.pages
        )
        logging.info(f"OCR response has {len(self.response.pages)} pages with {image_count} images")
        
        # Generate markdown from pages
        self.markdown = "\n".join(page.markdown for page in self.response.pages)
        return self.response
        
    def save_response(self, save_dir):
        """Save the OCR response for potential reprocessing later."""
        try:
            # Ensure directory exists
            os.makedirs(save_dir, exist_ok=True)
            
            # First try to access the raw response if available
            if hasattr(self.response, '_raw_response'):
                raw_data = self.response._raw_response
                logging.info(f"Saving raw OCR response data...")
                
                # Save raw response
                raw_path = os.path.join(save_dir, "raw_ocr_response.json")
                with open(raw_path, "w", encoding="utf-8") as f:
                    if isinstance(raw_data, str):
                        f.write(raw_data)
                    else:
                        json.dump(raw_data, f, indent=2)
                logging.info(f"Raw OCR response saved to {raw_path}")
                return
        except Exception as e:
            logging.warning(f"Could not save raw response: {e}")
        
        # If raw response is not available, create a custom serializable version
        try:
            logging.info(f"Creating serializable version of OCR response...")
            serializable_response = {"pages": []}
            
            for page_idx, page in enumerate(self.response.pages):
                page_data = {
                    "index": page.index,
                    "markdown": page.markdown,
                    "images": []
                }
                
                if hasattr(page, "dimensions"):
                    page_data["dimensions"] = {
                        "width": page.dimensions.width,
                        "height": page.dimensions.height,
                        "dpi": page.dimensions.dpi
                    }
                    
                if hasattr(page, "images") and page.images:
                    for img in page.images:
                        img_data = {
                            "id": img.id,
                            "top_left_x": img.top_left_x,
                            "top_left_y": img.top_left_y,
                            "bottom_right_x": img.bottom_right_x,
                            "bottom_right_y": img.bottom_right_y
                        }
                        
                        # Save base64 data separately to avoid huge JSON files
                        if hasattr(img, "base64"):
                            img_base64_path = os.path.join(save_dir, f"{img.id}.base64")
                            with open(img_base64_path, "w") as f:
                                f.write(img.base64)
                            img_data["base64_path"] = img_base64_path
                        
                        page_data["images"].append(img_data)
                
                serializable_response["pages"].append(page_data)
            
            # Save the serializable response
            output_path = os.path.join(save_dir, "ocr_response.json")
            with open(output_path, "w", encoding="utf-8") as f:
                json.dump(serializable_response, f, indent=2)
            logging.info(f"OCR response saved to {output_path}")
            
            # Save a metadata file with timestamp
            meta_path = os.path.join(save_dir, "mistral_converter.json")
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump({
                    "converter": "MistralOCRConverter",
                    "has_images": True,
                    "timestamp": import_time.strftime("%Y-%m-%d %H:%M:%S"),
                    "page_count": len(self.response.pages),
                    "image_count": sum(1 for page in self.response.pages 
                                      for img in (page.images if hasattr(page, "images") else []))
                }, f, indent=2)
            
        except Exception as e:
            logging.error(f"Error saving OCR response: {e}")
    
    @classmethod
    def load_response(cls, save_dir):
        """Load a previously saved OCR response."""
        meta_path = os.path.join(save_dir, "mistral_converter.json")
        response_path = os.path.join(save_dir, "ocr_response.json")
        raw_path = os.path.join(save_dir, "raw_ocr_response.json")
        
        if not os.path.exists(meta_path) or (not os.path.exists(response_path) and not os.path.exists(raw_path)):
            return None
        
        try:
            # Create a new converter instance
            try:
                converter = cls()
            except ValueError:
                logging.warning("Cannot initialize MistralOCRConverter without API key, but will try to load saved response.")
                converter = DocumentToMarkdownConverter()
                converter.__class__ = cls
            
            # Try to load the response
            if os.path.exists(response_path):
                with open(response_path, "r", encoding="utf-8") as f:
                    response_data = json.load(f)
                
                # Create a namespace object mimicking the original response
                response = SimpleNamespace()
                response.pages = []
                all_markdown = []
                
                for page_data in response_data["pages"]:
                    page = SimpleNamespace()
                    page.index = page_data["index"]
                    page.markdown = page_data["markdown"]
                    all_markdown.append(page.markdown)
                    
                    if "dimensions" in page_data:
                        page.dimensions = SimpleNamespace()
                        page.dimensions.width = page_data["dimensions"]["width"]
                        page.dimensions.height = page_data["dimensions"]["height"]
                        page.dimensions.dpi = page_data["dimensions"]["dpi"]
                    
                    page.images = []
                    for img_data in page_data.get("images", []):
                        img = SimpleNamespace()
                        img.id = img_data["id"]
                        img.top_left_x = img_data["top_left_x"]
                        img.top_left_y = img_data["top_left_y"]
                        img.bottom_right_x = img_data["bottom_right_x"]
                        img.bottom_right_y = img_data["bottom_right_y"]
                        
                        # Load base64 data if available
                        if "base64_path" in img_data and os.path.exists(img_data["base64_path"]):
                            with open(img_data["base64_path"], "r") as f:
                                img.base64 = f.read()
                        else:
                            img.base64 = None
                        
                        page.images.append(img)
                    
                    response.pages.append(page)
                
                converter.response = response
                converter.markdown = "\n".join(all_markdown)
                logging.info(f"Loaded OCR response from {response_path} with {len(response.pages)} pages")
                return converter
            
            # Fall back to raw response if available (TODO: implement this if needed)
            return None
        
        except Exception as e:
            logging.error(f"Error loading OCR response: {e}")
            return None
    
    def extract_images(self, save_dir, prefix=""):
        """Extract and save images from the OCR response."""
        logging.info("Extracting images from OCR response...")
        if not self.response or not hasattr(self.response, "pages"):
            logging.warning("No OCR response available")
            return {}
        
        # Create output directory if it doesn't exist
        os.makedirs(save_dir, exist_ok=True)
        
        saved_images = {}
        image_index = 0
        
        # Check if we already have images saved (from a previous run)
        existing_images = glob.glob(os.path.join(save_dir, "*.jpg")) + \
                         glob.glob(os.path.join(save_dir, "*.jpeg")) + \
                         glob.glob(os.path.join(save_dir, "*.png"))
        
        if existing_images:
            logging.info(f"Found {len(existing_images)} existing images in {save_dir}")
            for img_path in existing_images:
                img_id = os.path.basename(img_path)
                saved_images[img_id] = img_id
            return saved_images
        
        # Process each page for images
        for page_idx, page in enumerate(self.response.pages):
            if not hasattr(page, "images") or not page.images:
                continue
                
            logging.debug(f"Processing {len(page.images)} images from page {page_idx+1}")
            
            for img_idx, img in enumerate(page.images):
                # Get the base64 data from the image_base64 attribute
                if hasattr(img, "image_base64") and img.image_base64:
                    base64_data = img.image_base64
                    
                    # Handle the data URI format: "data:image/jpeg;base64,DATA"
                    if "base64," in base64_data:
                        prefix_end = base64_data.find("base64,") + 7
                        base64_data = base64_data[prefix_end:]
                    
                    # Get the image ID
                    img_id = img.id if hasattr(img, "id") else f"img-{image_index}.jpeg"
                    
                    try:
                        # Decode the base64 image data
                        img_data = base64.b64decode(base64_data)
                        
                        # Save the image
                        img_path = os.path.join(save_dir, img_id)
                        with open(img_path, "wb") as f:
                            f.write(img_data)
                        
                        # Verify the image is valid
                        test_img = Image.open(img_path)
                        test_img.close()
                        
                        # Add to saved images dictionary
                        saved_images[img_id] = img_id
                        image_index += 1
                        logging.debug(f"Saved image {img_id}")
                    except Exception as e:
                        logging.error(f"Error saving image {img_id}: {e}")
        
        logging.info(f"Extracted {image_index} images from OCR response")
        return saved_images
    
