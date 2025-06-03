import os
import re
from PIL import Image
import io

class DocumentToMarkdownConverter:
    """Base class for PDF to Markdown converters with a common interface."""
    
    def __init__(self):
        """Initialize the converter."""
        self.response = None
        self.markdown = None
    
    @property
    def supports_images(self):
        """Whether this converter can extract images."""
        return False
    
    def convert(self, pdf_path):
        """Convert PDF to markdown.
        
        Args:
            pdf_path: Path to the PDF file
            
        Returns:
            Response object with conversion result
        """
        raise NotImplementedError("Subclasses must implement convert()")
    
    def save_response(self, save_dir):
        """Save the conversion response for potential reprocessing later."""
        raise NotImplementedError("Subclasses must implement save_response()")
    
    @classmethod
    def load_response(cls, save_dir):
        """Load a previously saved response."""
        raise NotImplementedError("Subclasses must implement load_response()")
    
    def extract_images(self, save_dir, prefix=""):
        """Extract and save images from the conversion response."""
        raise NotImplementedError("Subclasses must implement extract_images()")
    
    def get_markdown(self, saved_images=None):
        """Get the markdown text from the conversion.
        
        Args:
            saved_images: Optional dictionary of saved images to update references
                          Keys are image IDs as used in markdown, values are paths
        
        Returns:
            Markdown text as string with updated image references if saved_images is provided
        """
        if not saved_images:
            return self.markdown
            
        # If saved_images is provided, update the image references
        # Get the directory from the first image path by finding its parent directory
        first_image_path = list(saved_images.values())[0]
        save_dir = os.path.dirname(os.path.dirname(first_image_path))  # Go up one level from images/
        
        print(f"Updating markdown with {len(saved_images)} image references (save_dir: {save_dir})")
        updated_markdown = update_markdown_image_references(self.markdown, saved_images, save_dir)
        return updated_markdown


# Helper functions that work with any converter
def update_markdown_image_references(markdown, saved_images, save_dir):
    """Update markdown to reference the saved image files.
    
    The markdown_*.md files from converters already have normalized image references,
    so we just need to ensure they match our saved images exactly.
    """
    # Check if any images were saved
    if not saved_images:
        print("No images to update in markdown")
        return markdown
    
    # Debug: Print first 100 chars of markdown to see format
    print(f"Markdown starts with: {markdown[:100]}")
    
    # Print what images we have saved
    print(f"Saved images: {', '.join(saved_images.keys())}")
    
    # Expect unqualified image filenames (no directory paths)
    # This assumes the markdown_*.md files are already using plain filenames
    image_basenames = {}
    processed_basenames = set()  # Track which basenames we've already reported on
    
    for img_id, img_path in saved_images.items():
        basename = os.path.basename(img_id)
        image_basenames[basename] = img_path
        
        # Only check and report each basename once
        if basename not in processed_basenames:
            processed_basenames.add(basename)
            
            # Check for image references in all possible formats
            possible_refs = [
                basename,                # Plain filename: image.jpg
                f"images/{basename}",    # With images/ prefix: images/image.jpg
                f"/{basename}"           # With leading slash: /image.jpg
            ]
            
            found = False
            for ref in possible_refs:
                if ref in markdown:
                    print(f"Found reference to {basename} in markdown")
                    found = True
                    break
                    
            if not found:
                print(f"WARNING: Image {basename} was saved but not found in markdown")
    
    # Use the simplified image dictionary for updates
    updated_markdown = markdown
    
    # Find image references using direct string matching with basename
    for img_id in image_basenames.keys():
        # Find pattern like ![something](img-0.jpeg) or ![](img-0.jpeg)
        ref_pattern = f'![]({img_id})'
        if ref_pattern in updated_markdown:
            # Simple case - empty alt text
            print(f"Updating empty alt text reference to {img_id}")
            updated_markdown = updated_markdown.replace(ref_pattern, f'![{img_id}]({img_id})')
        
        # Find with any alt text
        import re
        pattern = r'!\[(.*?)\]\(' + re.escape(img_id) + r'\)'
        matches = re.findall(pattern, updated_markdown)
        if matches:
            print(f"Found {len(matches)} references to {img_id} with alt text")
    
    # Clean up invalid Unicode characters (surrogates) before writing to files
    def clean_unicode(text):
        """Remove or replace invalid Unicode surrogate pairs"""
        try:
            # First try to encode/decode to catch issues
            text.encode('utf-8')
            return text
        except UnicodeEncodeError:
            # Replace surrogates and other problematic characters
            import re
            # Remove surrogate pairs (0xD800-0xDFFF range)
            text = re.sub(r'[\ud800-\udfff]', '', text)
            return text
    
    # Clean both markdown texts before writing
    markdown = clean_unicode(markdown)
    updated_markdown = clean_unicode(updated_markdown)
    
    # Save a copy of the original markdown
    original_path = os.path.join(save_dir, "original_markdown.md")
    with open(original_path, "w", encoding="utf-8") as f:
        f.write(markdown)
    
    # Save the potentially updated markdown
    markdown_path = os.path.join(save_dir, "markdown_with_images.md")
    with open(markdown_path, "w", encoding="utf-8") as f:
        f.write(updated_markdown)
    
    # Check if any changes were made
    if markdown != updated_markdown:
        print("Markdown was updated with proper image references")
    else:
        print("No changes needed to markdown - references are already correct")
        
    # Also create a version with HTML img tags for better compatibility
    html_markdown = markdown
    for img_id in image_basenames.keys():
        # Use correct regex pattern for image replacement
        pattern = r'!\[(.*?)\]\(' + re.escape(img_id) + r'\)'
        html_img = f'<img src="{img_id}" alt="{img_id}" style="max-width:100%;">'
        html_markdown = re.sub(pattern, html_img, html_markdown)
    
    html_path = os.path.join(save_dir, "markdown_html_images.md")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_markdown)
    print(f"Created HTML version of markdown at {html_path}")
    
    return updated_markdown
