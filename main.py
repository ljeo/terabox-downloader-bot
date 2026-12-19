import asyncio
import logging
import os
import shutil
import time
from pathlib import Path

import humanreadable as hr
from telethon.sync import TelegramClient, events
from telethon.tl.custom.message import Message

from config import ADMINS, API_HASH, API_ID, BOT_TOKEN, HOST, PASSWORD, PORT
from cloud_download import download_cloud_file, extract_cloud_url
from redis_db import db
from send_media import VideoSender
from terabox import get_data
from tools import extract_code_from_url, get_urls_from_string

bot = TelegramClient("main", API_ID, API_HASH)

log = logging.getLogger(__name__)


def supported_cloud_url(text):
    return extract_cloud_url(text)


@bot.on(
    events.NewMessage(
        incoming=True,
        outgoing=False,
        func=lambda message: message.text
        and (get_urls_from_string(message.text) or supported_cloud_url(message.text))
        and message.is_private,
    )
)
async def get_message(m: Message):
    asyncio.create_task(handle_message(m))


async def send_cloud_file(message: Message, status_message: Message, url: str):
    local_path = None
    try:
        await status_message.edit("⬇️ Descargando desde MediaFire / Google Drive...")
        local_path = await asyncio.to_thread(download_cloud_file, url)

        file_path = Path(local_path)
        size = file_path.stat().st_size
        is_video = file_path.suffix.lower() in {
            ".mp4", ".mkv", ".mov", ".webm", ".m4v", ".avi"
        }
        last_update = 0.0

        async def progress(current, total):
            nonlocal last_update
            now = time.monotonic()
            if total and (now - last_update >= 4 or current >= total):
                last_update = now
                percent = min(100, current * 100 / total)
                await status_message.edit(
                    f"⬆️ Enviando a Telegram: {percent:.1f}% "
                    f"({current / 1048576:.1f}/{total / 1048576:.1f} MB)"
                )

        await message.reply(
            file=local_path,
            caption=f"📁 {file_path.name}\n📦 {size / 1048576:.1f} MB",
            force_document=not is_video,
            supports_streaming=is_video,
            progress_callback=progress,
        )
        await status_message.delete()
        db.set(message.sender_id, time.monotonic(), ex=60)
    except Exception as exc:
        log.exception("Cloud download/send failed")
        try:
            await status_message.edit(f"❌ No se pudo descargar o enviar el archivo: {str(exc)[:700]}")
        except Exception:
            pass
    finally:
        if local_path:
            try:
                shutil.rmtree(str(Path(local_path).parent), ignore_errors=True)
            except Exception:
                pass


async def handle_message(m: Message):
    url = get_urls_from_string(m.text) or supported_cloud_url(m.text)
    if not url:
        return await m.reply("Please enter a valid url.")
    hm = await m.reply("Sending you the media wait...")
    is_spam = db.get(m.sender_id)
    if is_spam and m.sender_id not in ADMINS:
        ttl = db.ttl(m.sender_id)
        t = hr.Time(str(ttl), default_unit=hr.Time.Unit.SECOND)
        return await hm.edit(
            f"You are spamming.\\n**Please wait {t.to_humanreadable()} and try again.**",
            parse_mode="markdown",
        )
    if_token_avl = db.get(f"active_{m.sender_id}")
    if not if_token_avl and m.sender_id not in ADMINS:
        return await hm.edit(
            "Your account is deactivated. send /gen to get activate it again."
        )

    # MediaFire and public Google Drive files use the local download/upload flow.
    if supported_cloud_url(m.text):
        return await send_cloud_file(m, hm, url)

    shorturl = extract_code_from_url(url)
    if not shorturl:
        return await hm.edit("Seems like your link is invalid.")
    fileid = db.get_key(shorturl)
    if fileid:
        uid = db.get_key(f"mid_{fileid}")
        if uid:
            check = await VideoSender.forward_file(
                file_id=fileid, message=m, client=bot, edit_message=hm, uid=uid
            )
            if check:
                return
    try:
        data = get_data(url)
    except Exception:
        return await hm.edit("Sorry! API is dead or maybe your link is broken.")
    if not data:
        return await hm.edit("Sorry! API is dead or maybe your link is broken.")
    db.set(m.sender_id, time.monotonic(), ex=60)

    if int(data["sizebytes"]) > 524288000 and m.sender_id not in ADMINS:
        return await hm.edit(
            f"Sorry! File is too big.\\n**I can download only 500MB and this file is of "
            f"{data['size']}.**\\nRather you can download this file from the link below:\\n{data['url']}",
            parse_mode="markdown",
        )

    sender = VideoSender(
        client=bot,
        data=data,
        message=m,
        edit_message=hm,
        url=url,
    )
    asyncio.create_task(sender.send_video())


bot.start(bot_token=BOT_TOKEN)

bot.run_until_disconnected()
