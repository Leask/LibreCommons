import logging
import os
import requests
import json
import re
import base64
from PIL import Image
import io

def download_pdf(arxiv_id, output_dir):
    """Download a PDF from arXiv and save it to the specified directory.
    
    Args:
        arxiv_id: The arXiv ID of the paper
        output_dir: Directory to save the PDF
        
    Returns:
        Path to the downloaded PDF file
    """
    # Ensure the output directory exists
    os.makedirs(output_dir, exist_ok=True)
    
    # Construct PDF URL
    pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"
    
    # Define save path
    save_path = os.path.join(output_dir, f"{arxiv_id}.pdf")
    
    # Check if PDF already exists
    if os.path.exists(save_path):
        logging.info(f"PDF already exists at {save_path}")
        return save_path
    
    logging.info(f"Downloading PDF from {pdf_url}...")
    response = requests.get(pdf_url)
    
    if response.status_code == 200:
        # Check if the content is actually a PDF
        if response.headers.get('Content-Type', '').lower() in ['application/pdf', 'binary/octet-stream'] or response.content[:4] == b'%PDF':
            with open(save_path, "wb") as f:
                f.write(response.content)
            logging.info(f"Successfully downloaded PDF to {save_path}")
            return save_path
        else:
            raise ValueError(f"Downloaded content is not a PDF (Content-Type: {response.headers.get('Content-Type')})")
    else:
        raise ValueError(f"Failed to download PDF: status code {response.status_code}")

def extract_arxiv_id(url):
    """Extract the arXiv ID from the URL."""
    # Handle URLs like https://arxiv.org/abs/1706.03762
    abs_match = re.search(r'arxiv\.org/abs/([0-9v.]+)', url)
    if abs_match:
        return abs_match.group(1)
    
    # Handle URLs like https://arxiv.org/pdf/1706.03762.pdf
    pdf_match = re.search(r'arxiv\.org/pdf/([0-9v.]+)(\.pdf)?', url)
    if pdf_match:
        return pdf_match.group(1)
    
    # Handle URLs with direct PDF downloads
    parts = url.split('/')
    if len(parts) > 0:
        filename = parts[-1]
        if filename.endswith('.pdf'):
            return filename[:-4]  # Remove ".pdf"
    
    raise ValueError("Could not extract arXiv ID from URL")

def setup_output_dirs(arxiv_id, base_dir=None):
    """Create output directories for artifacts."""
    if base_dir:
        save_dir = os.path.join(base_dir, f"artifacts_{arxiv_id}")
    else:
        save_dir = f"artifacts_{arxiv_id}"
        
    os.makedirs(save_dir, exist_ok=True)
    
    # resized_dir will be created by the specific embedder if needed
    
    return save_dir

def save_json(data, filepath):
    """Save data as JSON to the specified filepath."""
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    logging.info(f"Saved JSON to {filepath}")

def load_json(filepath):
    """Load JSON data from the specified filepath."""
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logging.error(f"Error loading JSON from {filepath}: {e}")
        return None

def update_markdown_image_references(markdown_text, image_map, save_dir):
    """Update markdown to reference local image files."""
    # Original markdown
    original_path = os.path.join(save_dir, "original_markdown.md")
    with open(original_path, "w", encoding="utf-8") as f:
        f.write(markdown_text)
    
    # Create a version with markdown image links
    markdown_with_images = markdown_text
    for img_id, filename in image_map.items():
        # Replace base64 image references with file references
        pattern = r'(!\[.*?\]\(data:image/(png|jpeg);base64,.*?\))'
        if re.search(pattern, markdown_with_images):
            markdown_with_images = re.sub(pattern, f'![{img_id}]({img_id})', markdown_with_images, 1)
    
    # Check if references were already in the markdown
    if markdown_with_images == markdown_text:
        logging.info("No changes needed to markdown - references are already correct")
    else:
        logging.info(f"Updated {len(image_map)} image references in markdown")
    
    # Save the markdown with image references
    markdown_images_path = os.path.join(save_dir, "markdown_with_images.md")
    with open(markdown_images_path, "w", encoding="utf-8") as f:
        f.write(markdown_with_images)
    
    # Create HTML version with img tags
    html_images = markdown_with_images
    for img_id in image_map.keys():
        # Replace markdown image syntax with HTML img tag
        html_images = html_images.replace(f'![{img_id}]({img_id})', 
                                         f'<img src="{img_id}" alt="{img_id}" style="max-width:100%;">')
    
    # Save HTML version
    html_path = os.path.join(save_dir, "markdown_html_images.md")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_images) 
