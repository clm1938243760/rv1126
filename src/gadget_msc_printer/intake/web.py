from __future__ import annotations
import asyncio
import re
import time
from urllib.parse import urlsplit
from aiohttp import web, ClientSession, ClientTimeout, ClientError

from .controller import IntakeController
from .report_activity import RESULT_SECONDS, last_received


def install(application):
    def report_status():
        return {'upload_enabled': application.uploader.config.enabled,
                'counts': application.uploader.store.counts(),
                'activity': application.uploader.store.display_activity(time.time() - RESULT_SECONDS),
                'received_at': last_received()}
    controller = IntakeController(application.config_path, application.config.runtime.data_dir, report_provider=report_status)
    application.intake = controller

    async def config_get(request): return web.json_response({'ok': True, 'config': controller.config})

    async def config_put(request):
        previous_preview = getattr(controller, 'config', {}).get('preview_enabled', True)
        previous_source = getattr(controller, 'config', {}).get('source_mode', 'ocr')
        try: value = controller.save_config(await request.json())
        except (ValueError, TypeError, KeyError) as exc: return web.json_response({'ok': False, 'error': str(exc)}, status=400)
        except RuntimeError as exc: return web.json_response({'ok': False, 'error': str(exc)}, status=409)
        if value.get('source_mode', 'ocr') != previous_source and hasattr(controller, 'sync_camera_service'):
            await controller.sync_camera_service()
        elif value.get('preview_enabled', True) != previous_preview and hasattr(controller, 'sync_preview_service'):
            await controller.sync_preview_service()
        return web.json_response({'ok': True, 'config': value})

    async def status(request): return web.json_response({'ok': True, **controller.snapshot()})

    async def mouse_preview(request):
        try:
            point = await controller.preview_mouse(await request.json())
        except (ValueError, TypeError) as exc:
            return web.json_response({'ok': False, 'error': str(exc)}, status=400)
        except RuntimeError as exc:
            return web.json_response({'ok': False, 'error': str(exc)}, status=409)
        return web.json_response({'ok': True, **point})

    async def qr_test(request):
        try:
            body = await request.json() if request.can_read_body else None
        except Exception:
            body = None
        override = body.get('config') if isinstance(body, dict) and 'config' in body else None
        test_code = str(body.get('code') or '').strip() if isinstance(body, dict) else ''
        test_param_name = str(body.get('param_name') or '').strip() if isinstance(body, dict) else ''
        try:
            if test_code:
                result = await controller.test_qr_query(test_code, override, param_name=test_param_name)
            else:
                result = await controller.test_qr_scan(override)
        except (ValueError, TypeError) as exc:
            return web.json_response({'ok': False, 'error': str(exc)}, status=400)
        except RuntimeError as exc:
            return web.json_response({'ok': False, 'error': str(exc)}, status=409)
        return web.json_response({'ok': True, **result})

    async def qr_reset(request):
        try:
            snap = controller.reset_qr_round()
        except RuntimeError as exc:
            return web.json_response({'ok': False, 'error': str(exc)}, status=409)
        return web.json_response({'ok': True, **snap})

    async def screen_guard_devices(request):
        data = await controller.list_screen_devices()
        return web.json_response({'ok': True, **data})

    async def hid_scanner_devices(request):
        data = await controller.list_hid_scanners()
        return web.json_response({'ok': True, **data})

    async def screen_guard_frame(request):
        device = str(request.query.get('device') or '').strip()
        override = {'device': device} if device else None
        try:
            data = await controller.grab_screen_frame(override)
        except RuntimeError as exc:
            return web.json_response({'ok': False, 'error': str(exc)}, status=503)
        return web.Response(body=data, content_type='image/jpeg', headers={'Cache-Control': 'no-store'})

    async def screen_guard_capture_template(request):
        try:
            body = await request.json() if request.can_read_body else None
        except Exception:
            body = None
        override = body if isinstance(body, dict) else None
        try:
            info = await controller.capture_screen_template(override)
        except RuntimeError as exc:
            return web.json_response({'ok': False, 'error': str(exc)}, status=503)
        return web.json_response({'ok': True, **info})

    async def screen_guard_template(request):
        try:
            data = await controller.read_screen_template()
        except FileNotFoundError:
            raise web.HTTPNotFound(text='尚未截取基准画面')
        return web.Response(body=data, content_type='image/jpeg', headers={'Cache-Control': 'no-store'})

    async def screen_guard_test(request):
        try:
            body = await request.json() if request.can_read_body else None
        except Exception:
            body = None
        override = body if isinstance(body, dict) else None
        try:
            result = await controller.test_screen_guard(override)
        except (ValueError, TypeError) as exc:
            return web.json_response({'ok': False, 'error': str(exc)}, status=400)
        return web.json_response({'ok': True, **result})

    async def screen(request):
        from .screen import board_ip, png_preview
        value = controller.snapshot()
        value['ip_address'] = board_ip()
        content = png_preview(value, controller.config['display_rotation'])
        return web.Response(body=content, content_type='image/png', headers={'Cache-Control': 'private, no-store'})

    async def history(request):
        try: rows = controller.history.listing(int(request.query.get('limit', '50')), int(request.query.get('offset', '0')))
        except ValueError: return web.json_response({'ok': False, 'error': '分页参数无效'}, status=400)
        return web.json_response({'ok': True, 'items': rows})

    def picture():
        try:
            path = controller.run / 'preview.jpg'
            if time.time() - path.stat().st_mtime > 5: return None
            # The ISP/MPP already produced a JPEG. Do not decode and encode 4K again for each reader.
            return path.read_bytes()
        except OSError: return None

    async def preview(request):
        if not getattr(controller, 'config', {}).get('preview_enabled', True):
            raise web.HTTPServiceUnavailable(text='摄像头预览已关闭')
        data = await asyncio.to_thread(picture)
        if data is None: raise web.HTTPServiceUnavailable(text='摄像头预览尚未就绪')
        return web.Response(body=data, content_type='image/jpeg', headers={'Cache-Control': 'no-store'})

    async def video(request):
        path = request.match_info['path']
        if not re.fullmatch(r'camera/(?:reader\.js|whep(?:/[A-Za-z0-9_-]+)?)', path):
            raise web.HTTPNotFound()
        if not getattr(controller, 'config', {}).get('preview_enabled', True):
            raise web.HTTPServiceUnavailable(text='摄像头预览已关闭')
        if request.method not in {'GET', 'HEAD', 'OPTIONS', 'POST', 'PATCH', 'DELETE'}:
            raise web.HTTPMethodNotAllowed(request.method, ['GET', 'OPTIONS', 'POST', 'PATCH', 'DELETE'])
        data = await request.read()
        if len(data) > 256 * 1024: raise web.HTTPRequestEntityTooLarge(max_size=256 * 1024, actual_size=len(data))
        headers = {key: request.headers[key] for key in ('Content-Type', 'If-Match', 'Accept') if key in request.headers}
        try:
            async with ClientSession(timeout=ClientTimeout(total=12)) as client:
                async with client.request(request.method, 'http://127.0.0.1:8891/' + path, data=data, headers=headers, allow_redirects=False) as response:
                    body = await response.read()
                    outgoing = {key: response.headers[key] for key in ('Content-Type', 'ETag', 'Accept-Patch', 'Link') if key in response.headers}
                    if 'Location' in response.headers:
                        outgoing['Location'] = '/api/recognition/video' + urlsplit(response.headers['Location']).path
                    outgoing['Cache-Control'] = 'no-store'
                    return web.Response(body=body, status=response.status, headers=outgoing)
        except (ClientError, asyncio.TimeoutError):
            raise web.HTTPServiceUnavailable(text='视频服务正在启动，请稍候')

    application.app.add_routes([
        web.get('/api/recognition/config', config_get), web.put('/api/recognition/config', config_put),
        web.get('/api/recognition/status', status), web.get('/api/recognition/history', history),
        web.post('/api/recognition/mouse-preview', mouse_preview),
        web.post('/api/recognition/qr-test', qr_test),
        web.post('/api/recognition/qr-reset', qr_reset),
        web.get('/api/recognition/screen-guard/devices', screen_guard_devices),
        web.get('/api/recognition/hid-scanner/devices', hid_scanner_devices),
        web.get('/api/recognition/screen-guard/frame', screen_guard_frame),
        web.post('/api/recognition/screen-guard/capture-template', screen_guard_capture_template),
        web.get('/api/recognition/screen-guard/template', screen_guard_template),
        web.post('/api/recognition/screen-guard/test', screen_guard_test),
        web.get('/api/recognition/screen', screen),
        web.get('/api/recognition/preview', preview),
        web.route('*', '/api/recognition/video/{path:.*}', video),
    ])
    application.app.on_startup.append(controller.start)
    application.app.on_shutdown.append(controller.close)
    application.app.on_cleanup.append(controller.close)
