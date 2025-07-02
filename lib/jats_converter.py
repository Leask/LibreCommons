# Based on https://github.com/Intelligent-Internet/pdf-embedding-exploration

import logging
import os
import json
import time
from lib.document_converter_base import DocumentToMarkdownConverter
from types import SimpleNamespace
import xml.etree.ElementTree as ET
from typing import List, Dict, Tuple, Optional
import re
from dataclasses import dataclass


@dataclass
class FigureInfo:
    """Information about a figure in the document."""
    figure_id: str
    label: str  # e.g., "Figure 1"
    caption: str
    position_in_text: Optional[int] = None  # Approximate position where first referenced


class JATSTextExtractor:
    """
    Extracts structured text from JATS XML documents.

    Provides clean, contiguous main text and separate access to abstracts,
    figure captions, and other document components.
    """

    def __init__(self, xml_file_path: str):
        self.xml_file_path = xml_file_path
        self.tree = None
        self.root = None

        # Document components
        self.title = ""
        self.abstract = ""
        self.main_text = ""
        self.figure_captions: List[str] = []
        self.figures: List[FigureInfo] = []
        self.keywords: List[str] = []

        # Section information (for reference)
        self.sections: List[Dict] = []  # [{'title': str, 'type': str, 'start_pos': int, 'end_pos': int}]

        # Parse the document
        self._parse_document()

    def _parse_document(self):
        """Parse the JATS XML document and populate all components."""
        try:
            self.tree = ET.parse(self.xml_file_path)
            self.root = self.tree.getroot()
        except ET.ParseError as e:
            raise ValueError(f"Invalid XML file: {e}")

        self._extract_title()
        self._extract_abstract()
        self._extract_keywords()
        self._extract_figures()
        self._extract_main_text()  # Now figures are available for reference in main text
        self._extract_introduction_conclusion()  # Extract Introduction and Conclusion sections
        self._find_figure_positions()

    def _extract_title(self):
        """Extract the article title."""
        title_elem = self.root.find('.//article-title')
        if title_elem is not None:
            self.title = self._clean_text(self._extract_text_content(title_elem))

    def _extract_abstract(self):
        """Extract the abstract text."""
        abstract_elem = self.root.find('.//abstract')
        if abstract_elem is not None:
            # Get all paragraphs in abstract
            paragraphs = []
            for p in abstract_elem.findall('.//p'):
                para_text = self._clean_text(self._extract_text_content(p))
                if para_text:
                    paragraphs.append(para_text)

            self.abstract = '\n\n'.join(paragraphs) if paragraphs else ""

    def _extract_keywords(self):
        """Extract keywords if available."""
        kwd_group = self.root.find('.//kwd-group')
        if kwd_group is not None:
            for kwd in kwd_group.findall('.//kwd'):
                keyword = self._clean_text(self._extract_text_content(kwd))
                if keyword:
                    self.keywords.append(keyword)

    def _extract_figures(self):
        """Extract all figure information."""
        figures = self.root.findall('.//fig')

        for fig in figures:
            fig_id = fig.get('id', '')

            # Extract figure label (e.g., "Figure 1")
            label_elem = fig.find('.//label')
            label = self._clean_text(self._extract_text_content(label_elem)) if label_elem is not None else ''

            # Extract caption text
            caption_elem = fig.find('.//caption')
            caption = ""
            if caption_elem is not None:
                # Get all paragraphs in caption
                caption_paragraphs = []
                for p in caption_elem.findall('.//p'):
                    para_text = self._clean_text(self._extract_text_content(p))
                    if para_text:
                        caption_paragraphs.append(para_text)
                caption = '\n'.join(caption_paragraphs)

            if caption:  # Only add if we have caption text
                figure_info = FigureInfo(
                    figure_id=fig_id,
                    label=label,
                    caption=caption
                )
                self.figures.append(figure_info)
                self.figure_captions.append(caption)

    def _extract_main_text(self):
        """Extract the main body text as contiguous, readable text."""
        body = self.root.find('.//body')
        if body is None:
            return

        text_parts = []
        current_pos = 0

        # Process sections in order
        sections = body.findall('.//sec')

        for section in sections:
            section_start = current_pos

            # Get section title and type
            title_elem = section.find('./title')
            section_title = self._clean_text(self._extract_text_content(title_elem)) if title_elem is not None else ''
            section_type = section.get('sec-type', 'section')

            # Extract section content
            section_paragraphs = []

            # Add section title if present
            if section_title:
                section_paragraphs.append(section_title)

            # Extract all paragraphs, avoiding nested sections
            for p in section.findall('.//p'):
                # Skip paragraphs that are inside nested sections
                if not self._is_in_nested_section(p, section):
                    para_text = self._clean_text(self._extract_text_content(p))
                    if para_text:
                        section_paragraphs.append(para_text)

            if section_paragraphs:
                section_text = '\n\n'.join(section_paragraphs)
                text_parts.append(section_text)

                section_end = current_pos + len(section_text)
                self.sections.append({
                    'title': section_title,
                    'type': section_type,
                    'start_pos': section_start,
                    'end_pos': section_end
                })
                current_pos = section_end + 2  # +2 for double newline separator

        self.main_text = '\n\n'.join(text_parts)

    def _extract_introduction_conclusion(self):
        """Extract Introduction and Conclusion sections from body as separate attributes."""
        self.introduction = ""
        self.conclusion = ""

        # Extract body sections (first level only)
        body = self.root.find('.//body')
        if body is not None:
            # Get direct child sections (first level)
            first_level_sections = body.findall('./sec')
            for sec in first_level_sections:
                title_elem = sec.find('./title')
                if title_elem is not None:
                    title_text = self._clean_text(self._extract_text_content(title_elem))
                    if title_text:
                        title_lower = title_text.lower()

                        # Check for Introduction
                        if 'introduction' in title_lower:
                            content_parts = []
                            for p in sec.findall('.//p'):
                                if not self._is_in_nested_section(p, sec):
                                    para_text = self._clean_text(self._extract_text_content(p))
                                    if para_text:
                                        content_parts.append(para_text)
                            if content_parts:
                                self.introduction = '\n\n'.join(content_parts)

                        # Check for Conclusion
                        elif 'conclusion' in title_lower:
                            content_parts = []
                            for p in sec.findall('.//p'):
                                if not self._is_in_nested_section(p, sec):
                                    para_text = self._clean_text(self._extract_text_content(p))
                                    if para_text:
                                        content_parts.append(para_text)
                            if content_parts:
                                self.conclusion = '\n\n'.join(content_parts)

    def _is_in_nested_section(self, paragraph, parent_section):
        """Check if paragraph is inside a nested section within parent_section."""
        # Simple check: if paragraph has 'sec' ancestors between it and parent_section
        # This is a simplified implementation - in practice, you might need more sophisticated logic
        return False  # For now, include all paragraphs

    def _extract_text_content(self, elem) -> str:
        """Extract clean text content from an element, handling inline formatting."""
        if elem is None:
            return ""

        text_parts = []

        # Add text before first child
        if elem.text:
            text_parts.append(elem.text)

        # Process child elements
        for child in elem:
            if child.tag == 'xref' and child.get('ref-type') == 'fig':
                # Handle figure references - add inline position markers
                rid = child.get('rid', '')
                ref_text = child.text or ''

                # Create a clear figure position marker
                if ref_text:
                    marker = f"[FIGURE: {ref_text}]"
                elif rid:
                    # Try to find the figure label from our extracted figures
                    fig_label = None
                    if hasattr(self, 'figures'):
                        for fig in self.figures:
                            if fig.figure_id == rid:
                                fig_label = fig.label
                                break
                    marker = f"[FIGURE: {fig_label or rid}]"
                else:
                    marker = "[FIGURE]"

                text_parts.append(marker)
            elif child.tag in ['italic', 'bold', 'sub', 'sup', 'underline']:
                # Preserve formatted text content
                text_parts.append(self._extract_text_content(child))
            elif child.tag == 'list':
                # Handle lists properly
                list_text = self._extract_list_content(child)
                text_parts.append(list_text)
            else:
                # Recursively extract from other elements
                text_parts.append(self._extract_text_content(child))

            # Add tail text
            if child.tail:
                text_parts.append(child.tail)

        return ''.join(text_parts)

    def _extract_list_content(self, list_elem) -> str:
        """Extract content from list elements with proper formatting."""
        items = []
        for item in list_elem.findall('.//list-item'):
            item_text = self._extract_text_content(item)
            if item_text.strip():
                items.append(f"• {item_text.strip()}")
        return '\n'.join(items)

    def _clean_text(self, text: str) -> str:
        """Clean and normalize text."""
        if not text:
            return ""

        # Remove excessive whitespace
        text = re.sub(r'\s+', ' ', text)

        # Remove leading/trailing whitespace
        text = text.strip()

        return text

    def _find_figure_positions(self):
        """Find approximate positions where figures are first referenced in main text."""
        for figure in self.figures:
            # Look for references to this figure
            patterns = [
                figure.label,  # e.g., "Figure 1"
                f"Fig. {figure.label.split()[-1]}" if figure.label else "",  # e.g., "Fig. 1"
                figure.figure_id  # The actual ID
            ]

            earliest_pos = None
            for pattern in patterns:
                if pattern:
                    match = re.search(re.escape(pattern), self.main_text, re.IGNORECASE)
                    if match:
                        pos = match.start()
                        if earliest_pos is None or pos < earliest_pos:
                            earliest_pos = pos

            figure.position_in_text = earliest_pos

    # Public API methods

    def get_title(self) -> str:
        """Get the article title."""
        return self.title

    def get_abstract(self) -> str:
        """Get the abstract text."""
        return self.abstract

    def get_main_text(self) -> str:
        """Get the complete main text as contiguous, readable content."""
        return self.main_text

    def get_figure_captions(self) -> List[str]:
        """Get figure captions as a list of strings."""
        return self.figure_captions.copy()

    def get_figures(self) -> List[FigureInfo]:
        """Get detailed figure information including labels and positions."""
        return self.figures.copy()

    def get_keywords(self) -> List[str]:
        """Get keywords if available."""
        return self.keywords.copy()

    def get_sections(self) -> List[Dict]:
        """Get section information with positions in main text."""
        return self.sections.copy()

    def get_introduction(self) -> str:
        """Get Introduction section content."""
        return getattr(self, 'introduction', '')

    def get_conclusion(self) -> str:
        """Get Conclusion section content."""
        return getattr(self, 'conclusion', '')

    def get_document_info(self) -> Dict:
        """Get summary information about the document."""
        return {
            'title': self.title,
            'has_abstract': bool(self.abstract),
            'abstract_length': len(self.abstract),
            'main_text_length': len(self.main_text),
            'num_figures': len(self.figures),
            'num_sections': len(self.sections),
            'keywords': self.keywords,
            'sections': [s.get('title', s.get('type', '[SECTION]')) for s in self.sections]
        }

    def get_full_text(self) -> str:
        """Get title + abstract + main text as one continuous document."""
        parts = []

        if self.title:
            parts.append(self.title)

        if self.abstract:
            parts.append(self.abstract)

        if self.main_text:
            parts.append(self.main_text)

        return '\n\n'.join(parts)


class JatsConverter(DocumentToMarkdownConverter):
    """JATS XML to text converter with extended academic document functionality."""

    @property
    def supports_images(self):
        """JATS documents reference figures but don't contain embedded images."""
        return False

    def __init__(self):
        """Initialize the JATS converter."""
        super().__init__()
        self.extractor = None
        self._extended_data = {}

    def convert(self, xml_path):
        """Convert a JATS XML file to structured text.

        Args:
            xml_path: Path to the JATS .nxml file

        Returns:
            Response object with conversion result
        """
        logging.info(f"Processing JATS XML with JatsConverter: {xml_path}")

        # Verify the XML file exists
        if not os.path.exists(xml_path):
            raise FileNotFoundError(f"JATS XML file not found: {xml_path}")

        try:
            # Create the extractor and parse the document
            self.extractor = JATSTextExtractor(xml_path)

            # Set the markdown to the full text (title + abstract + main text)
            self.markdown = self.extractor.get_full_text()

            # Store extended data for JATS-specific functionality
            self._extended_data = {
                'title': self.extractor.get_title(),
                'abstract': self.extractor.get_abstract(),
                'main_text': self.extractor.get_main_text(),
                'figure_captions': self.extractor.get_figure_captions(),
                'figures': self.extractor.get_figures(),
                'keywords': self.extractor.get_keywords(),
                'sections': self.extractor.get_sections(),
                'introduction': self.extractor.get_introduction(),
                'conclusion': self.extractor.get_conclusion(),
                'document_info': self.extractor.get_document_info()
            }

            # for debug only
            # print(self._extended_data)

            # Create response object
            self.response = SimpleNamespace()
            self.response.xml_path = xml_path
            self.response.extractor = self.extractor
            self.response.extended_data = self._extended_data

            logging.info(f"Successfully converted JATS XML: {self._extended_data['document_info']}")

            return self.response

        except Exception as e:
            logging.error(f"Error in JATS conversion: {e}")
            raise

    def save_response(self, save_dir):
        """Save the conversion response for potential reprocessing later."""
        try:
            # Ensure directory exists
            os.makedirs(save_dir, exist_ok=True)

            if not hasattr(self, 'response') or not self.response:
                logging.warning("No JATS response to save")
                return

            # Save metadata
            meta_path = os.path.join(save_dir, "jats_converter.json")
            with open(meta_path, "w", encoding="utf-8") as f:
                # Create serializable version of extended data
                serializable_data = self._extended_data.copy()
                # Convert FigureInfo objects to dictionaries
                if 'figures' in serializable_data:
                    serializable_data['figures'] = [
                        {
                            'figure_id': fig.figure_id,
                            'label': fig.label,
                            'caption': fig.caption,
                            'position_in_text': fig.position_in_text
                        }
                        for fig in serializable_data['figures']
                    ]

                json.dump({
                    "converter": "JatsConverter",
                    "has_images": False,
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "xml_path": self.response.xml_path,
                    "extended_data": serializable_data
                }, f, indent=2)

            # Save the full markdown text
            markdown_path = os.path.join(save_dir, "jats_full_text.md")
            with open(markdown_path, "w", encoding="utf-8") as f:
                f.write(self.markdown or "")

            # Only save individual components if there are figure captions or keywords
            # (since title+abstract+main_text are already in the full text file)
            keywords = self._extended_data.get('keywords', [])
            if keywords:
                keywords_path = os.path.join(save_dir, "keywords.txt")
                with open(keywords_path, "w", encoding="utf-8") as f:
                    f.write('\n'.join(keywords))

            # Save figure captions separately (useful for reference)
            figure_captions = self._extended_data.get('figure_captions', [])
            if figure_captions:
                captions_path = os.path.join(save_dir, "figure_captions.md")
                with open(captions_path, "w", encoding="utf-8") as f:
                    for i, caption in enumerate(figure_captions, 1):
                        f.write(f"## Figure {i}\n\n{caption}\n\n")

            # Save sections information (useful for analysis)
            sections = self._extended_data.get('sections', [])
            if sections:
                sections_path = os.path.join(save_dir, "sections_info.json")
                with open(sections_path, "w", encoding="utf-8") as f:
                    json.dump(sections, f, indent=2)

            logging.info(f"JATS response saved to {save_dir}")

        except Exception as e:
            logging.error(f"Error saving JATS response: {e}")

    @classmethod
    def load_response(cls, save_dir):
        """Load a previously saved response."""
        meta_path = os.path.join(save_dir, "jats_converter.json")
        markdown_path = os.path.join(save_dir, "jats_full_text.md")

        if not os.path.exists(meta_path) or not os.path.exists(markdown_path):
            return None

        try:
            # Read metadata
            with open(meta_path, "r", encoding="utf-8") as f:
                metadata = json.load(f)

            # Verify this is a JATS converter response
            if metadata.get("converter") != "JatsConverter":
                return None

            # Create a new converter instance
            converter = cls()

            # Read the markdown
            with open(markdown_path, "r", encoding="utf-8") as f:
                converter.markdown = f.read()

            # Restore extended data
            converter._extended_data = metadata.get("extended_data", {})

            # Convert figure dictionaries back to FigureInfo objects
            if 'figures' in converter._extended_data:
                converter._extended_data['figures'] = [
                    FigureInfo(
                        figure_id=fig['figure_id'],
                        label=fig['label'],
                        caption=fig['caption'],
                        position_in_text=fig['position_in_text']
                    )
                    for fig in converter._extended_data['figures']
                ]

            # Create a simple response object
            converter.response = SimpleNamespace()
            converter.response.xml_path = metadata.get("xml_path", "unknown")
            converter.response.extended_data = converter._extended_data

            logging.info(f"Loaded JATS response from {save_dir}")
            return converter

        except Exception as e:
            logging.error(f"Error loading JATS response: {e}")
            return None

    def extract_images(self, save_dir, prefix=""):
        """JATS documents don't contain embedded images, so this returns empty."""
        logging.info("JATS documents don't contain embedded images - figure references are preserved in text")
        return {}

    def get_markdown(self, saved_images=None):
        """Get the markdown text (full document text) from the conversion."""
        # For JATS, saved_images is not relevant since we don't have embedded images
        return self.markdown

    # Extended JATS-specific functionality

    def get_title(self) -> str:
        """Get the article title."""
        return self._extended_data.get('title', '')

    def get_abstract(self) -> str:
        """Get the abstract text."""
        return self._extended_data.get('abstract', '')

    def get_main_text(self) -> str:
        """Get only the main body text (without title and abstract)."""
        return self._extended_data.get('main_text', '')

    def get_figure_captions(self) -> List[str]:
        """Get figure captions as a list of strings."""
        return self._extended_data.get('figure_captions', []).copy()

    def get_figures(self) -> List[FigureInfo]:
        """Get detailed figure information."""
        return self._extended_data.get('figures', []).copy()

    def get_keywords(self) -> List[str]:
        """Get document keywords."""
        return self._extended_data.get('keywords', []).copy()

    def get_sections(self) -> List[Dict]:
        """Get section information with positions in main text."""
        return self._extended_data.get('sections', []).copy()

    def get_document_info(self) -> Dict:
        """Get comprehensive document information."""
        return self._extended_data.get('document_info', {}).copy()

    def get_text_for_embedding(self) -> Dict[str, str]:
        """Get different text components optimized for embedding.

        Returns:
            Dictionary with keys: 'full_text', 'title', 'abstract', 'main_text'
        """
        return {
            'full_text': self.markdown or '',
            'title': self.get_title(),
            'abstract': self.get_abstract(),
            'main_text': self.get_main_text()
        }

    def get_components_for_separate_embedding(self) -> Dict[str, List[str]]:
        """Get components that might be embedded separately.

        Returns:
            Dictionary with 'figure_captions' and 'sections' for separate processing
        """
        sections_text = []
        for section in self.get_sections():
            if section.get('title'):
                sections_text.append(section['title'])

        return {
            'figure_captions': self.get_figure_captions(),
            'section_titles': sections_text,
            'keywords': self.get_keywords()
        }

    def get_introduction(self) -> str:
        """Get Introduction section content."""
        return self._extended_data.get('introduction', '')

    def get_conclusion(self) -> str:
        """Get Conclusion section content."""
        return self._extended_data.get('conclusion', '')


# Convenience function for direct use
def convert_jats_document(xml_path: str) -> JatsConverter:
    """
    Convert a JATS XML file to structured text.

    Args:
        xml_path: Path to the JATS .nxml file

    Returns:
        JatsConverter instance with parsed content
    """
    converter = JatsConverter()
    converter.convert(xml_path)
    return converter
