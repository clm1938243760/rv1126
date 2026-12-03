from __future__ import annotations
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gadget_msc_printer.intake.web import install
from gadget_msc_printer.web import ConfigWebApp
from gadget_msc_printer.auth import SessionStore


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.controller = SimpleNamespace(run=self.root, start=AsyncMock(), close=AsyncMock())
        self.controller.config = {'preview_enabled': True}
        self.controller.sync_preview_service = AsyncMock()
        self.controller.save_config = lambda payload: self.controller.config.update(payload) or self.controller.config
        application = SimpleNamespace(config_path=self.root / 'config.yaml', config=SimpleNamespace(runtime=SimpleNamespace(data_dir=str(self.root))), app=web.Application())
        with patch('gadget_msc_printer.intake.web.IntakeController', return_value=self.controller): install(application)
        self.client = TestClient(TestServer(application.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def test_snapshot_returns_encoded_bytes_without_another_lossy_conversion(self):
        from PIL import Image
        path = self.root / 'preview.jpg'
        Image.new('RGB', (64, 48), (30, 60, 90)).save(path, 'JPEG')
        response = await self.client.get('/api/recognition/preview')
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.read(), path.read_bytes())
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

    async def test_stale_snapshot_is_not_presented_as_live(self):
        path = self.root / 'preview.jpg'
        path.write_bytes(b'old-frame')
        os.utime(path, (time.time() - 30, time.time() - 30))
        response = await self.client.get('/api/recognition/preview')
        self.assertEqual(response.status, 503)

    async def test_proxy_is_restricted_to_reader_and_whep_paths(self):
        with patch('gadget_msc_printer.intake.web.ClientSession') as session:
            response = await self.client.get('/api/recognition/video/unknown-resource')
            self.assertEqual(response.status, 404)
            session.assert_not_called()

    async def test_whep_location_stays_on_authenticated_https_origin(self):
        upstream = SimpleNamespace(status=201, headers={'Location': '/camera/whep/session-id', 'Content-Type': 'application/sdp'}, read=AsyncMock(return_value=b'v=0\r\n'))
        class Response:
            async def __aenter__(self): return upstream
            async def __aexit__(self, *args): pass
        request = Mock(return_value=Response())
        class Session:
            async def __aenter__(self): return SimpleNamespace(request=request)
            async def __aexit__(self, *args): pass
        with patch('gadget_msc_printer.intake.web.ClientSession', return_value=Session()):
            response = await self.client.post('/api/recognition/video/camera/whep', data='v=0\r\n', headers={'Content-Type': 'application/sdp'})
        self.assertEqual(response.status, 201)
        self.assertEqual(response.headers['Location'], '/api/recognition/video/camera/whep/session-id')
        self.assertEqual(await response.read(), b'v=0\r\n')
        self.assertEqual(request.call_args.args[:2], ('POST', 'http://127.0.0.1:8891/camera/whep'))

    async def test_disabled_preview_blocks_snapshot_and_webrtc_and_syncs_service(self):
        from PIL import Image
        path = self.root / 'preview.jpg'
        Image.new('RGB', (64, 48), (30, 60, 90)).save(path, 'JPEG')
        update = await self.client.put('/api/recognition/config', json={'preview_enabled': False})
        self.assertEqual(update.status, 200)
        self.controller.sync_preview_service.assert_awaited_once()

        snap = await self.client.get('/api/recognition/preview')
        self.assertEqual(snap.status, 503)
        self.assertIn('摄像头预览已关闭', await snap.text())

        with patch('gadget_msc_printer.intake.web.ClientSession') as session:
            whep = await self.client.post('/api/recognition/video/camera/whep', data='v=0\r\n')
            self.assertEqual(whep.status, 503)
            self.assertIn('摄像头预览已关闭', await whep.text())
            session.assert_not_called()


class PreviewAccessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        gateway = object.__new__(ConfigWebApp)
        gateway.sessions = SessionStore(1)
        self.session = gateway.sessions.create('test')
        app = web.Application(middlewares=[gateway.security_middleware])
        async def ok(request): return web.Response(text='ok')
        app.router.add_post('/api/recognition/video/camera/whep', ok)
        app.router.add_put('/api/recognition/config', ok)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self): await self.client.close()

    async def test_preview_signaling_requires_login(self):
        response = await self.client.post('/api/recognition/video/camera/whep')
        self.assertEqual(response.status, 401)

    async def test_preview_signaling_rejects_foreign_origin(self):
        headers = {'Cookie': 'gmp_session=' + self.session.token, 'Origin': 'https://other.invalid'}
        response = await self.client.post('/api/recognition/video/camera/whep', headers=headers)
        self.assertEqual(response.status, 403)

    async def test_authenticated_video_does_not_relax_business_csrf(self):
        headers = {'Cookie': 'gmp_session=' + self.session.token, 'Origin': str(self.client.make_url('/').origin())}
        response = await self.client.post('/api/recognition/video/camera/whep', headers=headers)
        self.assertEqual(response.status, 200)
        response = await self.client.put('/api/recognition/config', headers=headers, json={})
        self.assertEqual(response.status, 403)


if __name__ == '__main__': unittest.main()
