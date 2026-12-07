import asyncio
import logging
import os
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import yt_dlp
from yt_dlp.postprocessor import PostProcessor


MAX_MEDIA_BYTES = 50 * 1024 * 1024
DEFAULT_FORMAT = 'best[ext=mp4][height<=720]/bestvideo[height<=720]+bestaudio/best'


class CaptureFile(PostProcessor):
    def __init__(self):
        super().__init__()
        self.paths = []

    def run(self, info):
        self.paths.append(info['filepath'])
        return [], info


def download_sync(url: str, *, format_selector: str = DEFAULT_FORMAT) -> str:
    host = urlsplit(url).hostname or ""
    os.makedirs('downloads', exist_ok=True)
    folder = tempfile.mkdtemp(prefix='media_', dir='downloads')
    capture = CaptureFile()
    options = {
        'format': format_selector,
        'outtmpl': os.path.join(folder, '%(id)s.%(ext)s'),
        'merge_output_format': 'mp4',
        'noplaylist': True,
        'playlistend': 1,
        'socket_timeout': 20,
        'retries': 2,
        'fragment_retries': 2,
        'max_filesize': MAX_MEDIA_BYTES,
        'js_runtimes': {'node': {}},
        'quiet': True,
        'noprogress': True,
    }
    if host == "instagram.com" or host.endswith(".instagram.com"):
        options.update(socket_timeout=8, retries=1, fragment_retries=1, extractor_retries=1)
    if os.getenv('YTDLP_COOKIES_FILE'):
        # yt-dlp writes its cookie jar on exit; Render secrets may be read-only.
        cookie_source = os.environ['YTDLP_COOKIES_FILE']
        options['cookiefile'] = os.path.join(folder, 'cookies.txt')
    try:
        if os.getenv('YTDLP_COOKIES_FILE'):
            shutil.copyfile(cookie_source, options['cookiefile'])
        with yt_dlp.YoutubeDL(options) as downloader:
            downloader.add_post_processor(capture, when='after_move')
            downloader.download([url])
        for filename in capture.paths:
            path = Path(filename)
            if path.is_file() and path.stat().st_size:
                result = Path('downloads') / (Path(folder).name + path.suffix)
                shutil.move(str(path), result)
                return str(result)
        raise FileNotFoundError('No complete media file downloaded (possibly too large).')
    finally:
        shutil.rmtree(folder)


async def download_media(url: str, *, format_selector: str = DEFAULT_FORMAT) -> str:
    download = asyncio.create_task(asyncio.to_thread(download_sync, url, format_selector=format_selector))
    try:
        return await asyncio.shield(download)
    except asyncio.CancelledError:
        # The worker thread can still finish the download after its caller is cancelled.
        try:
            path = await download
            Path(path).unlink(missing_ok=True)
        except Exception:
            logging.debug("Cancelled download did not produce a removable media file.", exc_info=True)
        raise
