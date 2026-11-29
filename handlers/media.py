import os
import asyncio
from contextlib import ExitStack, suppress
from pathlib import Path
from time import monotonic
from services.links import extract_link
import logging
from aiogram import Router, F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message
from config import CHANNEL_USERNAME, PROMO_CAPTION
from services.subscription import check_subscription, get_sub_keyboard
from services.instagram import download_instagram
from services.tiktok import download_tiktok
from services.facebook import download_facebook
from services.twitter import download_twitter
from services.youtube import download_youtube
from services.database import add_user, increment_download, get_user_and_global_stats
from services.converter import convert_for_ios, video_dimensions

router = Router()


async def report_download_error(message, progress, text):
    if progress:
        try:
            await progress.edit_text(text)
            return
        except TelegramBadRequest:
            # The progress message can be removed while the bot downloads.
            pass
    await message.answer(text)


def remove_download(path):
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        logging.warning("Could not remove a temporary media file.", exc_info=True)


# Shaxsiy va umumiy statistikani faqat LICHKADA yuborish
async def send_stats_post(message: Message, user_id: int):
    if message.chat.type != "private":
        return

    try:
        stats = get_user_and_global_stats(user_id)
        stats_text = (
            "📊 <b>Foydalanish statistikasi:</b>\n\n"
            f"👤 <b>Sizning faolligingiz:</b>\n"
            f"📥 Yuklab olgan videolaringiz: <b>{stats['user_downloads']} ta</b>\n\n"
            f"🌐 <b>Umumiy bot statistikasi:</b>\n"
            f"👥 Jami foydalanuvchilar: <b>{stats['total_users']} ta</b>\n"
            f"🚀 Jami yuklab olishlar: <b>{stats['total_downloads']} ta</b>\n\n"
            f"📢 <i>Kanalimizga a'zo bo'ling:</i> @unbox_uzb"
        )
        await message.answer(stats_text, parse_mode="HTML")
    except Exception as e:
        logging.error(f"Statistika yuborishda xatolik: {e}")

@router.message(F.text | F.caption)
async def handle_links(message: Message):
    content = message.text or message.caption or ""
    match = extract_link(content)
    if not match:
        return
    url, platform = match
    received_at = monotonic()

    # Foydalanuvchini bazaga qo'shish
    user_id = message.from_user.id if message.from_user else (message.sender_chat.id if message.sender_chat else 0)
    username = message.from_user.username if message.from_user else (message.sender_chat.title if message.sender_chat else "")

    if user_id:
        add_user(user_id, username)

    # Shaxsiy xabarlarda: obunani tekshirish
    if message.chat.type == "private":
        is_sub = await check_subscription(message.bot, user_id)
        if is_sub is None:
            await message.answer("⚠️ Obunani tekshirib bo‘lmadi. Keyinroq urinib ko‘ring.")
            return
        if not is_sub:
            await message.answer(
                f"⚠️ Videoni yuklab olish uchun avval kanalimizga a'zo bo'ling: {CHANNEL_USERNAME}",
                reply_markup=get_sub_keyboard()
            )
            return

    progress = None
    try:
        if message.chat.type == "private":
            progress = await message.answer("⏳ Havola qabul qilindi, video yuklanmoqda…")
        await message.bot.send_chat_action(chat_id=message.chat.id, action="upload_video")
        with ExitStack() as cleanup:
            started_at = monotonic()
            if platform == "youtube":
                file_path = await download_youtube(url)
            elif platform == "tiktok":
                file_path = await download_tiktok(url)
            elif platform == "facebook":
                file_path = await download_facebook(url)
            elif platform == "twitter":
                file_path = await download_twitter(url)
            else:
                file_path = await download_instagram(url)
            downloaded_at = monotonic()
            cleanup.callback(remove_download, file_path)

            reply_parameters = types.ReplyParameters(
                message_id=message.message_id, allow_sending_without_reply=True
            )
            # Agar rasm (foto-stories) bo'lsa:
            if file_path.lower().endswith(('.jpg', '.jpeg', '.png', '.webp')):
                photo_file = types.FSInputFile(file_path)
                upload_at = monotonic()
                await message.answer_photo(
                    photo=photo_file, caption=PROMO_CAPTION, parse_mode="HTML",
                    reply_parameters=reply_parameters,
                )
            else:
                # Agar video bo'lsa: iPhone uchun H.264 formatlash
                source_path = file_path
                conversion = asyncio.create_task(asyncio.to_thread(convert_for_ios, source_path))
                try:
                    file_path = await asyncio.shield(conversion)
                except asyncio.CancelledError:
                    file_path = await conversion
                    raise
                finally:
                    if file_path != source_path:
                        cleanup.callback(remove_download, file_path)

                file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
                if file_size_mb > 50:
                    await report_download_error(
                        message, progress, "❌ Fayl hajmi Telegram cheklovidan (50 MB) oshib ketdi."
                    )
                    return

                dimensions = await asyncio.to_thread(video_dimensions, file_path)
                video_file = types.FSInputFile(file_path)
                upload_at = monotonic()
                await message.answer_video(
                    video=video_file,
                    caption=PROMO_CAPTION,
                    parse_mode="HTML",
                    reply_parameters=reply_parameters,
                    supports_streaming=True,
                    **dimensions,
                )

        logging.info(
            "Khoji media sent: %s (setup %.2fs, download %.2fs, prepare %.2fs, upload/cleanup %.2fs)",
            platform, started_at - received_at, downloaded_at - started_at,
            upload_at - downloaded_at, monotonic() - upload_at,
        )
        if user_id:
            increment_download(user_id)
        
        # Statistikani yuborish (faqat lichkada)
        if user_id:
            await send_stats_post(message, user_id)
        if progress:
            with suppress(TelegramBadRequest):
                await progress.delete()
    except Exception:
        logging.exception("Media download/upload failed: platform=%s", platform)
        await report_download_error(
            message, progress, "❌ Yuklab bo‘lmadi. Havola ochiq va to‘g‘ri ekanini tekshiring."
        )
