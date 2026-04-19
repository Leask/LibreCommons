import re
from dataclasses import dataclass
from typing import Dict, Optional

import nltk


nltkReady = False


def init():
    global nltkReady
    if not nltkReady:
        nltk.download('punkt_tab')
        nltkReady = True


def chunk_by_sentence(document):
    init()
    return nltk.sent_tokenize(document)


def chunk(document, size=1024, overlap=1, join=True):
    chunks, maxLen = [], int(size / 3)
    sentences = chunk_by_sentence(document)
    for i in range(len(sentences)):
        subs = []
        if len(sentences[i]) > maxLen:
            for word in re.split(r'\s+', sentences[i]):
                if len(subs) and len(subs[-1]) + 1 + len(word) < maxLen:
                    subs[-1] += f' {word}'
                else:
                    subs.append(word)
        else:
            subs.append(sentences[i])
        for j in range(len(subs)):
            if len(chunks) and len(' '.join(chunks[-1])) + len(subs[j]) < size:
                chunks[-1].append(subs[j])
            else:
                chunks.append(
                    (chunks[-1][-overlap:] if len(chunks) else []) + [subs[j]]
                )
    return [' '.join(chunk) for chunk in chunks] if join else chunks


@dataclass
class SectionContent:
    abstract: Optional[str] = None
    introduction: Optional[str] = None
    methods: Optional[str] = None
    results: Optional[str] = None
    discussion: Optional[str] = None
    conclusion: Optional[str] = None


class HeadingExtractor:
    def __init__(self):
        self.abstract_pattern = re.compile(
            r'^#+\s*Abstract\s*$',
            re.IGNORECASE | re.MULTILINE,
        )
        self.intro_pattern = re.compile(
            r'^#+\s*(?:1\.?|I\.?)?\s*Introduction\s*$',
            re.IGNORECASE | re.MULTILINE,
        )
        self.methods_pattern = re.compile(
            (
                r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*'
                r'(?:Methods?|Methodology|Materials?\s*(?:and|&)'
                r'\s*Methods?|Experimental)\s*$'
            ),
            re.IGNORECASE | re.MULTILINE,
        )
        self.results_pattern = re.compile(
            r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*(?:Results?|Findings)\s*$',
            re.IGNORECASE | re.MULTILINE,
        )
        self.discussion_pattern = re.compile(
            (
                r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*'
                r'(?:Discussion|Results?\s*(?:and|&)\s*Discussion)\s*$'
            ),
            re.IGNORECASE | re.MULTILINE,
        )
        self.conclusion_pattern = re.compile(
            (
                r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*'
                r'(?:Conclusion|Conclusions|Discussion\s*(?:and|&)'
                r'\s*Conclusion|Summary|Concluding\s*Remarks)\s*$'
            ),
            re.IGNORECASE | re.MULTILINE,
        )
        self.header_pattern = re.compile(r'^#+\s+.*$', re.MULTILINE)

    def extract_sections(self, markdown_text: str) -> SectionContent:
        if not markdown_text:
            return SectionContent()

        intro_text = self._extract_specific_section(
            markdown_text, self.intro_pattern
        )
        methods_text = self._extract_specific_section(
            markdown_text, self.methods_pattern
        )
        results_text = self._extract_specific_section(
            markdown_text, self.results_pattern
        )
        discussion_text = self._extract_specific_section(
            markdown_text, self.discussion_pattern
        )
        conclusion_text = self._extract_specific_section(
            markdown_text, self.conclusion_pattern
        )
        abstract_text = self._extract_specific_section(
            markdown_text, self.abstract_pattern
        )

        return SectionContent(
            abstract=abstract_text,
            introduction=intro_text,
            methods=methods_text,
            results=results_text,
            discussion=discussion_text,
            conclusion=conclusion_text,
        )

    def _extract_specific_section(
        self,
        text: str,
        pattern: re.Pattern,
    ) -> Optional[str]:
        match = pattern.search(text)
        if not match:
            return None

        start_index = match.end()
        next_header_match = self.header_pattern.search(text, pos=start_index)

        if next_header_match:
            end_index = next_header_match.start()
            section_content = text[start_index:end_index]
        else:
            section_content = text[start_index:]

        return section_content.strip()


def extract_key_sections(markdown_text: str) -> Dict[str, Optional[str]]:
    extractor = HeadingExtractor()
    sections = extractor.extract_sections(markdown_text)

    return {
        'abstract': sections.abstract,
        'introduction': sections.introduction,
        'methods': sections.methods,
        'results': sections.results,
        'discussion': sections.discussion,
        'conclusion': sections.conclusion,
    }


__all__ = [
    'chunk',
    'chunk_by_sentence',
    'extract_key_sections',
    'HeadingExtractor',
    'SectionContent',
]
