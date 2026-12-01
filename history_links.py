"""Sign references to attachments in stored history records."""

import base64
import binascii
import hmac
import json
import os
from pathlib import Path
import re
import secrets


TOKEN_DIGEST = 'sha256'
TOKEN_MAC_BYTES = 32
MAX_TOKEN_LENGTH = 2048
TOKEN_PATTERN = re.compile(r'[A-Za-z0-9_-]+')
WINDOWS_PATH_PREFIX = '\\\\?\\'
NETWORK_PATH_PREFIXES = ('\\\\', '//')


class HistoryLinks:
    """Issue keys tied to an occurrence in a stored record.

    Author: Codex
    date: 2026-12-01
    """

    def __init__(self, home, missing_message):
        """Create an independent signing key for this reference type.

        Params: home -- Codex history directory; missing_message -- lookup error text.
        Returns: None.
        """
        self.home = home
        self.missing_message = missing_message
        self.key = secrets.token_bytes(TOKEN_MAC_BYTES)

    def roots(self, row):
        """Collect the local bases associated with a stored history row.

        Params: row -- thread metadata.
        Returns: Ordered tuple of configured search paths.
        """
        roots = []
        for recorded in (row.get('cwd'), os.path.dirname(row.get('rollout_path') or ''), str(self.home)):
            if not recorded:
                continue
            value = recorded.removeprefix(WINDOWS_PATH_PREFIX)
            path = Path(value)
            if not value.startswith(NETWORK_PATH_PREFIXES) and path.is_absolute():
                roots.append(path)
        return tuple(dict.fromkeys(roots))

    def create(self, thread_id, item, position):
        """Sign a reference without placing any file paths in the key.

        Params: thread_id -- stored chat ID; item -- history item; position -- reference index.
        Returns: URL-safe signed key.
        """
        payload = json.dumps([thread_id, item['rollout_ordinal'], item['item_id'], position],
                             separators=(',', ':')).encode()
        mac = hmac.digest(self.key, payload, TOKEN_DIGEST)
        return base64.urlsafe_b64encode(payload + mac).decode().rstrip('=')

    def parse(self, token):
        """Verify that this instance issued the reference key.

        Params: token -- signed key from a history response.
        Returns: The signed thread ID, ordinal, item ID and reference index.
        """
        if not isinstance(token, str) or len(token) > MAX_TOKEN_LENGTH or not TOKEN_PATTERN.fullmatch(token):
            raise FileNotFoundError(self.missing_message)
        try:
            value = base64.b64decode(token + '=' * (-len(token) % 4), altchars=b'-_', validate=True)
        except binascii.Error as error:
            raise FileNotFoundError(self.missing_message) from error
        payload, mac = value[:-TOKEN_MAC_BYTES], value[-TOKEN_MAC_BYTES:]
        if not hmac.compare_digest(mac, hmac.digest(self.key, payload, TOKEN_DIGEST)):
            raise FileNotFoundError(self.missing_message)
        return json.loads(payload)
