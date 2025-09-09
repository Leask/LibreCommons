import asyncio

from ._shared import MAX_DISTANCE, IMAGE_TABLE_NAME, image_encode_sig_from_file
from .db import execute_query, SUB_QUERY_COUNT
from fastapi import UploadFile


def tempalte_vector_search_is_pd12m(table_name: str, e: any) -> tuple:
    sql = f"""SELECT id, url, caption, processed_storage_id, aspect_ratio, exif, source,
        (vector <-> %s::vector) as distance,
        (1 / (1 + (vector <-> %s::vector))) AS similarity
        FROM {table_name} ORDER BY (vector <-> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = (e, e, e, 0, SUB_QUERY_COUNT)
    return sql, values


async def query_image(image_file: UploadFile, max_results: int):
    """
    Performs an image-based query using an uploaded image file.
    Finds similar images from the IMAGE_TABLE_NAME.
    """

    print(f"Image query received for file: {image_file.filename}, max_results: {max_results}")

    img_embeddings = await image_encode_sig_from_file(image_file)

    if not img_embeddings:
        print("No embeddings generated for the image.")
        return [], []

    tasks = []
    for emb_data in img_embeddings:
        sql, values = tempalte_vector_search_is_pd12m(IMAGE_TABLE_NAME, emb_data)
        tasks.append(
            asyncio.create_task(
                execute_query(
                    sql,
                    values
                )
            )
        )

    query_results_list = await asyncio.gather(*tasks)

    # Process and merge results from potentially multiple embedding vectors (though usually one for a single image)
    unique_img_results = {}
    for result_set in query_results_list:
        for row in result_set:
            result_id = row['id'] # Assuming 'id' is the unique identifier for images
            result_distance = row.get('distance') # Assuming distance is returned

            if result_distance is None: # Skip if no distance
                continue

            if result_id not in unique_img_results or result_distance < unique_img_results[result_id]['distance']:
                unique_img_results[result_id] = row
    # Sort by distance and take top N
    sorted_images = sorted(list(unique_img_results.values()), key=lambda x: x['distance'])
    final_image_results = sorted_images[:max_results]

    # Add 'score' field, e.g., based on similarity (1 - normalized_distance) or directly from model if available
    for row in final_image_results:
        row["score"] = row.get("similarity", 1.0 - (row['distance'] if row['distance'] is not None else MAX_DISTANCE) / MAX_DISTANCE)
        # Ensure all required fields for SearchResultImageItem are present or have defaults
        row.setdefault('caption', row.get('title', 'N/A')) # Example: use title if caption missing
        row.setdefault('processed_storage_id', 'N/A')
        row.setdefault('aspect_ratio', 1.0)
        row.setdefault('exif', {})
        row.setdefault('source', [])
    # For query_image, text results are typically empty.
    return [], final_image_results


__all__ = [
    "IMAGE_TABLE_NAME",
    "query_image",
]
