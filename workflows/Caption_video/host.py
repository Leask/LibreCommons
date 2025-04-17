from lib.dataset import init
from lib.caption import BATCH_SIZE
from lib.hatchet import push_dataset_event
from lib.ytdlp import YouTubeDownloader

# Processing!
VIDEO_LIST = "video_list"
VIDEO_SEGMENTS = "video_segments"

buffer = []
ds = init(VIDEO_LIST)
ds_video_segments = init(VIDEO_SEGMENTS)
last_item = 0
limit = 6


def trigger(force=False):
    global buffer
    if force or len(buffer) >= BATCH_SIZE:
        push_dataset_event("caption_video", VIDEO_SEGMENTS, buffer)
        buffer = []


def get_unprocessed():
    return ds.query(
        f"SELECT id, video_uri FROM public.{VIDEO_LIST}"
        + " WHERE id > %s AND process_status NOT IN ('finished', 'updated')"
        + " ORDER BY id ASC LIMIT %s",
        (last_item, BATCH_SIZE),
    )


def update_video_info(video_url, info):
    """
    Update video information in the database for the given video URL

    Args:
        video_url: YouTube URL
        info: Dictionary containing video information

    Returns:
        success: Boolean indicating if update was successful
    """
    try:
        # Extract video metadata from info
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

        # Update existing record
        ds.execute(
            f"UPDATE public.{VIDEO_LIST} SET "
            "title = %s, duration = %s, uploader = %s, upload_date = %s, "
            "view_count = %s, like_count = %s, description = %s, "
            "categories = %s, tags = %s, thumbnail = %s "
            "WHERE video_uri = %s",
            (
                title,
                duration,
                uploader,
                upload_date,
                view_count,
                like_count,
                description,
                categories,
                tags,
                thumbnail,
                video_url,
            ),
        )
        print(f"Updated video information: {video_url}")

        return True
    except Exception as e:
        print(f"Error updating video info: {e}")
        return False


def batch_insert_video_segments(segments):
    """
    Insert multiple video segments into the database in a batch

    Args:
        segments: List of dictionaries containing segment information

    Returns:
        success: Boolean indicating if all insertions were successful
    """
    if not segments:
        return True

    try:
        # Prepare values for batch insertion
        values = [
            (
                segment["video_uri"],
                segment["segment_id"],
                segment["start_time"],
                segment["end_time"],
                segment["title"],
                segment["status"],
            )
            for segment in segments
        ]
        # Execute batch insert
        sql = f"INSERT INTO public.{VIDEO_SEGMENTS} (video_uri, segment_id, start_time, end_time, title, status) VALUES (%s, %s, %s, %s, %s, %s)"
        ds_video_segments.execute(sql, values, batch=True)
        print(f"Batch inserted {len(segments)} video segments")
        return True
    except Exception as e:
        print(f"Error batch inserting segments: {e}")
        return False


def save_video_info(video_url):
    downloader = YouTubeDownloader()
    print(f"Analyzing YouTube video: {video_url}")
    if downloader.is_youtube_url(video_url):
        video_info = downloader.get_video_info(video_url)
        if video_info["status"] == "success":
            info = video_info["info"]
            duration = info.get("duration", 0)
            title = info.get("title", "")

            update_success = update_video_info(video_url, info)

            if update_success:
                print(f"Updated video information: {video_url}")
            else:
                print(f"Failed to update video information: {video_url}")

            # Split video into segments if longer than 10 minutes (600 seconds)
            segments = []
            if duration > 600:
                for i in range(0, duration, 600):
                    end_time = min(i + 600, duration)
                    segment = {
                        "video_uri": video_url,
                        "segment_id": i // 600 + 1,
                        "start_time": i,
                        "end_time": end_time,
                        "title": f"{title}_{i // 600 + 1}",
                        "status": "pending",
                    }
                    segments.append(segment)
            else:
                segments.append(
                    {
                        "video_uri": video_url,
                        "segment_id": 1,
                        "start_time": 0,
                        "end_time": duration,
                        "title": title,
                        "status": "pending",
                    }
                )
            # Insert segments into video_segments table using batch insert
            insert_success = batch_insert_video_segments(segments)
            if not insert_success:
                return False, None
            return True, segments
        return False, None
    return False, None  # Return when not a YouTube URL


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
                    buffer.append(
                        {
                            "id": meta["id"],
                            "video_uri": meta["video_uri"],
                            "segment_id": segment["segment_id"],
                            "start_time": segment["start_time"],
                            "end_time": segment["end_time"],
                        }
                    )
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
    print("Done!")


__all__ = ["run_host"]
