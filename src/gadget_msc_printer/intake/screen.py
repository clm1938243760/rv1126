"""Small status display: landscape layout, clockwise rotation, no image history."""
from __future__ import annotations

from functools import lru_cache
import io
from pathlib import Path
import socket
import struct
import time

from PIL import Image, ImageDraw, ImageFont

from .config import RUN, ConfigStore
from .controller import read_json
from .report_activity import notification

STATES = {
    'starting': ('正在启动', '#a3b2be', 'clock', None),
    'waiting_paper': ('等待申请单', '#76ddc3', 'paper', 0),
    'paper_moving': ('等待纸张稳定', '#f2ca79', 'clock', 1),
    'recognizing': ('识别分析中', '#87baff', 'scan', 2),
    'waiting_entry': ('等待信息确认', '#f2ca79', 'confirm', 3),
    'entering': ('信息录入中', '#87baff', 'send', 3),
    'complete': ('录入完成，请取走', '#76ddc3', 'check', 3),
    'exception': ('识别异常', '#ff919a', 'alert', None),
    'disabled': ('识别已关闭', '#a3b2be', 'pause', None),
}
ERROR_TITLES = {
    'camera_unavailable': '摄像头未就绪',
    'paper_not_detected': '未检测到申请单',
    'manual_capture_not_started': '采集未启动',
    'field_validation_failed': '信息校验未通过',
    'configuration_changed': '配置已切换，请重新放纸',
    'hid_KeyboardFeedbackError': '键盘反馈异常',
    'ocr_failed': '识别失败，请重新放纸',
    'no_ocr_text': '未识别到文字',
    'qr_not_found': '未识别到二维码',
    'qr_decoder_unavailable': '二维码解码库缺失',
    'qr_api_not_configured': '未配置查询接口',
    'qr_api_failed': '接口查询失败',
    'qr_patient_not_found': '未查到患者信息',
    'hid_scanner_disconnected': '扫码枪未连接',
    'hid_scanner_code_invalid': '条码格式不匹配',
}
CONFIRM_HINTS = {
    'usb_disconnected': '请连接电脑 USB 后再按键',
    'hid_disabled': '请切换到带键鼠的 USB 模式',
    'usb_busy': '正在接收报告，请稍后再按键',
    'entry_actions_not_configured': '请在管理网页配置填写动作',
    'screen_checking': '正在比对目标设备屏幕，请稍候…',
    'screen_mismatch': '当前非预设录入画面，请切回登记页后重按',
    'screen_capture_unavailable': '采集卡画面不可用，请检查信号线',
    'screen_template_missing': '请先在网页截取设备预设画面',
    'screen_target_out_of_bounds': '目标窗口超出屏幕范围，请移回画面内',
    'screen_guard_not_configured': '请先框选屏幕校验锚点',
}
SCREEN_GUARD_CONFIRM_STATES = {
    'screen_checking': ('画面校验中', '#87baff', 'scan', '#132238'),
    'screen_mismatch': ('非录入画面', '#ff919a', 'alert', '#331d24'),
    'screen_target_out_of_bounds': ('窗口已出界', '#ff919a', 'alert', '#331d24'),
    'screen_capture_unavailable': ('采集卡无信号', '#ff919a', 'alert', '#331d24'),
    'screen_template_missing': ('未截取模板', '#ff919a', 'alert', '#331d24'),
    'screen_guard_not_configured': ('未配置锚点', '#ff919a', 'alert', '#331d24'),
}
SCREEN_GUARD_BADGES = {
    'ready': ('画面就绪', '#76ddc3', '#102820'),
    'checking': ('校验中', '#87baff', '#132238'),
    'mismatch': ('非录入页', '#f2ca79', '#2b2412'),
    'mismatch_blocked': ('非录入页', '#ff919a', '#331d24'),
    'out_of_bounds': ('窗口超界', '#ff919a', '#331d24'),
    'no_signal': ('无采集信号', '#ff919a', '#331d24'),
    'unconfigured': ('未配校验', '#f2ca79', '#2b2412'),
}
TOASTS = {
    'receiving': ('报告接收中', '#87baff', '#132238', 'paper'),
    'uploading': ('报告上传中', '#87baff', '#132238', 'send'),
    'success': ('上传成功', '#76ddc3', '#102820', 'check'),
    'awaiting_selection': ('待选申请单', '#f2ca79', '#2b2412', 'alert'),
    'audited': ('报告已审核', '#ff919a', '#331d24', 'alert'),
    'unmatched': ('未匹配申请单', '#f2ca79', '#2b2412', 'alert'),
    'failed': ('上传失败', '#ff919a', '#331d24', 'alert'),
}
QR_TOASTS = {
    'scanning': ('正在扫码', '#87baff', '#132238', 'scan'),
}


def qr_notification(status, now):
    if status.get('source_mode') != 'qr_api':
        return ''
    if not status.get('enabled', True):
        return ''
    phase = status.get('phase', 'starting')
    if phase in ('disabled', 'entering'):
        return ''
    if phase == 'exception' and status.get('reason') == 'camera_unavailable':
        return ''
    return 'scanning' if status.get('qr_scanning') else ''


def screen_guard_badge(status):
    if status.get('phase') != 'waiting_entry':
        return ''
    if not status.get('enabled', True):
        return ''
    reason = str(status.get('reason') or '')
    if reason == 'screen_checking':
        return 'checking'
    live = status.get('screen_guard_live') or {}
    state = str(live.get('state') or '')
    if not state:
        if reason == 'screen_mismatch':
            return 'mismatch_blocked'
        if reason == 'screen_target_out_of_bounds':
            return 'out_of_bounds'
        if reason == 'screen_capture_unavailable':
            return 'no_signal'
        if reason in ('screen_template_missing', 'screen_guard_not_configured'):
            return 'unconfigured'
        return ''
    if state == 'mismatch' and reason == 'screen_mismatch':
        return 'mismatch_blocked'
    return state if state in SCREEN_GUARD_BADGES else ''


@lru_cache(maxsize=64)
def font(size, heavy=False):
    weighted = ('/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc', 'C:/Windows/Fonts/msyhbd.ttc') if heavy else ()
    for name in (*weighted, '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc',
                 '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
                 '/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf',
                 'C:/Windows/Fonts/msyh.ttc'):
        if Path(name).exists(): return ImageFont.truetype(name, size)
    return ImageFont.load_default()


def board_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
            connection.connect(('198.51.100.1', 9))
            return connection.getsockname()[0]
    except OSError:
        return '未联网'


def required_values(status):
    labels, fields = status.get('field_labels', {}), status.get('fields', {})
    return [(labels.get(key, key), str(fields[key]['value']).strip())
            for key in status.get('required_fields', []) if key in fields
            and fields[key].get('value') is not None and str(fields[key]['value']).strip()]


def icon(draw, center, kind, color, radius):
    x, y = center
    pen = max(2, radius // 5)
    if kind == 'paper':
        draw.rounded_rectangle((x-radius+2, y-radius, x+radius-2, y+radius), radius=3, outline=color, width=pen)
        for offset in (-3, 3):
            draw.line((x-radius+6, y+offset, x+radius-6, y+offset), fill=color, width=pen)
    elif kind == 'clock':
        draw.ellipse((x-radius, y-radius, x+radius, y+radius), outline=color, width=pen)
        draw.line((x, y-radius//2, x, y, x+radius//2, y+radius//3), fill=color, width=pen, joint='curve')
    elif kind == 'scan':
        for horizontal, vertical in ((-1,-1), (1,-1), (-1,1), (1,1)):
            edge_x, edge_y = x + horizontal*radius, y + vertical*radius
            draw.line((edge_x-horizontal*6, edge_y, edge_x, edge_y, edge_x, edge_y-vertical*6), fill=color, width=pen)
        draw.line((x-radius+2, y, x+radius-2, y), fill=color, width=pen)
    elif kind in ('check', 'confirm'):
        if kind == 'confirm':
            draw.rounded_rectangle((x-radius, y-radius, x+radius, y+radius), radius=5, outline=color, width=pen)
        draw.line((x-radius//2, y, x-2, y+radius//3, x+radius//2, y-radius//3), fill=color, width=pen, joint='curve')
    elif kind == 'send':
        draw.line((x-radius//2, y-2, x, y-radius+2, x+radius//2, y-2), fill=color, width=pen, joint='curve')
        draw.line((x, y-radius+2, x, y+radius-2), fill=color, width=pen)
    elif kind == 'alert':
        draw.ellipse((x-radius, y-radius, x+radius, y+radius), outline=color, width=pen)
        draw.line((x, y-radius//2, x, y+1), fill=color, width=pen)
        draw.ellipse((x-1, y+radius//3, x+1, y+radius//3+2), fill=color)
    else:
        for offset in (-3, 3):
            draw.line((x+offset, y-radius//2, x+offset, y+radius//2), fill=color, width=pen)


def render(status, size=(552, 368), field_page=0, now=None):
    width, height = size
    image = Image.new('RGB', size, '#000000')
    draw = ImageDraw.Draw(image)
    margin = 24 if width >= 480 else 18
    right = width - margin
    phase = status.get('phase', 'starting')
    title, accent, symbol, step = STATES.get(phase, STATES['starting'])
    reason = status.get('reason', '')
    confirming = phase == 'waiting_entry'
    source_mode = status.get('source_mode', 'ocr')
    is_qr = source_mode == 'qr_api'
    is_hid_scanner = source_mode == 'hid_scanner'
    if is_hid_scanner and phase == 'waiting_paper':
        hs = status.get('hid_scanner') or {}
        if hs.get('connection') == 'disconnected':
            title, accent, symbol = '扫码枪未连接', '#f2ca79', 'alert'
        else:
            title, symbol = '请用扫码枪扫码', 'scan'
    elif is_hid_scanner and phase == 'recognizing':
        title = '扫码查询中'
    elif is_hid_scanner and phase == 'complete':
        title = '录入完成，可继续扫码'
    elif phase == 'waiting_paper' and reason == 'press_enter_to_recognize':
        title, symbol = ('按键开始扫码' if is_qr else '按键开始识别'), 'confirm'
    elif is_qr and phase == 'waiting_paper':
        title, symbol = '等待扫描二维码', 'scan'
    elif is_qr and phase == 'recognizing':
        title = '扫码查询中'
    elif phase == 'exception':
        title = ERROR_TITLES.get(reason, title)
    sg_banner_spec = SCREEN_GUARD_CONFIRM_STATES.get(reason) if confirming else None
    if sg_banner_spec:
        title, accent, symbol, _ = sg_banner_spec

    def line(text, x, y, pixels, color, available, *, minimum=16, heavy=False, align_right=False):
        text = str(text)
        if not text:
            return
        while draw.textlength(text, font=font(pixels, heavy)) > available and pixels > minimum:
            pixels -= 1
        face = font(pixels, heavy)
        if draw.textlength(text, font=face) > available:
            while text and draw.textlength(text + '…', font=face) > available:
                text = text[:-1]
            text += '…'
        left, top, text_right, bottom = draw.textbbox((0, 0), text, font=face)
        draw.text((x - (text_right if align_right else left), y - (top + bottom)//2), text, font=face, fill=color)

    center_y = 69 if confirming else height//2 - 12
    icon_x = right - 28
    icon_size = 25 if width >= 480 else 21
    draw.rounded_rectangle((icon_x-icon_size, center_y-icon_size, icon_x+icon_size, center_y+icon_size),
                           radius=11, fill='#131c22', outline='#27333a')
    icon(draw, (icon_x, center_y), symbol, accent, 13)
    line(title, margin, center_y, 54 if not confirming else 51, accent,
         icon_x - icon_size - margin - 12, minimum=26, heavy=True)
    if step is not None:
        rail_y = 23 if confirming else center_y + 61
        for index in range(4):
            left = margin + index*30
            progress = accent if index == step else '#45665f' if index < step else '#263239'
            draw.rounded_rectangle((left, rail_y, left+23, rail_y+3), radius=1, fill=progress)

    if confirming:
        hint = CONFIRM_HINTS.get(reason, '请核对待录入信息，无误请按键')
        if sg_banner_spec:
            _, banner_tint, _, banner_fill = sg_banner_spec
            draw.rounded_rectangle((margin, 100, right, 134), radius=9, fill=banner_fill, outline=banner_tint)
            line(hint, margin+12, 117, 21, banner_tint, max(80, right-margin-24), minimum=16, heavy=True)
        else:
            line(hint, margin, 116, 25, '#d5dee4', right-margin, minimum=19)
        fields = required_values(status)
        pages = max(1, (len(fields)+1)//2)
        page = field_page % pages
        if pages > 1:
            line(f'{page+1} / {pages}', right, 24, 16, '#a3b2be', 84, align_right=True)
        badge_key = screen_guard_badge(status)
        badge_spec = SCREEN_GUARD_BADGES.get(badge_key)
        if badge_spec:
            badge_text, badge_tint, badge_fill = badge_spec
            badge_right = (right - 56) if pages > 1 else right
            badge_max_left = margin + 128
            badge_face = font(16, True)
            text_w = int(draw.textlength(badge_text, font=badge_face))
            badge_w = min(badge_right - badge_max_left, max(92, text_w + 34))
            if badge_w >= 72:
                badge_left = badge_right - badge_w
                draw.rounded_rectangle((badge_left, 10, badge_right, 36), radius=13, fill=badge_fill, outline=badge_tint)
                draw.ellipse((badge_left + 10, 19, badge_left + 18, 27), fill=badge_tint)
                line(badge_text, badge_left + 24, 23, 16, badge_tint, max(36, badge_w - 32), minimum=13, heavy=True)
        label_width = min(128, width//4)
        for index, (label, value) in enumerate(fields[page*2:page*2+2]):
            top = 148 + index*66
            draw.rounded_rectangle((margin, top, right, top+56), radius=10, fill='#11181e', outline='#25313a')
            divider = margin + 19 + label_width
            draw.line((divider, top+15, divider, top+41), fill='#35434e')
            line(label, margin+14, top+28, 22, '#abbcc7', label_width-9)
            line(value, divider+15, top+28, 32, '#f7fafc', right-divider-30, minimum=21, heavy=True)

    current_time = time.time() if now is None else now
    qr_toast = QR_TOASTS.get(qr_notification(status, current_time))
    toast = TOASTS.get(notification(status, current_time))
    draw.line((margin, height-32, right, height-32), fill='#252d34')

    def draw_toast(box_left, box_right, spec):
        text, tint, panel, glyph = spec
        top = height - 78
        box_width = box_right - box_left
        icon_offset = 24 if box_width < 180 else 32
        text_offset = 46 if box_width < 180 else 61
        right_pad = 8 if box_width < 180 else 12
        draw.rounded_rectangle((box_left, top, box_right, height-5), radius=12, fill=panel, outline=tint)
        icon(draw, (box_left+icon_offset, top+36), glyph, tint, 11 if box_width < 180 else 12)
        line(text, box_left+text_offset, top+36, 30, tint, max(24, box_width-text_offset-right_pad), heavy=True)

    gap = 12 if width >= 480 else 10
    usable = right - margin
    qr_right = margin
    if qr_toast:
        qr_width = min(220, (usable - gap) * 44 // 100) if toast else min(220, max(120, usable - 150))
        qr_right = margin + qr_width
        draw_toast(margin, qr_right, qr_toast)
    else:
        line('聚垒科技', margin, height-17, 17, '#a7b6c0', 110, heavy=True)

    if toast:
        toast_left = max(qr_right + gap, right - 280) if qr_toast else max(margin+110, right-280)
        draw_toast(toast_left, right, toast)
    else:
        ip_width = max(80, right - qr_right - gap) if qr_toast else width//2
        line(status.get('ip_address') or '未联网', right, height-17, 17, '#a7b6c0', ip_width, align_right=True)
    return image


def frame_image(status, rotation=270, framebuffer_size=(368, 552), field_page=0, now=None):
    size = framebuffer_size[::-1] if rotation in (90, 270) else framebuffer_size
    image = render(status, size, field_page, now=now)
    return image.rotate(-rotation, expand=True) if rotation else image


def png_preview(status, rotation=270):
    image = frame_image(status, rotation)
    output = io.BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()


def detach_fbcon():
    """Unbind kernel fbcon from /dev/fb0 so tty1 login prompts never overwrite the status screen."""
    vt_root = Path('/sys/class/vtconsole')
    if not vt_root.is_dir():
        return
    for console in sorted(vt_root.glob('vtcon*')):
        try:
            name = (console / 'name').read_text(encoding='utf-8', errors='replace').lower()
            if 'frame buffer' in name:
                (console / 'bind').write_text('0')
        except OSError:
            pass


def main():
    import fcntl
    # Detach fbcon and disable blinking cursor so tty1 / login prompts can never
    # overwrite the application's framebuffer pixels.
    detach_fbcon()
    try: Path('/sys/class/graphics/fbcon/cursor_blink').write_text('0')
    except OSError: pass
    with open('/dev/fb0', 'r+b', buffering=0) as handle:
        variable = fcntl.ioctl(handle, 0x4600, bytes(160))
        fixed = fcntl.ioctl(handle, 0x4602, bytes(80))
        width, height, _, _, xo, yo, bpp = struct.unpack_from('7I', variable)
        stride = struct.unpack_from('I', fixed, 48)[0]
        channels = [struct.unpack_from('3I', variable, 32 + i * 12)[:2] for i in range(3)]
        if (width, height, bpp) != (368, 552, 32) or channels != [(16, 8), (8, 8), (0, 8)]:
            raise RuntimeError('Expected 368x552 BGRA framebuffer')
        previous = None
        previous_key = None
        next_ip = 0.0
        address = ''
        previous_confirmation = None
        page_started = time.monotonic()
        config_store = ConfigStore()
        config_mtime = None
        rotation = config_store.load()['display_rotation']
        try:
            config_mtime = config_store.path.stat().st_mtime_ns
        except OSError:
            config_mtime = None
        while True:
            status = read_json(RUN / 'status.json', {})
            now = time.time()
            if now - status.get('updated_at', 0) > 4:
                status = dict(status, phase='exception', reason='camera_unavailable')
            if time.monotonic() >= next_ip:
                address = board_ip()
                next_ip = time.monotonic() + 15
            status['ip_address'] = address
            try:
                current_mtime = config_store.path.stat().st_mtime_ns
            except OSError:
                current_mtime = None
            if current_mtime != config_mtime:
                config_mtime = current_mtime
                rotation = config_store.load()['display_rotation']
            confirmation = status.get('capture_id') if status.get('phase') == 'waiting_entry' else None
            if confirmation != previous_confirmation:
                page_started = time.monotonic()
                previous_confirmation = confirmation
            field_page = int((time.monotonic() - page_started) // 4)
            render_key = (
                status.get('phase'),
                status.get('reason'),
                status.get('source_mode'),
                (status.get('hid_scanner') or {}).get('connection'),
                bool(status.get('enabled', True)),
                tuple(required_values(status)),
                address,
                rotation,
                field_page,
                notification(status, now),
                qr_notification(status, now),
                screen_guard_badge(status),
            )
            if render_key != previous_key:
                image = frame_image(status, rotation, (width, height), field_page, now=now)
                raw = image.convert('RGBA').tobytes('raw', 'BGRA')
                if raw != previous:
                    for row in range(height):
                        handle.seek((row + yo) * stride + xo * 4)
                        handle.write(raw[row * width * 4:(row + 1) * width * 4])
                    previous = raw
                previous_key = render_key
            time.sleep(.2)


if __name__ == '__main__': main()
