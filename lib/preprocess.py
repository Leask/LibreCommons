from lib.utilitas import inspect_file, read_image, reshape_image
import cv2
import os
import sys

MIN_SIZE = 256
MAX_SIZE = 7680
ACCEPTED_FORMATS = ['JPEG']
# MAX_SIZE = 580 // for test only
MAX_IMAGE_SIZE = (MAX_SIZE, MAX_SIZE)


def process(file):
    ins_resp = inspect_file(file)
    media = ins_resp.get('media')
    exif = ins_resp.get('exif')
    type = media['tracks'][0].get('format', '[UNABLE_TO_IDENTIFY]').upper()
    match type:
        case 'JPEG' | 'JPEG 2000' | 'PNG' | 'GIF' | 'WEBP' | 'TIFF' \
                | '[UNABLE_TO_IDENTIFY]':
            try:
                processed_image = origin_image = read_image(file)
            except Exception as e:
                print(f'Failed to read image: {e}')
                return None
            # debug: {
            # print(media)
            # }
            processed_width = origin_width = origin_image.shape[1]
            processed_height = origin_height = origin_image.shape[0]
            aspect_ratio = origin_width / origin_height
            size_str = f': {origin_width} * {origin_height}'
            processed = False
            if min(origin_width, origin_height) < MIN_SIZE:
                print(f'Image too small, dropped{size_str}')
                return None
            if max(origin_width, origin_height) > MAX_SIZE:
                print(f'Image too large, resizing{size_str}')
                processed_image = reshape_image(
                    origin_image, size=MAX_IMAGE_SIZE, fit=False
                )
                processed_height, processed_width = processed_image.shape[:2]
                processed = True
            if type not in ACCEPTED_FORMATS:
                print(f'Reencoding image, origin format: {type}')
                processed = True
            if processed_image.shape[2] == 4:
                processed_image = cv2.cvtColor(
                    processed_image, cv2.COLOR_RGBA2RGB
                )
                processed = True
            return {
                'processed_image': processed_image,
                'processed': processed,
                'meta': {
                    'aspect_ratio': aspect_ratio,
                    'origin_height': origin_height,
                    'origin_width': origin_width,
                    'processed_height': processed_height,
                    'processed_width': processed_width,
                    'exif': exif or {},
                }
            }
        case 'MPEG AUDIO' | 'FLIC' | 'LATM' | 'SMPTE ST 337' | 'ADTS':
            print('Unsupported format, audio file, dropped:')
            print(media)
            return None
        case '[UNABLE_TO_IDENTIFY]':
            print('Unable to identify format:')
            print(media)
            return None
        case _:
            print('Unsupported format:')
            print(media)
            if os.environ.get('DEBUG') == 'true':
                sys.exit(1)
            return None


__all__ = [
    'process',
]
