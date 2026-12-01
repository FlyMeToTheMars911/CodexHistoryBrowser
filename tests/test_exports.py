import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import unquote
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from exports import ExportManager
from server import Handler


MARKER = 'codex-history-image-' + '1' * 32
IMAGE = {'marker': MARKER, 'url': '/api/image?key=test'}
MARKDOWN = f'\ufeff# 会话\n\n![截图]({MARKER})'


class ExportTest(unittest.TestCase):
    def test_relative_image_links_and_unique_web_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            read_image = Mock(return_value=(b'picture', 'image/png'))
            manager = ExportManager(read_image, root)
            second_marker = 'codex-history-image-' + '2' * 32
            markdown = MARKDOWN + f'\n![重复]({second_marker})'
            images = [IMAGE, {**IMAGE, 'marker': second_marker}]
            result = manager.save_to_downloads('聊天 # (截图).md', markdown, images)
            destination = Path(result['path'])
            text = destination.read_text(encoding='utf-8')
            target = text.split('](')[1].split(')')[0]
            self.assertIn('%23', target)
            self.assertIn('%28', target)
            self.assertEqual(text.count(f']({target})'), 2)
            self.assertEqual((destination.parent / unquote(target)).read_bytes(), b'picture')
            read_image.assert_called_once_with(IMAGE['url'])
            other = manager.save_to_downloads(destination.name, 'without images', [])
            self.assertEqual(Path(other['path']).name, '聊天 # (截图) (2).md')
            self.assertEqual(destination.read_text(encoding='utf-8'), text)

    def test_missing_image_keeps_previous_file_and_cleans_new_export(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / 'old.md'
            destination.write_text('previous', encoding='utf-8')
            manager = ExportManager(Mock(side_effect=FileNotFoundError('image missing')), root)
            with self.assertRaises(FileNotFoundError):
                manager.save(destination, MARKDOWN, [IMAGE])
            with self.assertRaises(FileNotFoundError):
                manager.save_to_downloads('new.md', MARKDOWN, [IMAGE])
            self.assertEqual(destination.read_text(encoding='utf-8'), 'previous')
            self.assertEqual(list(root.iterdir()), [destination])

    def test_web_export_open_actions_require_local_origin_and_saved_token(self):
        with tempfile.TemporaryDirectory() as temporary:
            with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
                server.exports = ExportManager(Mock(), Path(temporary))
                url = f'http://127.0.0.1:{server.server_port}'
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()

                def request(path, data, origin=url):
                    post = Request(url + path, data=json.dumps(data).encode(),
                                   headers={'Content-Type': 'application/json', 'Origin': origin})
                    with urlopen(post, timeout=3) as response:
                        return json.load(response)

                try:
                    payload = {'filename': 'test.md', 'text': 'hello', 'images': []}
                    with self.assertRaises(HTTPError) as cross_origin:
                        request('/api/exports', payload, 'https://example.com')
                    self.assertEqual(cross_origin.exception.code, 403)
                    self.assertFalse(list(Path(temporary).iterdir()))
                    result = request('/api/exports', payload)
                    saved = Path(result['path'])
                    with patch('exports.open_local_path') as open_path:
                        with self.assertRaises(HTTPError) as unknown:
                            request('/api/exports/open', {'export_id': str(saved), 'action': 'file'})
                        self.assertEqual(unknown.exception.code, 400)
                        args = {'export_id': result['export_id']}
                        self.assertEqual(request('/api/exports/open', {**args, 'action': 'file'}), {'opened': True})
                        self.assertEqual(request('/api/exports/open', {**args, 'action': 'folder'}), {'opened': True})
                        self.assertEqual([call.args[0] for call in open_path.call_args_list], [saved, saved.parent])
                finally:
                    server.shutdown()
                    worker.join()


if __name__ == '__main__':
    unittest.main()
