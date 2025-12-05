import os
import pytest
from PIL import Image
from lib.shared import generate_markdown_preview


def test_generate_markdown_preview():
    markdown = """# Hello World

    This is a test markdown.
    It has multiple lines.
    And some *formatting* (which might not be rendered fully but text should be there).

    - Item 1
    - Item 2
    """

    path = generate_markdown_preview(markdown)

    print(f"Generated preview at: {path}")

    assert os.path.exists(path)
    assert path.endswith(".png")

    # Check image dimensions
    with Image.open(path) as img:
        assert img.size == (1200, 628)

    # Clean up
    # if os.path.exists(path):
    #     os.remove(path)


if __name__ == "__main__":
    test_generate_markdown_preview()
