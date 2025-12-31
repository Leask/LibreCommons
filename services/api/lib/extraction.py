import re
import logging
from dataclasses import dataclass
from typing import Optional, Dict, List, Any

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

@dataclass
class SectionContent:
    abstract: Optional[str] = None
    introduction: Optional[str] = None
    methods: Optional[str] = None
    results: Optional[str] = None
    discussion: Optional[str] = None
    conclusion: Optional[str] = None
    # Add other sections here if needed in the future

class HeadingExtractor:
    """
    Simplified version of HeadingExtractor to identify section boundaries based on markdown headings.
    Currently hardcoded to look for common Introduction and Conclusion patterns.
    """

    def __init__(self):
        # Basic patterns for identifying section headers
        # Only looking for top-level headers (lines starting with # or ##)
        self.abstract_pattern = re.compile(r'^#+\s*Abstract\s*$', re.IGNORECASE | re.MULTILINE)
        self.intro_pattern = re.compile(r'^#+\s*(?:1\.?|I\.?)?\s*Introduction\s*$', re.IGNORECASE | re.MULTILINE)
        self.methods_pattern = re.compile(r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*(?:Methods?|Methodology|Materials?\s*(?:and|&)\s*Methods?|Experimental)\s*$', re.IGNORECASE | re.MULTILINE)
        self.results_pattern = re.compile(r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*(?:Results?|Findings)\s*$', re.IGNORECASE | re.MULTILINE)
        self.discussion_pattern = re.compile(r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*(?:Discussion|Results?\s*(?:and|&)\s*Discussion)\s*$', re.IGNORECASE | re.MULTILINE)
        self.conclusion_pattern = re.compile(r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*(?:Conclusion|Conclusions|Discussion\s*(?:and|&)\s*Conclusion|Summary|Concluding\s*Remarks)\s*$', re.IGNORECASE | re.MULTILINE)

        # Pattern to find any header, used to determine where a section ends
        self.header_pattern = re.compile(r'^#+\s+.*$', re.MULTILINE)

    def extract_sections(self, markdown_text: str) -> SectionContent:
        """
        Extracts Introduction and Conclusion sections from the given markdown text.
        """
        if not markdown_text:
            return SectionContent()

        intro_text = self._extract_specific_section(markdown_text, self.intro_pattern)
        methods_text = self._extract_specific_section(markdown_text, self.methods_pattern)
        results_text = self._extract_specific_section(markdown_text, self.results_pattern)
        discussion_text = self._extract_specific_section(markdown_text, self.discussion_pattern)
        conclusion_text = self._extract_specific_section(markdown_text, self.conclusion_pattern)
        abstract_text = self._extract_specific_section(markdown_text, self.abstract_pattern)

        return SectionContent(
            abstract=abstract_text,
            introduction=intro_text,
            methods=methods_text,
            results=results_text,
            discussion=discussion_text,
            conclusion=conclusion_text
        )

    def _extract_specific_section(self, text: str, pattern: re.Pattern) -> Optional[str]:
        """
        Finds the start of a section matching the pattern and captures text until the next header.
        """
        match = pattern.search(text)
        if not match:
            return None

        start_index = match.end()

        # Find the next header that occurs after the start of this section
        next_header_match = self.header_pattern.search(text, pos=start_index)

        if next_header_match:
            end_index = next_header_match.start()
            section_content = text[start_index:end_index]
        else:
            # excessive, means it goes to the end of the file
            section_content = text[start_index:]

        return section_content.strip()

def extract_key_sections(markdown_text: str) -> Dict[str, Optional[str]]:
    """
    Main entry point function.
    Input: Full markdown text of a paper.
    Output: Dictionary with keys 'introduction' and 'conclusion'.
    """
    extractor = HeadingExtractor()
    sections = extractor.extract_sections(markdown_text)

    return {
        "abstract": sections.abstract,
        "introduction": sections.introduction,
        "methods": sections.methods,
        "results": sections.results,
        "discussion": sections.discussion,
        "conclusion": sections.conclusion
    }

if __name__ == "__main__":
    # Simple test case
    sample_markdown = """
# Title of the Paper

## Abstract
This is an abstract.

## 1. Introduction
This is the introduction text. It explains the background.
It has multiple lines.

## 2. Methodology
We did some cool stuff.

## 3. Discussion
This is the discussion of the results.

## 4. Results
These are the findings.

## 5. Conclusion
This is the conclusion. We found significant results.

## References
[1] Author A.
"""
    result = extract_key_sections(sample_markdown)
    print("Extracted Sections:")
    print(f"Abstract: {result['abstract']}")
    print("-" * 20)
    print(f"Introduction: {result['introduction']}")
    print("-" * 20)
    print(f"Methods: {result['methods']}")
    print("-" * 20)
    print(f"Results: {result['results']}")
    print("-" * 20)
    print(f"Discussion: {result['discussion']}")
    print("-" * 20)
    print(f"Conclusion: {result['conclusion']}")
