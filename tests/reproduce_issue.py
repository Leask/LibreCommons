
import sys
import os
import io
import pypdf

# Add services/api to sys.path to import models
sys.path.append(os.path.abspath(os.path.join(os.getcwd(), 'services/api')))
from lib.models import split_pdf

def test_split_pdf():
    # Load real PDF
    pdf_path = os.path.join(os.path.dirname(__file__), '2601.00796.pdf')
    with open(pdf_path, 'rb') as f:
        pdf_bytes = f.read()

    print(f"Loaded PDF of size: {len(pdf_bytes)} bytes")

    # Test split_pdf with DEFAULTS
    try:
        chunks = split_pdf(pdf_bytes)
        print(f"Successfully split into {len(chunks)} chunks")
        for i, chunk in enumerate(chunks):
            print(f"Chunk {i}: {len(chunk)} bytes")
            # Verify validity
            try:
                reader = pypdf.PdfReader(io.BytesIO(chunk))
                print(f"  - Chunk {i} is valid PDF with {len(reader.pages)} pages")
            except Exception as e:
                 print(f"  - Chunk {i} is INVALID PDF: {e}")

    except Exception as e:
        print(f"Caught expection: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    test_split_pdf()
