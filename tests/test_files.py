from contextlib import closing
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import call, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from exports import NO_FILE_ASSOCIATION, open_local_path
from history_files import file_references
from server import Handler, HistoryStore


class HistoryFileReferenceTest(unittest.TestCase):
    def test_markdown_reference_offsets_and_code_exclusion(self):
        markdown = '[源码](/E:/workspace/src/Example.java:31:7)'
        angled = '[整理文档](<E:/workspace/中文目录/示例 (副本).md>)'
        text = (f'🙂 {markdown}\n{angled}\n![图片](/E:/workspace/image.png)\n'
                '[外部](https://example.invalid/guide.md)\n'
                '[远程](file://server/share/guide.md)\n'
                '```md\n[E:/workspace/example.md](E:/workspace/example.md)\n```')

        references = list(file_references(text))

        self.assertEqual([(ref.markup, ref.label) for ref in references],
                         [(markdown, '源码'), (angled, '整理文档')])
        self.assertEqual(references[0].start_utf16, 3)
        self.assertEqual(references[1].start_utf16, len(f'🙂 {markdown}\n'.encode('utf-16-le')) // 2)

    def test_windows_paths_relative_links_and_legacy_file_uris(self):
        samples = (
            (r'E:\workspace\src\Example.java:18', 'E:/workspace/src/Example.java', 'Example.java'),
            ('`E:/workspace/notes/Example note.md`', 'E:/workspace/notes/Example note.md', 'Example note.md'),
            ('E:/workspace/notes/Example note.md', 'E:/workspace/notes/Example note.md', 'Example note.md'),
            ('[笔记](./notes.md#L7-L9)', './notes.md', '笔记'),
            ('[预览](file:///E:/workspace/notes/Example%20note.md)',
             'E:/workspace/notes/Example note.md', '预览'),
            ('[E:/workspace/notes/notes.md](E:/workspace/notes/notes.md)',
             'E:/workspace/notes/notes.md', 'notes.md'),
        )
        for markup, source, label in samples:
            with self.subTest(markup=markup):
                reference, = file_references(markup)
                self.assertEqual((reference.markup, reference.source, reference.label), (markup, source, label))

    def test_windows_uses_the_system_default_for_each_file_type(self):
        paths = [Path('E:/workspace') / name for name in ('bundle.7z', 'Example.java', 'setup.cmd', 'tool.lnk')]
        with (patch('exports.sys.platform', 'win32'),
              patch('exports.os.startfile', create=True) as startfile,
              patch('exports.subprocess.Popen') as launch):
            for path in paths:
                open_local_path(path, fallback_to_notepad=False)
            self.assertEqual(startfile.call_args_list, [call(str(path)) for path in paths])
            launch.assert_not_called()

    def test_windows_without_a_default_association_reports_it(self):
        error = OSError('No file association')
        error.winerror = NO_FILE_ASSOCIATION
        with (tempfile.TemporaryDirectory() as temporary,
              patch('exports.sys.platform', 'win32'),
              patch('exports.os.startfile', create=True, side_effect=error),
              patch('exports.subprocess.Popen') as launch):
            path = Path(temporary) / 'example.unassociated'
            path.touch()
            with self.assertRaisesRegex(ValueError, '默认打开方式'):
                open_local_path(path, fallback_to_notepad=False)
            launch.assert_not_called()


class HistoryFileApiTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        home = root / 'codex'
        home.mkdir()
        self.project = root / 'project'
        self.project.mkdir()
        self.target = self.project / '本地文档 (副本).md'
        self.target.write_text('# 本地文件', encoding='utf-8')
        self.missing = self.project / '已移走.txt'
        recorded_cwd = '\\\\?\\' + str(self.project) if os.name == 'nt' else str(self.project)
        rollout = home / 'chat.jsonl'
        records = [
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
             'content': [{'type': 'input_text', 'text': f'[已移走](<{self.missing.as_posix()}>)'}]}},
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant',
             'content': [{'type': 'output_text', 'text': f'🙂 [查看文件](<./{self.target.name}:2>)'}]}},
        ]
        rollout.write_text('\n'.join(json.dumps(record) for record in records) + '\n', encoding='utf-8')
        with closing(sqlite3.connect(home / 'state_5.sqlite')) as connection, connection:
            connection.execute('CREATE TABLE threads(id TEXT PRIMARY KEY, cwd TEXT, rollout_path TEXT, '
                               'created_at INTEGER, updated_at INTEGER)')
            connection.execute('INSERT INTO threads VALUES(?,?,?,?,?)',
                               ('chat', recorded_cwd, str(rollout), 0, 0))
        store = HistoryStore(home, root / 'work')
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        server.store = store
        self.origin = f'http://127.0.0.1:{server.server_port}'
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)

    def file_items(self):
        with urlopen(self.origin + '/api/thread?id=chat', timeout=5) as response:
            return [item['files'][0] for item in json.load(response)['items']]

    def post(self, action, key=None, **fields):
        origin = fields.pop('origin', self.origin)
        request = Request(self.origin + '/api/files', json.dumps(dict(key=key, action=action, **fields)).encode(),
                          {'Content-Type': 'application/json', 'Origin': origin})
        with urlopen(request, timeout=5) as response:
            return json.load(response)

    def test_existing_file_can_be_opened_or_revealed_and_is_checked_again(self):
        missing, present = self.file_items()
        self.assertEqual((missing['label'], present['label'], present['start_utf16']), ('已移走', '查看文件', 3))
        with patch('server.open_local_path') as open_path:
            self.assertEqual(self.post('check', present['key']), {'available': True})
            open_path.assert_not_called()

            self.assertEqual(self.post('file', present['key']), {'opened': True})
            self.assertEqual(self.post('folder', present['key']), {'opened': True})
            self.assertEqual(open_path.call_args_list,
                             [call(self.target, fallback_to_notepad=False), call(self.project)])

            self.target.unlink()
            for action, reference in [('check', missing), ('file', present), ('folder', present)]:
                with self.subTest(action=action), self.assertRaises(HTTPError) as error:
                    self.post(action, reference['key'])
                self.assertEqual(error.exception.code, 404)
            self.missing.touch()
            self.assertEqual(self.post('check', missing['key']), {'available': True})
            self.assertEqual(open_path.call_count, 2)

    def test_endpoint_rejects_cross_origin_forged_keys_and_direct_paths(self):
        _, present = self.file_items()
        with patch('server.open_local_path') as open_file:
            with self.assertRaises(HTTPError) as cross_origin:
                self.post('file', present['key'], origin='https://example.invalid')
            self.assertEqual(cross_origin.exception.code, 403)

            key = present['key']
            forged = ('B' if key[0] == 'A' else 'A') + key[1:]
            with self.assertRaises(HTTPError) as unknown:
                self.post('file', forged)
            self.assertEqual(unknown.exception.code, 404)

            with self.assertRaises(HTTPError) as direct:
                self.post('file', path=str(self.target))
            self.assertIn(direct.exception.code, (400, 404))
            open_file.assert_not_called()
