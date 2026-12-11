import base64
import io
import http.client
import json
import threading
import tempfile
from pathlib import Path
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from app.inference import BusyError, Generator, decode_image, resolve_seed
from app.server import Handler


class InferenceValidationTests(unittest.TestCase):
    def test_text_and_numeric_seeds(self):
        self.assertEqual(resolve_seed("42"), 42)
        self.assertEqual(resolve_seed("  hello  "), 754077114)
        self.assertEqual(resolve_seed("hello"), resolve_seed("hello"))
        self.assertNotEqual(resolve_seed("hello"), resolve_seed("Hello"))
        for value in (-1, 2147483648, True, "-1", "a" * 129):
            with self.subTest(value=value), self.assertRaises(ValueError):
                resolve_seed(value)

    def test_image_and_mask_validation(self):
        from PIL import Image
        def data(image):
            buf = io.BytesIO()
            image.save(buf, format="PNG")
            return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        image = data(Image.new("RGB", (512, 512), "blue"))
        mask = data(Image.new("L", (512, 512), 0))
        self.assertEqual(decode_image(image, "RGB", 512, 512).size, (512, 512))
        for image_data, width in [(image, 768), ("data:image/png;base64,broken", 512)]:
            with self.assertRaises(ValueError):
                decode_image(image_data, "RGB", width, 512)
        with self.assertRaisesRegex(ValueError, "Paint"):
            Generator().generate("test", width=512, height=512, image=image, mask=mask)
        with self.assertRaisesRegex(ValueError, "Both"):
            Generator().generate("test", width=512, height=512, mask=mask)
        for strength in (0.1, 1.5, True, "0.5"):
            with self.subTest(strength=strength), self.assertRaisesRegex(ValueError, "Strength"):
                Generator().generate("test", width=512, height=512, image=image, strength=strength)
        for args in (dict(strength=0.5), dict(image=image, mask=mask, strength=0.5)):
            with self.assertRaisesRegex(ValueError, "image-to-image"):
                Generator().generate("test", width=512, height=512, **args)

    def test_deleted_output_directory_fails_before_inference(self):
        import os
        from app.inference import StorageError
        previous = os.getcwd()
        directory = tempfile.mkdtemp()
        try:
            # A deleted directory that is still in use, like a removed bind-mount source.
            os.chdir(directory); os.rmdir(directory)
            with patch('app.inference.OUTPUT', Path('.')), self.assertRaisesRegex(StorageError, 'deleted'):
                Generator().generate('test', width=512, height=512)
        finally:
            os.chdir(previous)

    def test_bad_inputs_and_busy(self):
        generator = Generator()
        for args in [dict(prompt=''), dict(prompt='a', width=513), dict(prompt='a', seed=-1), dict(prompt='a', width=True)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                generator.generate(**args)
        generator.lock.acquire()
        try:
            with self.assertRaises(BusyError):
                generator.generate('test')
        finally:
            generator.lock.release()


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port)
        conn.request(method, path, body, headers or {})
        response = conn.getresponse()
        result = response.status, response.read()
        conn.close()
        return result

    def test_ui_and_status(self):
        self.assertEqual(self.request('GET', '/')[0], 200)
        self.assertEqual(self.request('GET', '/?source=share')[0], 200)
        self.assertEqual(json.loads(self.request('GET', '/api/status')[1])['state'], 'idle')
        self.assertEqual(self.request('GET', '/images/../../README.md')[0], 404)

    def test_showcase_lists_only_generated_images_newest_first(self):
        with tempfile.TemporaryDirectory() as directory, patch('app.server.OUTPUT', Path(directory)):
            self.assertEqual(json.loads(self.request('GET', '/api/showcase')[1]), {'images': [], 'total': 0, 'next_cursor': None})
            older = Path(directory) / '11111111-1111-1111-1111-111111111111.png'
            newer = Path(directory) / '22222222-2222-2222-2222-222222222222.png'
            older.write_bytes(b'old')
            newer.write_bytes(b'new')
            import os
            os.utime(older, (1, 1))
            os.utime(newer, (2, 2))
            (Path(directory) / 'other.png').write_bytes(b'ignored')
            images = json.loads(self.request('GET', '/api/showcase')[1])['images']
            self.assertEqual([item['url'] for item in images], ['/images/' + newer.name, '/images/' + older.name])
            self.assertEqual(self.request('GET', '/showcase')[0], 200)
            self.assertNotIn(b'/showcase', self.request('GET', '/')[1])

    def test_showcase_pages_with_a_stable_cursor(self):
        import os
        with tempfile.TemporaryDirectory() as directory, patch('app.server.OUTPUT', Path(directory)):
            names = [f'{i:08x}-0000-0000-0000-000000000000.png' for i in range(5)]
            for i, name in enumerate(names):
                (Path(directory) / name).write_bytes(b'x')
                os.utime(Path(directory) / name, (i + 1, i + 1))
            # Two images share a timestamp; the name breaks the tie.
            os.utime(Path(directory) / names[3], (4, 4)); os.utime(Path(directory) / names[2], (4, 4))
            seen, cursor = [], None
            while True:
                query = '/api/showcase?limit=2' + (f'&cursor={cursor}' if cursor else '')
                page = json.loads(self.request('GET', query)[1])
                self.assertEqual(page['total'], 5 if len(seen) < 2 else 6)
                self.assertLessEqual(len(page['images']), 2)
                seen += [item['url'].rsplit('/', 1)[1] for item in page['images']]
                if len(seen) == 2:
                    # A new image during browsing must not shift later pages.
                    newest = Path(directory) / 'ffffffff-0000-0000-0000-000000000000.png'
                    newest.write_bytes(b'x'); os.utime(newest, (99, 99))
                cursor = page['next_cursor']
                if not cursor:
                    break
            self.assertEqual(seen, [names[4], names[3], names[2], names[1], names[0]])
            for query in ('limit=0', 'limit=101', 'limit=abc', 'limit=%C2%B2', 'cursor=bad', 'cursor=1_../x.png'):
                self.assertEqual(self.request('GET', '/api/showcase?' + query)[0], 400, query)

    def test_generate_validation_and_origin(self):
        body = json.dumps({'prompt': '', 'width': 1024})
        self.assertEqual(self.request('POST', '/api/generate', body)[0], 400)
        self.assertEqual(self.request('POST', '/api/generate', body, {'Origin': 'https://evil.example'})[0], 403)
        with patch.dict('os.environ', {'ZTURBO_ALLOWED_ORIGINS': 'https://trusted.example'}), patch('app.server.engine.generate', return_value={'seed': 42}):
            self.assertEqual(self.request('POST', '/api/generate', json.dumps({'prompt':'test'}), {'Origin': 'https://trusted.example'})[0], 200)
        with patch('app.server.engine.generate', return_value={'seed': 42}):
            self.assertEqual(json.loads(self.request('POST', '/api/generate', json.dumps({'prompt':'test'}))[1])['seed'], 42)


if __name__ == '__main__':
    unittest.main()
