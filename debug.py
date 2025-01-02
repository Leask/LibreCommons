from lib.utilitas import inspect_file
from lib.preprocess import process

# print(inspect_file('/home/leask/Desktop/Canon_DIGITAL_IXUS_400.jpg'))
# print(inspect_file('/home/leask/Desktop/000158085.jpg'))
print(process('/home/leask/Desktop/000158085.jpg'))

# {'media': {'tracks': [{'track_type': 'General', 'count': '347', 'count_of_stream_of_this_kind': '1', 'kind_of_stream': 'General', 'other_kind_of_stream': ['General'], 'stream_identifier': '0', 'complete_name': '/home/leask/Desktop/000158085.jpg', 'folder_name': '/home/leask/Desktop', 'file_name_extension': '000158085.jpg', 'file_name': '000158085', 'file_extension': 'jpg', 'file_size': 158670, 'other_file_size': ['155 KiB', '155 KiB', '155 KiB', '155 KiB', '155.0 KiB'], 'stream_size': 158670, 'other_stream_size': ['155 KiB (100%)', '155 KiB', '155 KiB', '155 KiB', '155.0 KiB', '155 KiB (100%)'], 'proportion_of_this_stream': '1.00000', 'file_last_modification_date': '2024-12-30 04:47:21 UTC', 'file_last_modification_date__local': '2024-12-29 23:47:21'}]}, 'exif': None}


# https://developer.apple.com/sign-in-with-apple/get-started/
