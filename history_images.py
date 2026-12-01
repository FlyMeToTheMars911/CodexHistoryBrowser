"""Find and verify the image references stored in local Codex history."""

import base64
import binascii
from dataclasses import dataclass
import hmac
import json
import os
from pathlib import Path
import re
import secrets
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname


IMAGE_ROUTE = '/api/image'
MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_ENCODED_IMAGE = 4 * ((MAX_IMAGE_BYTES + 2) // 3)
IMAGE_HEADER_BYTES = 36
IMAGE_TOKEN_DIGEST = 'sha256'
IMAGE_TOKEN_MAC_BYTES = 32
MAX_IMAGE_TOKEN_LENGTH = 2048
IMAGE_NOT_FOUND = '本地图片不存在或无法读取'
IMAGE_PART_TYPES = frozenset(('localImage', 'local_image', 'image', 'input_image', 'output_image', 'image_url'))
IMAGE_TOOL_TYPES = frozenset(('imageView', 'imageGeneration'))
MESSAGE_TYPES = frozenset(('userMessage', 'agentMessage'))
WINDOWS_DRIVE = re.compile(r'^[A-Za-z]:[\\/]')
URI_SCHEME = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]*:')
TOKEN_PATTERN = re.compile(r'[A-Za-z0-9_-]+')
IMAGE_DATA_URL = re.compile(r'data:image/[a-z0-9.+-]+;base64,', re.IGNORECASE)
MARKDOWN_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)')
MARKDOWN_IMAGE = re.compile(
    r'(?P<code>`+)[^\r\n]*?(?P=code)(?!`)|'
    r'(?P<image>!\[(?P<alt>(?:\\.|[^\]\\\r\n])*)\]\([ \t]*'
    r'(?:<(?P<angled>[^<>\r\n]+)>|(?P<bare>(?:\\[() ]|\([^()\r\n]*\)|[^()\\\r\n]|\\(?![() ]))+?))'
    r'(?:[ \t]+(?:"[^"\r\n]*"|\'[^\'\r\n]*\'|\([^()\r\n]*\)))?[ \t]*\))'
)
MARKDOWN_ESCAPE = re.compile(r'\\([ !"#$%&\'()*+,\-./:;<=>?@\[\]\\^_`{|}~])')
RASTER_SIGNATURES = (
    (b'\x89PNG\r\n\x1a\n', 'image/png'), (b'\xff\xd8\xff', 'image/jpeg'),
    (b'GIF87a', 'image/gif'), (b'GIF89a', 'image/gif'), (b'BM', 'image/bmp'),
    (b'\x00\x00\x01\x00', 'image/x-icon'),
)


@dataclass(frozen=True)
class ImageReference:
    """The path or embedded image and its position within the visible message.

    Author: Codex
    date: 2026-12-01
    """

    source: str
    alt: str
    markup: str | None = None
    start_utf16: int | None = None
    fallback_base64: str | None = None


def markdown_images(text):
    """Find inline images outside of code spans and fenced blocks.

    Params: text -- visible message Markdown.
    Returns: Image references in source order, including repeated occurrences.
    """
    if not isinstance(text, str) or '![' not in text:
        return
    fence = None
    offset = 0
    for line in text.splitlines(keepends=True):
        marker = MARKDOWN_FENCE.match(line)
        if marker and not fence:
            fence = marker[1]
        elif fence and marker and marker[1].startswith(fence) and not marker[2].strip():
            fence = None
        elif not fence:
            for match in MARKDOWN_IMAGE.finditer(line):
                if match['code'] is not None:
                    continue
                prefix = line[:match.start()]
                if (len(prefix) - len(prefix.rstrip('\\'))) % 2:
                    continue
                source = (match['angled'] or match['bare']).strip()
                alt = MARKDOWN_ESCAPE.sub(r'\1', match['alt']) or '图片'
                start = offset + len(prefix.encode('utf-16-le', errors='surrogatepass')) // 2
                yield ImageReference(source, alt, match['image'], start)
        offset += len(line.encode('utf-16-le', errors='surrogatepass')) // 2


def image_references(item, text):
    """Extract images from current structured items and legacy response parts.

    Params: item -- history record; text -- visible Markdown for message records.
    Returns: References in stable order for image URLs and display.
    """
    data = item['data']
    kind = item['item_type']
    if not isinstance(data, dict):
        return
    if kind in IMAGE_TOOL_TYPES:
        source = data.get('path') if kind == 'imageView' else data.get('savedPath') or data.get('saved_path')
        result = data.get('result') if kind == 'imageGeneration' else None
        if isinstance(source, str) or isinstance(result, str):
            yield ImageReference(source if isinstance(source, str) else '', '图片',
                                 fallback_base64=result if isinstance(result, str) else None)
    if kind in MESSAGE_TYPES:
        content = data.get('content')
        if isinstance(content, list):
            for part in content:
                part_type = part.get('type') if isinstance(part, dict) else None
                if not isinstance(part_type, str) or part_type not in IMAGE_PART_TYPES:
                    continue
                source = part.get('path') or part.get('url') or part.get('image_url') or part.get('imageUrl')
                if isinstance(source, dict):
                    source = source.get('url')
                alt = part.get('alt')
                yield ImageReference(source if isinstance(source, str) else '',
                                     alt if isinstance(alt, str) and alt else '图片')
        yield from markdown_images(text)


def is_local_image_source(source):
    """Identify an image reference the local browser can try to resolve.

    Params: source -- stored local path, URI or embedded data URL.
    Returns: Whether a missing source should be reported as a local attachment.
    """
    if WINDOWS_DRIVE.match(source):
        return True
    scheme = URI_SCHEME.match(source)
    if scheme:
        return scheme.group().lower() in ('file:', 'sandbox:', 'data:')
    return not source.startswith(('\\\\', '//'))


def local_path(source, roots):
    """Resolve a recorded absolute or relative local image path.

    Params: source -- stored path or file URI; roots -- relative search bases.
    Returns: Existing local file or None.
    """
    if not source or '\x00' in source:
        return None
    if not WINDOWS_DRIVE.match(source) and URI_SCHEME.match(source):
        try:
            location = urlsplit(source)
            if location.scheme == 'file' and location.netloc.lower() in ('', 'localhost'):
                source = url2pathname(location.path)
            elif location.scheme == 'sandbox' and not location.netloc:
                source = unquote(location.path)
            else:
                return None
        except (OSError, ValueError):
            return None
    for candidate in dict.fromkeys((source, unquote(source), MARKDOWN_ESCAPE.sub(r'\1', unquote(source)))):
        if candidate.startswith('\\\\?\\') and WINDOWS_DRIVE.match(candidate[4:]):
            candidate = candidate[4:]
        if candidate.startswith(('\\\\', '//')) or '\x00' in candidate:
            continue
        path = Path(candidate)
        if path.anchor and not path.is_absolute():
            continue
        paths = (path,) if path.is_absolute() else (root / path for root in roots)
        for current in paths:
            try:
                resolved = current.resolve()
                if not str(resolved).startswith(('\\\\', '//')) and resolved.is_file():
                    return resolved
            except (OSError, ValueError, RuntimeError):
                continue
    return None


def raster_mime(data):
    """Identify a supported raster image using its file signature.

    Params: data -- the file header or the full image.
    Returns: MIME type or None.
    """
    for signature, mime in RASTER_SIGNATURES:
        if data.startswith(signature):
            return mime
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'image/webp'
    if data[4:12] in (b'ftypavif', b'ftypavis'):
        return 'image/avif'
    return None


def read_reference(reference, roots, header_only=False):
    """Read a local raster or its embedded representation within the size limit.

    Params: reference -- metadata from the chat; roots -- local search bases;
    header_only -- check availability with a small read.
    Returns: Image bytes and MIME type.
    """
    source = reference.source
    embedded = None
    offset = 0
    data_url = IMAGE_DATA_URL.match(source)
    if data_url:
        embedded = source
        offset = data_url.end()
    else:
        path = local_path(source, roots)
        if path:
            try:
                if path.stat().st_size <= MAX_IMAGE_BYTES:
                    with path.open('rb') as stream:
                        data = stream.read(IMAGE_HEADER_BYTES if header_only else MAX_IMAGE_BYTES + 1)
                    mime = raster_mime(data)
                    if mime and len(data) <= MAX_IMAGE_BYTES:
                        return data, mime
            except OSError:
                pass
        embedded = reference.fallback_base64
        if embedded:
            data_url = IMAGE_DATA_URL.match(embedded)
            if data_url:
                offset = data_url.end()
    if embedded and len(embedded) - offset <= MAX_ENCODED_IMAGE:
        try:
            end = offset + 4 * (IMAGE_HEADER_BYTES // 3) if header_only else len(embedded)
            data = base64.b64decode(embedded[offset:end], validate=True)
            mime = raster_mime(data)
            if mime and len(data) <= MAX_IMAGE_BYTES:
                return data, mime
        except (binascii.Error, ValueError):
            pass
    raise FileNotFoundError(IMAGE_NOT_FOUND)


class ImageLinks:
    """Issue local image URLs tied to the exact stored record and attachment.

    Author: Codex
    date: 2026-12-01
    """

    def __init__(self, home):
        """Set the local path base and create a signing key for this process.

        Params: home -- Codex history directory.
        Returns: None.
        """
        self.home = home
        self.key = secrets.token_bytes(IMAGE_TOKEN_MAC_BYTES)

    def roots(self, row):
        """Collect the local bases associated with a stored history row.

        Params: row -- thread metadata.
        Returns: Ordered tuple of configured search paths.
        """
        roots = []
        for value in (row.get('cwd'), os.path.dirname(row.get('rollout_path') or ''), str(self.home)):
            if value and not value.startswith(('\\\\', '//')) and Path(value).is_absolute():
                roots.append(Path(value))
        return tuple(dict.fromkeys(roots))

    def create(self, thread_id, item, position):
        """Sign a reference without placing any file paths in the URL.

        Params: thread_id -- stored chat ID; item -- history item;
        position -- zero-based position in its image references.
        Returns: Verifiable same-origin URL.
        """
        payload = json.dumps([thread_id, item['rollout_ordinal'], item['item_id'], position],
                             separators=(',', ':')).encode()
        mac = hmac.digest(self.key, payload, IMAGE_TOKEN_DIGEST)
        token = base64.urlsafe_b64encode(payload + mac).decode().rstrip('=')
        return f'{IMAGE_ROUTE}?key={token}'

    def parse(self, url):
        """Verify that an image URL was issued by this running history browser.

        Params: url -- relative image URL created by this instance.
        Returns: The signed thread ID, ordinal, item ID and image position.
        """
        if not isinstance(url, str) or len(url) > MAX_IMAGE_TOKEN_LENGTH or not url.startswith(f'{IMAGE_ROUTE}?key='):
            raise FileNotFoundError(IMAGE_NOT_FOUND)
        token = url.removeprefix(f'{IMAGE_ROUTE}?key=')
        if not TOKEN_PATTERN.fullmatch(token):
            raise FileNotFoundError(IMAGE_NOT_FOUND)
        try:
            value = base64.b64decode(token + '=' * (-len(token) % 4), altchars=b'-_', validate=True)
        except binascii.Error as error:
            raise FileNotFoundError(IMAGE_NOT_FOUND) from error
        payload, mac = value[:-IMAGE_TOKEN_MAC_BYTES], value[-IMAGE_TOKEN_MAC_BYTES:]
        if not hmac.compare_digest(mac, hmac.digest(self.key, payload, IMAGE_TOKEN_DIGEST)):
            raise FileNotFoundError(IMAGE_NOT_FOUND)
        return json.loads(payload)
