"""Recognize local file references in stored chat messages."""

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import unquote, urlsplit

from exports import RESERVED_FILENAME, WINDOWS_PLATFORM, open_local_path
from history_images import MARKDOWN_ESCAPE, URI_SCHEME, WINDOWS_DRIVE


EXTENDED_DRIVE_PREFIX = '\\\\?\\'
REMOTE_PREFIXES = ('\\\\', '//')
FILE_SUFFIX = re.compile(r'\.[a-zA-Z0-9_-]{1,24}$')
LINE_SUFFIX = re.compile(r'(?::\d+(?::\d+)?|#L\d+(?:-L?\d+)?)$', re.IGNORECASE)
CONTROL_CHARACTER = re.compile(r'[\x00-\x1f\x7f]')
FENCE = re.compile(r'^[ \t]*(`{3,}|~{3,})(.*)')
TRAILING_PUNCTUATION = '.,;!?'
STANDALONE_PATH = re.compile(r'^[ \t]*(?:(?:[-+*]|\d+[.)])[ \t]+)?(?P<path>/?[A-Za-z]:[\\/][^`\r\n]+)$')
COMMAND_ARGUMENT = re.compile(r'\s+(?:--?|/)[A-Za-z][A-Za-z0-9-]*(?=[:=\s]|$)')
WINDOWS_INVALID_CHAR = re.compile(r'[<>"|?*]')
ABSOLUTE_START = r'(?:\\\\\?\\[A-Za-z]:[\\/]|/?[A-Za-z]:[\\/]|[A-Za-z][A-Za-z\d+.-]*:/|\\\\|/)'
MENTION = re.compile(
    r'(?P<ticks>`+)(?P<code>[^\r\n]*?)(?P=ticks)(?!`)|'
    r'(?P<image>!)?\[(?P<label>(?:\\.|\[[^\[\]\r\n]*\]|[^\[\]\\\r\n])*)\]\([ \t]*'
    r'(?:<(?P<destination_angle>[^<>\r\n]+)>|'
    r'(?P<destination>(?:\\[() ]|\([^()\r\n]*\)|[^()\\<>\r\n]|\\(?![() ]))+?))'
    r'(?:[ \t]+(?:"[^"\r\n]*"|\'[^\'\r\n]*\'|\([^()\r\n]*\)))?[ \t]*\)|'
    r'<(?P<angle>[^<>\r\n]+)>|'
    r'(?P<quote>[\'\"])(?P<quoted>' + ABSOLUTE_START + r'[^\'\"\r\n]*)(?P=quote)|'
    r'(?<![A-Za-z0-9_./\\])(?P<bare>' + ABSOLUTE_START + r'[^\s`<>\[\]{}*|\'\"，。！？；、：]+)'
)
ASSOCIATED_SUFFIXES = frozenset((
    '.7z', '.avif', '.bmp', '.bz2', '.csv', '.doc', '.docx', '.epub', '.gif', '.gz', '.heic', '.htm',
    '.html', '.ico', '.jpeg', '.jpg', '.m4a', '.md', '.mkv', '.mov', '.mp3', '.mp4', '.odf', '.odp',
    '.ods', '.odt', '.ogg', '.pdf', '.png', '.ppt', '.pptx', '.rar', '.rtf', '.svg', '.tar', '.tif',
    '.tiff', '.tsv', '.txt', '.wav', '.webm', '.webp', '.xls', '.xlsx', '.xz', '.zip',
))
LAUNCHER_SUFFIXES = frozenset((
    '.app', '.appref-ms', '.application', '.com', '.cpl', '.desktop', '.dll', '.exe', '.hta', '.inf',
    '.jar', '.lnk', '.msc', '.msi', '.msp', '.pif', '.reg', '.scf', '.scr', '.sys', '.url', '.website',
))


@dataclass(frozen=True)
class FileReference:
    """A local file mention and its range in the original message.

    Author: Codex
    date: 2026-12-01
    """

    source: str
    label: str
    markup: str
    start_utf16: int


def normalize_source(raw, *, relative=False, markdown=False):
    """Extract the filesystem path from a local path or URI in chat.

    Params: raw -- recorded destination; relative -- accept a relative Markdown path;
    markdown -- decode Markdown path escapes and percent encoding.
    Returns: A normalized path or None for a remote or ambiguous destination.
    """
    source = raw.strip()
    extended = source.removeprefix(EXTENDED_DRIVE_PREFIX)
    if WINDOWS_DRIVE.match(extended):
        source = extended
    if source.startswith(REMOTE_PREFIXES):
        return None
    if not WINDOWS_DRIVE.match(source) and URI_SCHEME.match(source):
        try:
            uri = urlsplit(source)
        except ValueError:
            return None
        if (uri.scheme == 'file' and uri.netloc.lower() in ('', 'localhost') and not uri.query
                and (uri.path.startswith('/') or WINDOWS_DRIVE.match(uri.path))):
            source = uri.path
        elif uri.scheme == 'sandbox' and not uri.netloc and not uri.query and uri.path.startswith('/'):
            source = uri.path
        else:
            return None
        markdown = True
    source = LINE_SUFFIX.sub('', source)
    if markdown:
        # A backslash-style drive path uses backslashes as real separators.
        if not re.match(r'^/?[A-Za-z]:\\', source):
            source = MARKDOWN_ESCAPE.sub(r'\1', source)
        source = unquote(source)
    source = source.replace('\\', '/')
    if source.startswith('/') and WINDOWS_DRIVE.match(source[1:]):
        source = source[1:]
    drive = WINDOWS_DRIVE.match(source)
    if not source or source.startswith('//') or source.endswith('/') or CONTROL_CHARACTER.search(source):
        return None
    if ':' in (source[2:] if drive else source):
        return None
    if drive:
        parts = source[3:].split('/')
        if WINDOWS_INVALID_CHAR.search(source) or any(
            RESERVED_FILENAME.fullmatch(part.split('.', 1)[0].rstrip(' ')) for part in parts
        ):
            return None
    if drive or source.startswith('/') or (relative and (source.startswith(('./', '../')) or FILE_SUFFIX.search(source))):
        return source
    return None


def bare_path(text):
    """Trim surrounding prose punctuation from an unquoted path.

    Params: text -- candidate path captured from plain text.
    Returns: Candidate with terminal punctuation and unmatched closing parentheses removed.
    """
    excess_closings = text.count(')') - text.count('(')
    end = len(text)
    while end:
        last = text[end - 1]
        if last in TRAILING_PUNCTUATION:
            end -= 1
        elif last == ')' and excess_closings > 0:
            end -= 1
            excess_closings -= 1
        else:
            break
    return text[:end]


def file_references(text):
    """Yield local file mentions outside fenced code in source order.

    Params: text -- visible message Markdown as stored in history.
    Returns: File references including UTF-16 positions for browser rendering.
    """
    if not isinstance(text, str) or ('/' not in text and '\\' not in text and '](' not in text):
        return
    fence = None
    offset = 0
    for line in text.splitlines(keepends=True):
        marker = FENCE.match(line)
        cursor = 0
        if marker and not fence:
            fence = marker[1]
        elif fence and marker and marker[1].startswith(fence) and not marker[2].strip():
            fence = None
        elif not fence:
            for start, source, label, markup in line_references(line):
                offset += len(line[cursor:start].encode('utf-16-le', errors='surrogatepass')) // 2
                cursor = start
                yield FileReference(source, label, markup, offset)
        offset += len(line[cursor:].encode('utf-16-le', errors='surrogatepass')) // 2


def line_references(line):
    """Extract references and character offsets from one line of prose.

    Params: line -- message line outside fenced code.
    Returns: Tuples of source offset, path, label and original Markdown.
    """
    standalone = STANDALONE_PATH.fullmatch(line.rstrip('\r\n'))
    if standalone:
        raw = bare_path(standalone['path'].rstrip())
        source = normalize_source(raw)
        first_word = raw.split(maxsplit=1)[0]
        if (source and ' ' in raw and FILE_SUFFIX.search(source) and not COMMAND_ARGUMENT.search(raw)
                and not FILE_SUFFIX.search(LINE_SUFFIX.sub('', first_word))):
            yield standalone.start('path'), source, source.rsplit('/', 1)[-1], raw
            return
    for match in MENTION.finditer(line):
        start = match.start()
        escape_start = start
        while escape_start and line[escape_start - 1] == '\\':
            escape_start -= 1
        if match['image'] or (start - escape_start) % 2:
            continue
        label = match['label']
        markup = match[0]
        if label is not None:
            raw = match['destination_angle'] or match['destination']
        elif match['bare'] is not None:
            raw = markup = bare_path(match['bare'])
        else:
            raw = match['code'] if match['code'] is not None else match['angle'] or match['quoted']
        markdown = label is not None or match['angle'] is not None
        source = normalize_source(raw, relative=label is not None, markdown=markdown)
        spaced_code = match['code'] is not None and any(ch.isspace() for ch in raw.strip())
        if not source or ((match['bare'] is not None or spaced_code) and not FILE_SUFFIX.search(source)):
            continue
        if spaced_code and COMMAND_ARGUMENT.search(raw):
            continue
        label = (label or '').strip().strip('`').strip()
        path_label = ('/' in label or '\\' in label) and normalize_source(label, relative=True, markdown=True)
        label = source.rsplit('/', 1)[-1] if not label or path_label else MARKDOWN_ESCAPE.sub(r'\1', label)
        yield start, source, label, markup


def resolve_reference(source, roots):
    """Resolve a normalized reference against the current local filesystem.

    Params: source -- normalized path from the recorded message; roots -- local relative search bases.
    Returns: Resolved existing file path or None.
    """
    if (WINDOWS_DRIVE.match(source) and os.name != 'nt') or source.startswith(REMOTE_PREFIXES):
        return None
    path = Path(source)
    if path.anchor and not path.is_absolute():
        return None
    for candidate in (path,) if path.is_absolute() else (root / path for root in roots):
        try:
            resolved = candidate.resolve()
            if not str(resolved).startswith(REMOTE_PREFIXES) and resolved.is_file():
                return resolved
        except (OSError, ValueError, RuntimeError):
            continue
    return None


def open_history_path(path):
    """Open a resolved chat file through its associated viewer or a text editor.

    Params: path -- existing file resolved from a stored reference.
    Returns: None after requesting the operating system to open the file.
    """
    suffix = path.suffix.lower()
    if suffix in LAUNCHER_SUFFIXES:
        raise ValueError('此文件类型可通过“打开所在文件夹”定位')
    if suffix in ASSOCIATED_SUFFIXES:
        open_local_path(path)
        return
    # Script associations can execute the file, so open source files as text.
    if sys.platform == WINDOWS_PLATFORM:
        notepad = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'notepad.exe'
        command = [str(notepad)]
    elif sys.platform == 'darwin':
        command = ['/usr/bin/open', '-a', 'TextEdit']
    else:
        editors = ('gnome-text-editor', 'gedit', 'kate', 'mousepad', 'xed', 'leafpad')
        program = next((entry for name in editors if (entry := shutil.which(name))), None)
        if program is None:
            raise OSError('未找到可用的文本编辑器，请通过“打开所在文件夹”定位')
        command = [program]
    subprocess.Popen([*command, str(path)])
