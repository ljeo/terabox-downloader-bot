"""MediaFire and public Google Drive downloads for the Telegram bot.

Only public links the current user is allowed to access are supported.
"""
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import gdown
import requests

MAX_FILE_SIZE = int(os.getenv("MAX_FILE_SIZE_MB", "1900")) * 1024 * 1024
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


def extract_cloud_url(text: str):
    """Return the first supported MediaFire or Google Drive URL."""
    if not text:
        return None
    for candidate in re.findall(r"https?://[^\s<>]+", text):
        url = candidate.rstrip(".,;!?)\]}>'\"")
        host = (urlparse(url).hostname or "").lower()
        if host == "mediafire.com" or host.endswith(".mediafire.com"):
            return url
        if host in {"drive.google.com", "docs.google.com", "drive.usercontent.google.com"}:
            return url
    return None


def _safe_filename(name: str):
    name = Path(name or "download").name
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", name).strip(" .")
    return (name or "download")[:180]


def _mediafire_direct_url(url: str):
    if "/folder/" in urlparse(url).path:
        raise ValueError("Los enlaces a carpetas de MediaFire todavía no están soportados.")
    session = requests.Session()
    response = session.get(
        url,
        headers={"User-Agent": USER_AGENT},
        timeout=(15, 45),
    )
    response.raise_for_status()
    match = re.search(
            r'<a[^>]+id=["\']downloadButton["\'][^>]+href=["\']([^"\']+)',
            response.text,
            re.IGNORECASE,
        )
    if not match:
        # The href and id attributes can appear in the opposite order.
        match = re.search(
                r'<a[^>]+href=["\']([^"\']+)["\'][^>]+id=["\']downloadButton["\']',
                response.text,
                re.IGNORECASE,
            )
    if not match:
        raise ValueError(
            "MediaFire no proporcionó un enlace directo. Puede requerir captcha "
            "o el enlace puede haber caducado."
        )
    page_url, direct_url = response.url, match.group(1).replace("&amp;", "&")
    response.close()
    return page_url, direct_url, session


def download_cloud_file(url: str):
    """Download a public MediaFire/Google Drive file and return its local path."""
    host = (urlparse(url).hostname or "").lower()
    workdir = tempfile.mkdtemp(prefix="cloud-dl-")
    output = Path(workdir) / "download"

    try:
        if host == "mediafire.com" or host.endswith(".mediafire.com"):
            page_url, direct_url, session = _mediafire_direct_url(url)
            with session.get(
                direct_url,
                headers={"User-Agent": USER_AGENT, "Referer": page_url},
                stream=True,
                timeout=(20, 90),
            ) as response:
                response.raise_for_status()
                length = int(response.headers.get("Content-Length") or 0)
                if length and length > MAX_FILE_SIZE:
                    raise ValueError("El archivo supera el límite configurado para Telegram.")
                disposition = response.headers.get("Content-Disposition", "")
                filename_match = re.search(
                    r'filename\*?=(?:UTF-8\'\'|["\']?)([^"\';]+)',
                    disposition,
                    re.IGNORECASE,
                )
                filename = _safe_filename(
                    requests.utils.unquote(filename_match.group(1))
                    if filename_match else Path(urlparse(direct_url).path).name
                )
                output = Path(workdir) / filename
                total = 0
                with output.open("wb") as target:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_FILE_SIZE:
                            raise ValueError("El archivo supera el límite configurado para Telegram.")
                        target.write(chunk)
        elif host in {"drive.google.com", "docs.google.com", "drive.usercontent.google.com"}:
            result = gdown.download(
                url=url,
                output=str(output),
                quiet=True,
                fuzzy=True,
                resume=True,
            )
            if not result or not Path(result).is_file():
                raise ValueError(
                    "Google Drive no permitió descargar el archivo. Comprueba que "
                    "el enlace sea público y que no requiera iniciar sesión."
                )
            output = Path(result)
            # gdown saves to the requested path; restore a video extension when
            # the file signature clearly identifies an MP4 container.
            with output.open("rb") as downloaded:
                header = downloaded.read(16)
            if len(header) >= 8 and header[4:8] == b"ftyp":
                output = output.with_suffix(".mp4")
                Path(result).rename(output)
            if output.stat().st_size > MAX_FILE_SIZE:
                raise ValueError("El archivo supera el límite configurado para Telegram.")
            guessed = _safe_filename(output.name)
            if guessed == "download" or guessed == "download?":
                guessed = "google-drive-file"
            renamed = output.with_name(guessed)
            if renamed != output:
                output.rename(renamed)
                output = renamed
        else:
            raise ValueError("Proveedor no compatible.")

        if not output.exists() or output.stat().st_size == 0:
            raise ValueError("El proveedor devolvió un archivo vacío.")
        return str(output)
    except Exception:
        import shutil
        shutil.rmtree(workdir, ignore_errors=True)
        raise
