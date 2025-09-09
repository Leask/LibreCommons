import os
import aiohttp
from fastapi import UploadFile

# Shared constants
SELF_HOST_MODEL_SERVER_URL_BASE = os.getenv("MODEL_SERVER_URL_BASE", "http://localhost:8001")
MAX_DISTANCE = 2
MAX_SCORE = 50

# Image table name used across handlers
IMAGE_TABLE_NAME = "is_pd12m"


async def image_encode_sig_from_file(uploaded_file: UploadFile) -> list:
    """
    Encodes an uploaded image file using the siglip2/encode_image endpoint.
    Returns a List[List[float]].
    """
    form_data = aiohttp.FormData()
    form_data.add_field(
        'files',
        await uploaded_file.read(),
        filename=uploaded_file.filename,
        content_type=uploaded_file.content_type
    )
    # Reset file pointer in case it is reused elsewhere
    await uploaded_file.seek(0)
    async with aiohttp.ClientSession() as session:
        async with session.post(f"{SELF_HOST_MODEL_SERVER_URL_BASE}/siglip2/encode_image", data=form_data) as response:
            if response.status == 200:
                return await response.json()
            else:
                print(f"Error encoding image {uploaded_file.filename}: {response.status} {await response.text()}")
                return []


__all__ = [
    "SELF_HOST_MODEL_SERVER_URL_BASE",
    "MAX_DISTANCE",
    "MAX_SCORE",
    "IMAGE_TABLE_NAME",
    "image_encode_sig_from_file",
]
