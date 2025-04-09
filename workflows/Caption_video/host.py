from lib.dataset import init
from lib.caption import BATCH_SIZE
from lib.hatchet import push_dataset_event
from lib.ytdlp import YouTubeDownloader

# Processing!
DATASET = "video_list"


buffer = []
ds = init(DATASET)
last_item = 0
limit = 8


def trigger(force=False):
    global buffer
    if force or len(buffer) >= BATCH_SIZE:
        push_dataset_event("caption", DATASET, buffer)
        buffer = []


def get_unprocessed():
    return ds.query(
        f"SELECT id, video_uri FROM {ds.get_table_name()}"
        + " WHERE id > %s AND process_status != 'finished'"
        + " ORDER BY id ASC LIMIT %s",
        (last_item, BATCH_SIZE),
    )


def save_video_info(video_url):
    downloader = YouTubeDownloader()
    print(f"Analyzing YouTube video: {video_url}")
    if downloader.is_youtube_url(video_url):
        video_info = downloader.get_video_info(video_url)
        if video_info["status"] == "success":
            info = video_info["info"]
            duration = info.get("duration", 0)
            title = info.get("title", "")
            uploader = info.get("uploader", "")
            upload_date = info.get("upload_date", "")
            view_count = info.get("view_count", 0)
            like_count = info.get("like_count", 0)
            description = info.get("description", "")
            categories = info.get("categories", [])
            tags = info.get("tags", [])
            thumbnail = info.get("thumbnail", "")

            # Split video into segments if longer than 10 minutes (600 seconds)
            segments = []
            if duration > 600:
                for i in range(0, duration, 600):
                    end_time = min(i + 600, duration)
                    segment = {
                        "video_id": video_url,
                        "segment_id": i // 600 + 1,
                        "start_time": i,
                        "end_time": end_time,
                        "title": f"{title}_{i // 600 + 1}",
                        "status": "pending",
                        "uploader": uploader,
                        "upload_date": upload_date,
                        "view_count": view_count,
                        "like_count": like_count,
                        "description": description,
                        "categories": categories,
                        "tags": tags,
                        "thumbnail": thumbnail,
                    }
                    segments.append(segment)
            else:
                segments.append(
                    {
                        "video_id": video_url,
                        "segment_id": 1,
                        "start_time": 0,
                        "end_time": duration,
                        "title": title,
                        "status": "pending",
                        "uploader": uploader,
                        "upload_date": upload_date,
                        "view_count": view_count,
                        "like_count": like_count,
                        "description": description,
                        "categories": categories,
                        "tags": tags,
                        "thumbnail": thumbnail,
                    }
                )
            # Insert segments into video_segments table
            for segment in segments:
                ds.execute(
                    "INSERT INTO video_segments (video_id, segment_id, start_time, end_time, title, status, uploader, upload_date, view_count, like_count, description, categories, tags, thumbnail) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        segment["video_id"],
                        segment["segment_id"],
                        segment["start_time"],
                        segment["end_time"],
                        segment["title"],
                        segment["status"],
                        segment["uploader"],
                        segment["upload_date"],
                        segment["view_count"],
                        segment["like_count"],
                        segment["description"],
                        segment["categories"],
                        segment["tags"],
                        segment["thumbnail"],
                    ),
                )
            return True, segments
        return False, None


def run_host():
    global buffer
    global last_item
    i = 0
    meta_items = get_unprocessed()
    while len(meta_items) > 0:
        should_break = False
        for meta in meta_items:
            last_item = meta["id"]
            print(f"✨ Processing {last_item}: {meta['video_uri']}")
            status, segments = save_video_info(meta["video_uri"])
            if status:
                for segment in segments:
                    buffer.append({
                        'id': meta['id'],
                        'video_uri': meta['video_uri'],
                        'segment_id': segment['segment_id'],
                        'start_time': segment['start_time'],
                        'end_time': segment['end_time'],
                        'status': segment['status'],
                    })
                    trigger()
                    i += 1
            else:
                continue
            if i >= limit > 0:
                should_break = True
                break
        if should_break:
            break
        meta_items = get_unprocessed()
    trigger(force=True)
    print('Done!')


__all__ = ["run_host"]
