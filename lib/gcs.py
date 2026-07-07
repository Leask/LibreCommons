import re


GCS_ARXIV_BUCKET = 'arxiv-dataset'


def build_arxiv_pdf_url(paper_id: str, version: str = 'v1') -> str:
    if re.match(r'^\d{4}\.', paper_id):
        yymm = paper_id.split('.')[0]
        return (
            f'https://storage.googleapis.com/{GCS_ARXIV_BUCKET}/'
            f'arxiv/pdf/{yymm}/{paper_id}{version}.pdf'
        )

    if '/' in paper_id:
        category, rest = paper_id.split('/', 1)
        if len(rest) >= 4 and rest[:4].isdigit():
            yymm = rest[:4]
            return (
                f'https://storage.googleapis.com/{GCS_ARXIV_BUCKET}/'
                f'arxiv/{category}/pdf/{yymm}/{rest}{version}.pdf'
            )

    paper_id_clean = paper_id.replace('/', '_')
    return (
        f'https://storage.googleapis.com/{GCS_ARXIV_BUCKET}/'
        f'arxiv/pdf/{paper_id_clean}{version}.pdf'
    )


__all__ = [
    'GCS_ARXIV_BUCKET',
    'build_arxiv_pdf_url',
]
