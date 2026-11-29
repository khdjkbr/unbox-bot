import asyncio
import json
from contextlib import chdir
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText

from handlers import media
from services import converter, database, downloader, instagram
from services.http_download import save_response
from services.links import extract_link


class RegressionTests(unittest.IsolatedAsyncioTestCase):
    def test_domain_validation(self):
        self.assertIsNone(extract_link('https://evil.test/instagram.com/reel/a'))
        self.assertIsNone(extract_link('https://instagram.com.evil.test/reel/a'))
        self.assertEqual(extract_link('video https://WWW.Instagram.com/reel/a/.'),
                         ('https://WWW.Instagram.com/reel/a/', 'instagram'))

    def test_missing_user_has_zero_downloads(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(database, 'DB_PATH', str(Path(folder) / 'db.sqlite')):
                self.assertEqual(database.get_user_and_global_stats(123)['user_downloads'], 0)
                database.add_user(123, 'name')
                database.add_user(123)
                database.increment_download(123)
                self.assertEqual(database.get_stats()['total_downloads'], 1)

    async def test_interrupted_http_download_is_removed(self):
        async def chunks(size):
            yield b'partial'
            raise OSError('connection lost')
        response = SimpleNamespace(raise_for_status=lambda: None,
                                   content=SimpleNamespace(iter_chunked=chunks))
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / 'file.mp4')
            with self.assertRaises(OSError):
                await save_response(response, path)
            self.assertFalse(Path(path).exists())

    async def test_upload_failure_cleans_file_and_does_not_count(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'file.mp4'
            path.write_bytes(b'video')
            progress = SimpleNamespace(edit_text=AsyncMock())
            message = SimpleNamespace(
                text='https://www.instagram.com/reel/test/', caption=None,
                message_id=10,
                from_user=SimpleNamespace(id=123, username='tester'),
                chat=SimpleNamespace(id=123, type='private'),
                bot=SimpleNamespace(send_chat_action=AsyncMock()),
                answer=AsyncMock(return_value=progress),
                answer_video=AsyncMock(side_effect=RuntimeError('upload failed')),
            )
            with patch.object(media, 'add_user'), \
                 patch.object(media, 'check_subscription', AsyncMock(return_value=True)), \
                 patch.object(media, 'download_instagram', AsyncMock(return_value=str(path))), \
                 patch.object(media, 'convert_for_ios', return_value=str(path)), \
                 patch.object(media, 'increment_download') as increment:
                await media.handle_links(message)
                increment.assert_not_called()
                progress.edit_text.assert_awaited_once()
                sent = message.answer_video.await_args.kwargs
                self.assertEqual(sent['parse_mode'], 'HTML')
                self.assertEqual(sent['reply_parameters'].message_id, 10)
                self.assertTrue(sent['reply_parameters'].allow_sending_without_reply)
            self.assertFalse(path.exists())

    async def test_removed_progress_message_still_reports_failure(self):
        missing_message = TelegramBadRequest(
            method=EditMessageText(text='failed'), message='message to edit not found'
        )
        progress = SimpleNamespace(edit_text=AsyncMock(side_effect=missing_message))
        message = SimpleNamespace(answer=AsyncMock())

        await media.report_download_error(message, progress, 'Download failed')

        message.answer.assert_awaited_once_with('Download failed')

    def test_final_file_selected_and_fragments_removed(self):
        folders = []
        class FakeDownloader:
            def __init__(self, options):
                self.folder = Path(options['outtmpl']).parent
                folders.append(self.folder)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def add_post_processor(self, capture, when):
                self.capture = capture
            def download(self, urls):
                (self.folder / 'partial.mp4.part').write_bytes(b'bad')
                final = self.folder / 'final.mp4'
                final.write_bytes(b'complete')
                self.capture.run({'filepath': str(final)})
        with patch.object(downloader.yt_dlp, 'YoutubeDL', FakeDownloader):
            path = Path(downloader.download_sync('https://instagram.com/reel/test/'))
        try:
            self.assertEqual(path.read_bytes(), b'complete')
            self.assertFalse(folders[0].exists())
        finally:
            path.unlink()


    async def test_upload_uses_portrait_dimensions_and_removes_both_files(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "original.mp4"
            converted = Path(folder) / "original_ios.mp4"
            source.write_bytes(b"original")
            converted.write_bytes(b"converted")

            async def upload(**kwargs):
                self.assertTrue(source.exists())
                self.assertEqual(kwargs["video"].path, str(converted))
                self.assertEqual(kwargs["reply_parameters"].message_id, 10)
                self.assertEqual((kwargs["width"], kwargs["height"]), (720, 1280))

            def count_download(user_id):
                self.assertFalse(source.exists())
                self.assertFalse(converted.exists())

            progress = SimpleNamespace(delete=AsyncMock())
            message = SimpleNamespace(
                text="https://www.instagram.com/reel/test/", caption=None, message_id=10,
                from_user=SimpleNamespace(id=123, username="tester"),
                chat=SimpleNamespace(id=123, type="private"),
                bot=SimpleNamespace(send_chat_action=AsyncMock()),
                answer=AsyncMock(return_value=progress), answer_video=AsyncMock(side_effect=upload),
            )
            with (
                patch.object(media, "add_user"),
                patch.object(media, "check_subscription", AsyncMock(return_value=True)),
                patch.object(media, "download_instagram", AsyncMock(return_value=str(source))),
                patch.object(media, "convert_for_ios", return_value=str(converted)),
                patch.object(media, "video_dimensions", return_value={"width": 720, "height": 1280}) as probe,
                patch.object(media, "increment_download", side_effect=count_download) as increment,
                patch.object(media, "send_stats_post", AsyncMock()),
            ):
                await media.handle_links(message)
            probe.assert_called_once_with(str(converted))
            increment.assert_called_once_with(123)
            progress.delete.assert_awaited_once()

    def test_dimensions_use_display_ratio_and_rotation(self):
        stream = {"width": 720, "height": 576, "sample_aspect_ratio": "16:15",
                  "side_data_list": [{"rotation": -90}]}
        result = SimpleNamespace(stdout=json.dumps({"streams": [stream]}))
        with patch.object(converter.subprocess, "run", return_value=result):
            self.assertEqual(converter.video_dimensions("video.mp4"), {"width": 576, "height": 768})

    async def test_cancelled_extraction_removes_late_download(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "late.mp4"
            started = asyncio.Event()
            finish = asyncio.Event()

            async def fake_thread(*args, **kwargs):
                started.set()
                await finish.wait()
                path.write_bytes(b"late video")
                return str(path)

            with patch.object(downloader.asyncio, "to_thread", side_effect=fake_thread):
                task = asyncio.create_task(downloader.download_media("https://www.instagram.com/reel/test/"))
                await started.wait()
                task.cancel()
                await asyncio.sleep(0)
                finish.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertFalse(path.exists())


class InstagramTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def response(*, body=b"", content_type="application/octet-stream", data=None):
        async def chunks(size):
            yield body

        context = MagicMock()
        context.__aenter__.return_value = SimpleNamespace(
            content_type=content_type,
            raise_for_status=lambda: None,
            json=AsyncMock(return_value=data),
            content=SimpleNamespace(iter_chunked=chunks),
        )
        return context

    async def test_skips_cover_and_rejects_html_disguised_as_video(self):
        cover = "https://scontent.cdninstagram.com/cover.jpg"
        stale = "https://scontent.cdninstagram.com/expired.mp4"
        usable = "https://scontent.cdninstagram.com/extensionless"
        data = {"medias": [{"type": "image", "url": cover},
                           {"type": "video", "url": stale}, {"type": "video", "url": usable}]}
        valid_video = b"\x00\x00\x00\x18ftypisom" + b"data"
        session = SimpleNamespace(get=MagicMock(side_effect=[
            self.response(body=b"<html>ignored</html>"),
            self.response(body=valid_video),
        ]))
        with tempfile.TemporaryDirectory() as folder, chdir(folder):
            path = Path(await instagram._download_provider_media(session, data, reel=True))
            self.assertEqual(path.suffix, ".mp4")
            self.assertEqual(path.read_bytes(), valid_video)
            self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertEqual([call.args[0] for call in session.get.call_args_list], [stale, usable])

    async def test_looter_tries_shortcode_when_first_response_has_only_a_cover(self):
        cover = "https://scontent.cdninstagram.com/cover.jpg"
        video = "https://scontent.cdninstagram.com/download"
        session = MagicMock()
        session.__aenter__.return_value = session
        session.get.side_effect = [
            self.response(data={"thumbnail_url": cover}),
            self.response(data={"video_url": video}),
            self.response(body=b"\x00\x00\x00\x18ftypisom" + b"data"),
        ]
        with tempfile.TemporaryDirectory() as folder, chdir(folder), \
             patch.object(instagram.aiohttp, "ClientSession", return_value=session):
            path = Path(await instagram._download_instagram_looter("https://www.instagram.com/reel/Test-1/"))
            self.assertEqual(path.suffix, ".mp4")
        self.assertEqual(session.get.call_args_list[1].kwargs["params"], {"shortcode": "Test-1"})
        self.assertEqual(session.get.call_args_list[2].args[0], video)

    async def test_host_provider_failures_fall_back_to_clean_reel_link(self):
        canonical = "https://www.instagram.com/reel/Test-1/"
        with (
            patch.object(instagram, "RAPIDAPI_KEY", "configured"),
            patch.object(instagram, "RAPIDAPI_FALLBACK_KEY", "configured"),
            patch.object(instagram, "_download_instagram_rapidapi", AsyncMock(side_effect=TimeoutError)) as primary,
            patch.object(instagram, "_download_instagram_looter", AsyncMock(side_effect=ValueError)) as looter,
            patch.object(instagram, "download_media", AsyncMock(return_value="file.mp4")) as direct,
        ):
            output = await instagram.download_instagram("https://www.instagram.com/reels/Test-1/?igsh=tracking")
        self.assertEqual(output, "file.mp4")
        for provider in (primary, looter, direct):
            provider.assert_awaited_once_with(canonical)


if __name__ == '__main__':
    unittest.main()
