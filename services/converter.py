import json
from fractions import Fraction
import os
import subprocess
import logging


TELEGRAM_UPLOAD_LIMIT = 50 * 1024 * 1024


def _can_remux(input_path):
    try:
        if os.path.getsize(input_path) >= TELEGRAM_UPLOAD_LIMIT:
            return False
        output = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries",
                "stream=codec_type,codec_name,pix_fmt,level:stream_disposition=attached_pic",
                "-of", "json", input_path,
            ],
            capture_output=True, text=True, timeout=8, check=True,
        )
        streams = json.loads(output.stdout)["streams"]
        video = next(
            stream for stream in streams
            if stream.get("codec_type") == "video" and not stream.get("disposition", {}).get("attached_pic")
        )
        audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
        return (
            video.get("codec_name") == "h264" and video.get("pix_fmt") == "yuv420p"
            and 0 < int(video.get("level", 0)) <= 42
            and (audio is None or audio.get("codec_name") == "aac")
        )
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, StopIteration):
        return False


def convert_for_ios(input_path: str) -> str:
    """
    Asl proporsiyani (9:16 vertikal, 16:9 gorizontal, 1:1 kvadrat) 100% buzmasdan saqlaydi
    va iPhone (iOS) hamda barcha smartfonlarda muammosiz ijro etilishini ta'minlaydi.
    """
    if not input_path or not os.path.exists(input_path):
        return input_path

    output_path = input_path.rsplit(".", 1)[0] + "_ios.mp4"

    encoding = [
        "-vf", "scale='trunc(min(720,iw)/2)*2':-2",  # Asl proporsiyani saqlaydi, 1:1 ga o'zgartirmaydi
        "-c:v", "libx264",
        "-profile:v", "main",
        "-level", "3.1",
        "-preset", "veryfast",
        "-crf", "24",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "128k",
        "-threads", "1",
    ]
    encodings = [encoding]
    if _can_remux(input_path):
        encodings.insert(0, ["-map", "0:V:0", "-map", "0:a:0?", "-c", "copy"])

    for options in encodings:
        cmd = ["ffmpeg", "-y", "-i", input_path, *options, "-movflags", "+faststart", output_path]
        try:
            result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
            if result.returncode == 0 and os.path.exists(output_path):
                size = os.path.getsize(output_path)
                if size > 0 and (options is encoding or size <= TELEGRAM_UPLOAD_LIMIT):
                    return output_path
        except (OSError, subprocess.SubprocessError) as error:
            logging.warning("iOS konvertatsiyada xatolik: %s", error)

    if os.path.exists(output_path):
        os.remove(output_path)
    return input_path


def video_dimensions(path: str) -> dict:
    """Find display dimensions for Telegram's inline video preview."""
    try:
        output = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "V:0",
                "-show_entries", "stream=width,height,sample_aspect_ratio:stream_side_data=rotation:stream_tags=rotate",
                "-of", "json", path,
            ],
            capture_output=True, text=True, timeout=10, check=True,
        )
        stream = json.loads(output.stdout)["streams"][0]
        width, height = int(stream["width"]), int(stream["height"])
        aspect = stream.get("sample_aspect_ratio", "1:1")
        if aspect not in ("N/A", "0:1"):
            width = round(width * Fraction(aspect.replace(":", "/")))
        rotation = next((item["rotation"] for item in stream.get("side_data_list", []) if "rotation" in item),
                        stream.get("tags", {}).get("rotate", 0))
        if abs(int(rotation)) % 180 == 90:
            width, height = height, width
        if width > 0 and height > 0:
            return {"width": width, "height": height}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError, ZeroDivisionError):
        logging.warning("Could not determine Telegram video dimensions.")
    return {}
