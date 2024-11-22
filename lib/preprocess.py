from lib.utilitas import inspect_file, read_image, reshape_image
import sys

MIN_SIZE = 256
MAX_SIZE = 7680
# MAX_SIZE = 580 // for test only
MAX_IMAGE_SIZE = (MAX_SIZE, MAX_SIZE)


def process(file):
    isp_res = inspect_file(file)
    match isp_res['tracks'][0]['format']:
        case 'JPEG' | 'PNG' | 'GIF':
            try:
                processed_image = origin_image = read_image(file)
            except Exception as e:
                print(f'Failed to read image: {e}')
                return None
            processed_width = origin_width = isp_res['tracks'][1]['width']
            processed_height = origin_height = isp_res['tracks'][1]['height']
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
                }
            }
        case 'MPEG Audio':
            print('Unsupported format: MPEG Audio, dropped.')
            return None
        case _:
            print('Unsupported format:')
            print(isp_res)
            sys.exit(1)


__all__ = [
    'process',
]


# {'tracks': [{'track_type': 'General', 'count': '348', 'count_of_stream_of_this_kind': '1', 'kind_of_stream': 'General', 'other_kind_of_stream': ['General'], 'stream_identifier': '0', 'count_of_image_streams': '1', 'image_format_list': 'PNG', 'image_format_withhint_list': 'PNG', 'codecs_image': 'PNG', 'complete_name': '/Volumes/Ann/T/download/wiki_ft/ae/19/ae19563a1d8669ebe5bd86df29f3b07a9c3db29d6976b3e6a862113d4fa16551.jpg', 'folder_name': '/Volumes/Ann/T/download/wiki_ft/ae/19', 'file_name_extension': 'ae19563a1d8669ebe5bd86df29f3b07a9c3db29d6976b3e6a862113d4fa16551.jpg', 'file_name': 'ae19563a1d8669ebe5bd86df29f3b07a9c3db29d6976b3e6a862113d4fa16551', 'file_extension': 'jpg', 'format': 'PNG', 'other_format': ['PNG'], 'format_info': 'Portable Network Graphic', 'format_extensions_usually_used': 'png pns', 'commercial_name': 'PNG', 'internet_media_type': 'image/png', 'file_size': 219280, 'other_file_size': ['214 KiB', '214 KiB', '214 KiB', '214 KiB', '214.1 KiB'], 'stream_size': 0, 'other_stream_size': [
#     '0.00 Byte (0%)', ' Byte0', '0.0 Byte', '0.00 Byte', '0.000 Byte', '0.00 Byte (0%)'], 'proportion_of_this_stream': '0.00000', 'file_last_modification_date': '2024-11-06 23:52:33 UTC', 'file_last_modification_date__local': '2024-11-06 18:52:33', 'fileextension_invalid': 'png pns'}, {'track_type': 'Image', 'count': '124', 'count_of_stream_of_this_kind': '1', 'kind_of_stream': 'Image', 'other_kind_of_stream': ['Image'], 'stream_identifier': '0', 'format': 'PNG', 'other_format': ['PNG'], 'format_info': 'Portable Network Graphic', 'commercial_name': 'PNG', 'compression': 'Deflate', 'internet_media_type': 'image/png', 'width': 1200, 'other_width': ['1 200 pixels'], 'height': 584, 'other_height': ['584 pixels'], 'color_space': 'RGBA', 'bit_depth': 8, 'other_bit_depth': ['8 bits'], 'compression_mode': 'Lossless', 'other_compression_mode': ['Lossless'], 'stream_size': 219280, 'other_stream_size': ['214 KiB (100%)', '214 KiB', '214 KiB', '214 KiB', '214.1 KiB', '214 KiB (100%)'], 'proportion_of_this_stream': '1.00000'}]}
