import base64
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import Handler, HistoryStore


IMAGE_BASE64 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/a3cAAAAASUVORK5CYII='
IMAGE_BYTES = base64.b64decode(IMAGE_BASE64)


class HistoryImageTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        home = root / 'codex'
        home.mkdir()
        self.project = root / 'project'
        self.project.mkdir()
        self.rollout = home / 'chat.jsonl'
        self.image = self.project / '图 片 (示例).png'
        self.image.write_bytes(IMAGE_BYTES)
        with closing(sqlite3.connect(home / 'state_5.sqlite')) as connection, connection:
            connection.execute('CREATE TABLE threads(id TEXT PRIMARY KEY, cwd TEXT, rollout_path TEXT, '
                               'created_at INTEGER, updated_at INTEGER)')
            connection.execute('INSERT INTO threads VALUES(?,?,?,?,?)',
                               ('chat', str(self.project), str(self.rollout), 0, 0))
        self.store = HistoryStore(home, root / 'work')
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        server.store = self.store
        self.origin = f'http://127.0.0.1:{server.server_port}'
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)

    def request(self, path):
        with urlopen(self.origin + path, timeout=10) as response:
            return response.read(), response.headers

    def write_rollout(self, events):
        self.rollout.write_text('\n'.join(json.dumps(event) for event in events), encoding='utf-8')

    def items(self):
        content, _ = self.request('/api/thread?id=chat')
        return json.loads(content)['items']

    def test_path_images_and_inline_offsets_are_available_from_signed_links(self):
        inline = f'![界面](<{self.image.name}> "说明")'
        text = (f'🙂 {inline}\n`{inline}`\n```md\n{inline}\n```\n{inline}\n'
                '![missing](not-present.png) ![remote](https://example.invalid/remote.png)')
        file_uri = self.image.as_uri().replace('file:', 'FILE:', 1)
        self.write_rollout([
            {'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
                'type': 'UserMessage', 'content': [
                    {'type': 'localImage', 'path': file_uri},
                    {'type': 'localImage', 'path': 'missing.png'},
                    {'type': 'localImage', 'path': 'https://example.invalid/remote.png'},
                    {'type': {}},
                ]}}},
            {'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
                'type': 'AgentMessage', 'text': text,
            }}},
        ])

        user, agent = self.items()
        self.assertEqual(user['images_missing'], 2)
        self.assertEqual(len(user['images']), 1)
        self.assertEqual(len(agent['images']), 2)
        self.assertEqual(agent['images_missing'], 1)
        first, last = agent['images']
        self.assertEqual(first['source'], self.image.name)
        self.assertEqual(first['start_utf16'], 3)
        self.assertEqual(last['start_utf16'], len(text[:text.rindex(inline)].encode('utf-16-le')) // 2)
        self.assertNotEqual(first['url'], last['url'])
        for image in [*user['images'], *agent['images']]:
            data, headers = self.request(image['url'])
            self.assertEqual(data, IMAGE_BYTES)
            self.assertEqual(headers.get_content_type(), 'image/png')
            self.assertEqual(headers['Cross-Origin-Resource-Policy'], 'same-origin')

        path_url = '/api/image?' + urlencode({'path': self.image})
        prefix, token = first['url'].split('=', 1)
        replaced = 'B' if token[0] == 'A' else 'A'
        with self.assertRaises(HTTPError) as forged:
            self.request(f'{prefix}={replaced}{token[1:]}')
        self.assertEqual(forged.exception.code, 404)
        with self.assertRaises(HTTPError) as unsigned:
            self.request(path_url)
        self.assertEqual(unsigned.exception.code, 404)

    def test_legacy_embedded_images_and_type_checks(self):
        invalid = self.project / 'invalid.png'
        invalid.write_text('<script>alert(1)</script>', encoding='utf-8')
        self.write_rollout([
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'content': [
                {'type': 'input_image', 'image_url': f'data:image/png;base64,{IMAGE_BASE64}'},
                {'type': 'input_image', 'image_url': invalid.as_uri()},
            ]}},
        ])
        user, = self.items()
        self.assertEqual(user['images_missing'], 1)
        image, = user['images']
        self.assertEqual(self.store.read_image(image['url']), (IMAGE_BYTES, 'image/png'))
