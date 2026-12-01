"""Save Markdown and its local images, then open only known export results."""
from __future__ import annotations

import ctypes
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
from urllib.parse import quote
from uuid import UUID, uuid4


LOG = logging.getLogger('history-browser')
MARKDOWN_SUFFIX = '.md'
MAX_STEM_LENGTH = 80
WINDOWS_PLATFORM = 'win32'
NO_FILE_ASSOCIATION = 1155
DOWNLOADS_FOLDER_ID = UUID('374de290-123f-4565-9164-39c4925e467b')
IMAGE_MARKER = re.compile(r'codex-history-image-[0-9a-f]{32}')
INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_FILENAME = re.compile(r'(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])', re.IGNORECASE)
IMAGE_SUFFIXES = {
    'image/png': '.png', 'image/jpeg': '.jpg', 'image/gif': '.gif',
    'image/webp': '.webp', 'image/bmp': '.bmp', 'image/avif': '.avif', 'image/x-icon': '.ico',
}


def export_filename(filename):
    """Return a safe default file name for a Markdown export.

    Params: filename -- suggested export file name.
    Returns: Sanitized basename with a Markdown extension.
    """
    if not isinstance(filename, str):
        raise ValueError('导出文件名必须为文本')
    name = Path(INVALID_FILENAME.sub('_', filename)).stem[:MAX_STEM_LENGTH].strip(' .') or '会话'
    if RESERVED_FILENAME.fullmatch(name.split('.', 1)[0]):
        name = '_' + name
    return name + MARKDOWN_SUFFIX


def downloads_directory():
    """Find the local Downloads directory, including redirected Windows folders.

    Params: None.
    Returns: Path where the Web entry point saves exports.
    """
    if sys.platform == WINDOWS_PLATFORM:
        folder_id = (ctypes.c_ubyte * 16).from_buffer_copy(DOWNLOADS_FOLDER_ID.bytes_le)
        path = ctypes.c_wchar_p()
        try:
            if ctypes.windll.shell32.SHGetKnownFolderPath(folder_id, 0, None, ctypes.byref(path)) == 0 and path.value:
                return Path(path.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(path)
    return Path.home() / 'Downloads'


def open_local_path(path, *, fallback_to_notepad=True):
    """Open a local file or directory through the operating system.

    Params: path -- verified local path; fallback_to_notepad -- use Notepad if Windows has no file association.
    Returns: None.
    """
    if sys.platform == WINDOWS_PLATFORM:
        try:
            os.startfile(str(path))
        except OSError as error:
            if getattr(error, 'winerror', None) != NO_FILE_ASSOCIATION or not path.is_file():
                raise
            if not fallback_to_notepad:
                raise ValueError('系统尚未为此文件类型设置默认打开方式') from error
            notepad = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'notepad.exe'
            subprocess.Popen([str(notepad), str(path)])
    else:
        command = 'open' if sys.platform == 'darwin' else 'xdg-open'
        subprocess.run([command, str(path)], check=True, capture_output=True)


class ExportManager:
    """Persist a complete export before exposing its open actions.

    Author: Codex
    date: 2026-12-01
    """

    def __init__(self, read_image, directory=None):
        """Configure image retrieval and the default Web export destination.

        Params: read_image -- callback resolving an opaque image URL; directory -- Web export override.
        Returns: None.
        """
        self.read_image = read_image
        self.directory = directory
        self.saved = {}
        self.lock = threading.Lock()

    def save_to_downloads(self, filename, text, images):
        """Reserve a unique file name without overwriting a previous Web export.

        Params: filename -- suggested name; text -- Markdown; images -- image references.
        Returns: Export result containing the saved path and open-action token.
        """
        name = Path(export_filename(filename))
        directory = self.directory or downloads_directory()
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / name
        number = 1
        while True:
            try:
                destination.touch(exist_ok=False)
                break
            except FileExistsError:
                number += 1
                destination = directory / f'{name.stem} ({number}){name.suffix}'
        try:
            return self.save(destination, text, images)
        except Exception:
            destination.unlink(missing_ok=True)
            raise

    def save(self, destination, text, images):
        """Write Markdown and image files together, preserving a previous Markdown file on failure.

        Params: destination -- chosen path; text -- Markdown; images -- image marker and URL pairs.
        Returns: Export result containing the saved path and open-action token.
        """
        if not isinstance(text, str) or not isinstance(images, list):
            raise ValueError('导出正文或图片参数格式不正确')
        destination = destination.absolute()
        references = {}
        for image in images:
            if not isinstance(image, dict):
                raise ValueError('导出图片参数格式不正确')
            marker, url = image.get('marker'), image.get('url')
            if not isinstance(marker, str) or not IMAGE_MARKER.fullmatch(marker) or not isinstance(url, str):
                raise ValueError('导出图片引用格式不正确')
            references[marker] = url
        if references.keys() - set(IMAGE_MARKER.findall(text)):
            raise ValueError('Markdown 正文缺少对应的图片引用')

        assets = temporary = None
        written = []
        try:
            if references:
                prefix = destination.stem[:MAX_STEM_LENGTH] + '_assets_'
                assets = Path(tempfile.mkdtemp(prefix=prefix, dir=destination.parent))
                images_by_url = {}
                for marker, url in references.items():
                    if url not in images_by_url:
                        data, mime = self.read_image(url)
                        suffix = IMAGE_SUFFIXES.get(mime)
                        if not suffix:
                            raise ValueError('导出图片格式暂不支持')
                        asset = assets / f'image-{len(images_by_url) + 1}{suffix}'
                        written.append(asset)
                        asset.write_bytes(data)
                        images_by_url[url] = f'{quote(assets.name)}/{asset.name}'
                    references[marker] = images_by_url[url]
                text = IMAGE_MARKER.sub(lambda match: references.get(match[0], match[0]), text)
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
                temporary = Path(output.name)
                size = output.write(text.encode('utf-8'))
            temporary.replace(destination)
        except Exception:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            for asset in written:
                asset.unlink(missing_ok=True)
            if assets is not None:
                assets.rmdir()
            raise

        export_id = uuid4().hex
        with self.lock:
            self.saved[export_id] = destination
        LOG.info('Markdown export saved path=%s bytes=%s images=%s', destination, size, len(written))
        return {'saved': True, 'path': str(destination), 'export_id': export_id}

    def open_export(self, export_id, action):
        """Open a file or folder identified by a completed export.

        Params: export_id -- token from this run; action -- file or folder.
        Returns: Mapping confirming the operating system open request.
        """
        targets = ('file', 'folder')
        if not isinstance(export_id, str) or action not in targets:
            raise ValueError('导出打开参数不正确')
        with self.lock:
            destination = self.saved.get(export_id)
        if destination is None:
            raise ValueError('导出记录已失效，请重新导出')
        path = destination if action == targets[0] else destination.parent
        if not path.exists():
            raise FileNotFoundError('导出文件或所在文件夹已移动或删除')
        open_local_path(path)
        LOG.info('Markdown export opened action=%s path=%s', action, path)
        return {'opened': True}
