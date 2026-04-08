import json
import re
from datetime import datetime
from pathlib import Path

import yt_dlp


class YouTubeDownloader:
    def __init__(self, output_dir='downloads'):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.youtube_regex = re.compile(
            r'(?:https?://)?(?:www\.)?'
            r'(?:youtube\.com/(?:watch\?v=|embed/|v/|shorts/)|youtu\.be/)'
            r'([a-zA-Z0-9_-]{11})'
        )

    def is_youtube_url(self, url):
        return bool(self.youtube_regex.match(url))

    def extract_video_id(self, url):
        match = self.youtube_regex.search(url)
        if match:
            return match.group(1)
        return None

    def get_video_info(self, url):
        if not self.is_youtube_url(url):
            return {'status': 'error', 'message': f'Not a YouTube URL: {url}'}

        video_id = self.extract_video_id(url)
        video_dir = self.output_dir / video_id
        video_dir.mkdir(parents=True, exist_ok=True)

        try:
            with yt_dlp.YoutubeDL({'quiet': True}) as ydl:
                info = ydl.extract_info(url, download=False)
                return {'status': 'success', 'info': info}
        except Exception as e:
            return {'status': 'error', 'message': str(e)}

    def download_video(self, url):
        if not self.is_youtube_url(url):
            return {'status': 'error', 'message': f'Not a YouTube URL: {url}'}

        video_id = self.extract_video_id(url)
        video_dir = self.output_dir / video_id
        video_dir.mkdir(parents=True, exist_ok=True)

        def download_ranges_callback(info_dict, ydl):
            duration = info_dict.get('duration', 0)
            title = info_dict.get('title', '')
            sections = []
            if duration > 600:
                for i in range(0, duration, 600):
                    section = {
                        'start_time': i,
                        'end_time': i + 600,
                        'title': f'{title}_{i//600}',
                        'index': i // 600 + 1,
                    }
                    sections.append(section)
            sections[-1]['end_time'] = duration
            return sections

        ydl_opts = {
            'format': (
                'bestvideo[vcodec^=vp9][height<=480]+'
                'bestaudio/best[vcodec^=vp9][height<=480]'
            ),
            'merge_output_format': 'mp4',
            'audioquality': 0,
            'writesubtitles': True,
            'subtitleslangs': ['en', 'zh-Hans', 'zh-Hant', 'ja', 'ko'],
            'subtitlesformat': 'ass/best',
            'writethumbnail': True,
            'embedthumbnail': False,
            'outtmpl': str(
                video_dir
                / '%(title)s_%(section_number)s_%(section_start)s-'
                '%(section_end)s.%(ext)s'
            ),
            'quiet': False,
            'progress': True,
            'writedescription': True,
            'writeinfojson': True,
            'postprocessors': [
                {'key': 'FFmpegThumbnailsConvertor', 'format': 'jpg'},
                {'key': 'FFmpegSubtitlesConvertor', 'format': 'ass'},
            ],
            'download_ranges': download_ranges_callback,
            'verbose': True,
        }

        result = {
            'video_id': video_id,
            'url': url,
            'download_time': datetime.now().isoformat(),
            'download_path': str(video_dir),
            'files': {},
        }

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url)
                metadata = {
                    'title': info.get('title'),
                    'uploader': info.get('uploader'),
                    'upload_date': info.get('upload_date'),
                    'duration': info.get('duration'),
                    'view_count': info.get('view_count'),
                    'like_count': info.get('like_count'),
                    'description': info.get('description'),
                    'categories': info.get('categories'),
                    'tags': info.get('tags'),
                    'thumbnail': info.get('thumbnail'),
                }
                result['metadata'] = metadata

                for file_path in video_dir.iterdir():
                    if file_path.is_file():
                        file_type = self._get_file_type(file_path.name)
                        result['files'][file_path.name] = {
                            'path': str(file_path),
                            'type': file_type,
                            'size': file_path.stat().st_size,
                        }

                result['status'] = 'success'

        except Exception as e:
            result['status'] = 'error'
            result['message'] = str(e)

        with open(video_dir / 'download_info.json', 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)

        return result

    def download_video_with_time(self, url, start_time, end_time):
        if not self.is_youtube_url(url):
            return {'status': 'error', 'message': f'Not a YouTube URL: {url}'}
        video_id = self.extract_video_id(url)
        video_dir = self.output_dir / video_id
        video_dir.mkdir(parents=True, exist_ok=True)

        def download_ranges_callback(info_dict, ydl):
            sections = [{
                'start_time': start_time,
                'end_time': end_time,
                'title': f"{info_dict.get('title')}",
            }]
            return sections

        ydl_opts = {
            'format': (
                'bestvideo[vcodec^=vp9][height<=480]+'
                'bestaudio/best[vcodec^=vp9][height<=480]'
            ),
            'merge_output_format': 'mp4',
            'audioquality': 0,
            'writesubtitles': True,
            'subtitleslangs': ['en', 'zh-Hans', 'zh-Hant', 'ja', 'ko'],
            'subtitlesformat': 'ass/best',
            'writethumbnail': False,
            'embedthumbnail': False,
            'outtmpl': str(
                video_dir / '%(title)s_%(section_start)s-%(section_end)s.%(ext)s'
            ),
            'quiet': False,
            'progress': True,
            'writedescription': False,
            'writeinfojson': True,
            'postprocessors': [
                {'key': 'FFmpegSubtitlesConvertor', 'format': 'ass'},
            ],
            'download_ranges': download_ranges_callback,
            'verbose': True,
        }

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.params = {
                    'start_time': start_time,
                    'end_time': end_time,
                }
                info = ydl.extract_info(url)
                return {'status': 'success', 'info': info}
        except Exception as e:
            return {'status': 'error', 'message': str(e)}

    def _get_file_type(self, filename):
        ext = Path(filename).suffix.lower()
        if ext in ['.mp4', '.mkv', '.webm', '.mov']:
            return 'video'
        if ext in ['.jpg', '.jpeg', '.png', '.webp']:
            return 'image'
        if ext in ['.srt', '.vtt', '.ass']:
            return 'subtitle'
        if ext in ['.json']:
            return 'metadata'
        if ext in ['.description', '.txt']:
            return 'text'
        return 'other'


__all__ = [
    'YouTubeDownloader',
]
