import json
from fractions import Fraction
import os
import subprocess
import logging

def convert_for_ios(input_path: str) -> str:
    """
    Asl proporsiyani (9:16 vertikal, 16:9 gorizontal, 1:1 kvadrat) 100% buzmasdan saqlaydi
    va iPhone (iOS) hamda barcha smartfonlarda muammosiz ijro etilishini ta'minlaydi.
    """
    if not input_path or not os.path.exists(input_path):
        return input_path

    output_path = input_path.rsplit(".", 1)[0] + "_ios.mp4"

    cmd = [
        "ffmpeg", "-y", "-i", input_path,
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
        "-movflags", "+faststart",
        output_path
    ]

    try:
        result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        if result.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
            return output_path
    except Exception as e:
        logging.warning(f"iOS konvertatsiyada xatolik: {e}")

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
