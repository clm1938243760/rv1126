from __future__ import annotations

import copy
import ctypes
import io
import math
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageFilter

SOI = b'\xff\xd8'
EOI = b'\xff\xd9'
INTERNAL_VIDEO_PREFIXES = ('rkisp', 'rkcif', 'rkvpss', 'rkaiisp', 'rkmpp', 'rockchip')


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.tmp-{os.getpid()}-{threading.get_ident()}')
    try:
        with tmp.open('wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


class _NativeMatcher:
    def __init__(self, lib: ctypes.CDLL) -> None:
        self.lib = lib
        self.lib.ncc_search_best.argtypes = [
            ctypes.c_char_p, ctypes.c_int, ctypes.c_int,
            ctypes.c_char_p, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_double),
        ]
        self.lib.ncc_search_best.restype = ctypes.c_int
        self.lib.ncc_search_topk.argtypes = [
            ctypes.c_char_p, ctypes.c_int, ctypes.c_int,
            ctypes.c_char_p, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_double),
        ]
        self.lib.ncc_search_topk.restype = ctypes.c_int

    def search_best(
        self, img: bytes, iw: int, ih: int, tpl: bytes, tw: int, th: int,
        sx0: int, sy0: int, sx1: int, sy1: int, step: int = 1,
    ) -> tuple[int, int, float]:
        out_x = ctypes.c_int(sx0)
        out_y = ctypes.c_int(sy0)
        out_score = ctypes.c_double(0.0)
        rc = self.lib.ncc_search_best(
            img, iw, ih, tpl, tw, th, sx0, sy0, sx1, sy1, step,
            ctypes.byref(out_x), ctypes.byref(out_y), ctypes.byref(out_score),
        )
        if rc != 0:
            return sx0, sy0, 0.0
        return int(out_x.value), int(out_y.value), float(out_score.value)

    def search_topk(
        self, img: bytes, iw: int, ih: int, tpl: bytes, tw: int, th: int,
        sx0: int, sy0: int, sx1: int, sy1: int, step: int = 2,
        min_dist: int = 12, max_k: int = 5,
    ) -> list[tuple[int, int, float]]:
        xs = (ctypes.c_int * max_k)()
        ys = (ctypes.c_int * max_k)()
        scores = (ctypes.c_double * max_k)()
        count = self.lib.ncc_search_topk(
            img, iw, ih, tpl, tw, th, sx0, sy0, sx1, sy1, step, min_dist, max_k,
            xs, ys, scores,
        )
        if count <= 0:
            return []
        return [(int(xs[i]), int(ys[i]), float(scores[i])) for i in range(count)]


_NATIVE_LOCK = threading.Lock()
_NATIVE_CHECKED = False
_NATIVE_INSTANCE: _NativeMatcher | None = None


def _get_native_matcher() -> _NativeMatcher | None:
    global _NATIVE_CHECKED, _NATIVE_INSTANCE
    if _NATIVE_CHECKED:
        return _NATIVE_INSTANCE
    with _NATIVE_LOCK:
        if _NATIVE_CHECKED:
            return _NATIVE_INSTANCE
        _NATIVE_CHECKED = True
        candidates = []
        env_path = os.environ.get('SCREEN_MATCH_SO', '').strip()
        if env_path:
            candidates.append(Path(env_path))
        repo_root = Path(__file__).resolve().parents[3]
        candidates.append(repo_root / 'camera' / 'bin' / 'libscreen_match.so')
        candidates.append(Path('/opt/gadget-msc-printer/camera/bin/libscreen_match.so'))
        for candidate in candidates:
            if candidate.is_file():
                try:
                    _NATIVE_INSTANCE = _NativeMatcher(ctypes.CDLL(str(candidate)))
                    break
                except OSError:
                    continue
    return _NATIVE_INSTANCE


def _py_prepare_tpl(tpl: bytes) -> tuple[float, float]:
    n = len(tpl)
    if n == 0:
        return 0.0, 0.0
    sum_t = sum(tpl)
    mean_t = sum_t / n
    sum_t2 = sum(v * v for v in tpl)
    var_t = sum_t2 - n * mean_t * mean_t
    return mean_t, math.sqrt(var_t) if var_t > 1e-6 else 0.0


def _py_ncc_at(
    img: bytes, iw: int, tpl: bytes, tw: int, th: int,
    tpl_mean: float, tpl_denom: float, ox: int, oy: int,
) -> float:
    n = tw * th
    if n <= 0 or tpl_denom <= 1e-6:
        return 0.0
    sum_i = 0.0
    sum_i2 = 0.0
    sum_it = 0.0
    for y in range(th):
        i_start = (oy + y) * iw + ox
        t_start = y * tw
        row_i = img[i_start:i_start + tw]
        row_t = tpl[t_start:t_start + tw]
        for iv, tv in zip(row_i, row_t):
            sum_i += iv
            sum_i2 += iv * iv
            sum_it += iv * tv
    img_mean = sum_i / n
    img_var = sum_i2 - n * img_mean * img_mean
    if img_var <= 1e-6:
        return 0.0
    score = (sum_it - tpl_mean * sum_i) / (math.sqrt(img_var) * tpl_denom)
    return max(-1.0, min(1.0, score))


def _search_best(
    img: bytes, iw: int, ih: int, tpl: bytes, tw: int, th: int,
    sx0: int, sy0: int, sx1: int, sy1: int, step: int = 1,
) -> tuple[int, int, float]:
    sx0 = max(0, int(sx0))
    sy0 = max(0, int(sy0))
    sx1 = min(iw - tw, int(sx1))
    sy1 = min(ih - th, int(sy1))
    if tw <= 0 or th <= 0 or sx0 > sx1 or sy0 > sy1:
        return sx0, sy0, 0.0
    native = _get_native_matcher()
    if native is not None:
        return native.search_best(img, iw, ih, tpl, tw, th, sx0, sy0, sx1, sy1, step)
    tpl_mean, tpl_denom = _py_prepare_tpl(tpl)
    if tpl_denom <= 1e-6:
        return sx0, sy0, 0.0
    best_score = -2.0
    best_x, best_y = sx0, sy0
    for y in range(sy0, sy1 + 1, max(1, step)):
        for x in range(sx0, sx1 + 1, max(1, step)):
            score = _py_ncc_at(img, iw, tpl, tw, th, tpl_mean, tpl_denom, x, y)
            if score > best_score:
                best_score = score
                best_x, best_y = x, y
    return best_x, best_y, best_score if best_score > -1.5 else 0.0


def _search_topk(
    img: bytes, iw: int, ih: int, tpl: bytes, tw: int, th: int,
    sx0: int, sy0: int, sx1: int, sy1: int, step: int = 2,
    min_dist: int = 12, max_k: int = 5,
) -> list[tuple[int, int, float]]:
    sx0 = max(0, int(sx0))
    sy0 = max(0, int(sy0))
    sx1 = min(iw - tw, int(sx1))
    sy1 = min(ih - th, int(sy1))
    if tw <= 0 or th <= 0 or sx0 > sx1 or sy0 > sy1:
        return []
    native = _get_native_matcher()
    if native is not None:
        return native.search_topk(img, iw, ih, tpl, tw, th, sx0, sy0, sx1, sy1, step, min_dist, max_k)
    tpl_mean, tpl_denom = _py_prepare_tpl(tpl)
    if tpl_denom <= 1e-6:
        return []
    peaks: list[list[Any]] = []
    min_d2 = max(1, min_dist) ** 2
    for y in range(sy0, sy1 + 1, max(1, step)):
        for x in range(sx0, sx1 + 1, max(1, step)):
            score = _py_ncc_at(img, iw, tpl, tw, th, tpl_mean, tpl_denom, x, y)
            if score <= 0.2:
                continue
            merged = False
            for peak in peaks:
                if (x - peak[0]) ** 2 + (y - peak[1]) ** 2 <= min_d2:
                    merged = True
                    if score > peak[2]:
                        peak[0], peak[1], peak[2] = x, y, score
                        peaks.sort(key=lambda item: item[2], reverse=True)
                    break
            if merged:
                continue
            if len(peaks) < max_k:
                peaks.append([x, y, score])
                peaks.sort(key=lambda item: item[2], reverse=True)
            elif score > peaks[-1][2]:
                peaks[-1] = [x, y, score]
                peaks.sort(key=lambda item: item[2], reverse=True)
    return [(int(p[0]), int(p[1]), float(p[2])) for p in peaks]


def _score_patch_gray_and_edge(
    cur_gray: Image.Image, cur_edge: Image.Image,
    tpl_gray: Image.Image, tpl_edge: Image.Image,
    ox: int, oy: int,
) -> float:
    tw, th = tpl_gray.size
    if ox < 0 or oy < 0 or ox + tw > cur_gray.width or oy + th > cur_gray.height:
        return 0.0
    box = (ox, oy, ox + tw, oy + th)
    cur_g_bytes = cur_gray.crop(box).tobytes()
    tpl_g_bytes = tpl_gray.tobytes()
    _, _, gray_score = _search_best(cur_g_bytes, tw, th, tpl_g_bytes, tw, th, 0, 0, 0, 0, 1)

    cur_e_bytes = cur_edge.crop(box).tobytes()
    tpl_e_bytes = tpl_edge.tobytes()
    _, tpl_e_denom = _py_prepare_tpl(tpl_e_bytes)
    if tpl_e_denom <= 1e-6:
        return gray_score
    _, _, edge_score = _search_best(cur_e_bytes, tw, th, tpl_e_bytes, tw, th, 0, 0, 0, 0, 1)
    return 0.65 * gray_score + 0.35 * edge_score


def _prepare_gray_and_edge(image: Image.Image) -> tuple[Image.Image, Image.Image]:
    gray = image.convert('L')
    edge = gray.filter(ImageFilter.FIND_EDGES)
    return gray, edge


def _coarse_refine_anchor(
    cur_gray: Image.Image, cur_edge: Image.Image,
    tpl_gray: Image.Image, tpl_edge: Image.Image,
    cx: int, cy: int, margin: int,
) -> tuple[int, int, float]:
    """Search around (cx, cy) +- margin on cur_gray, then score with gray+edge."""
    tw, th = tpl_gray.size
    sx0 = max(0, cx - margin)
    sy0 = max(0, cy - margin)
    sx1 = min(cur_gray.width - tw, cx + margin)
    sy1 = min(cur_gray.height - th, cy + margin)
    if sx0 > sx1 or sy0 > sy1:
        return cx, cy, 0.0
    # Crop local search region so we do not pass full 1080p buffer repeatedly
    rx0, ry0 = sx0, sy0
    rx1, ry1 = sx1 + tw, sy1 + th
    roi_gray = cur_gray.crop((rx0, ry0, rx1, ry1))
    roi_bytes = roi_gray.tobytes()
    tpl_bytes = tpl_gray.tobytes()
    rw, rh = roi_gray.size
    step = 2 if margin >= 10 else 1
    lx, ly, _ = _search_best(roi_bytes, rw, rh, tpl_bytes, tw, th, 0, 0, rw - tw, rh - th, step)
    if step > 1:
        lx, ly, _ = _search_best(
            roi_bytes, rw, rh, tpl_bytes, tw, th,
            max(0, lx - 2), max(0, ly - 2),
            min(rw - tw, lx + 2), min(rh - th, ly + 2), 1,
        )
    best_x = rx0 + lx
    best_y = ry0 + ly
    score = _score_patch_gray_and_edge(cur_gray, cur_edge, tpl_gray, tpl_edge, best_x, best_y)
    return best_x, best_y, score


def match_screen_image(
    current_image: Image.Image,
    template_image: Image.Image,
    guard_config: dict[str, Any],
) -> dict[str, Any]:
    started = time.monotonic()
    mode = str(guard_config.get('mode') or 'fullscreen')
    threshold = float(guard_config.get('match_threshold', 0.82))
    search_margin = int(guard_config.get('search_margin_px', 20))
    verify_margin = int(guard_config.get('window_verify_margin_px', 8))
    anchors = list(guard_config.get('anchors') or [])

    if not anchors:
        return {
            'matched': False,
            'mode': mode,
            'reason': 'screen_guard_not_configured',
            'offset': {'dx': 0, 'dy': 0},
            'anchors': [],
            'elapsed_ms': round((time.monotonic() - started) * 1000.0, 2),
        }

    # Align current image resolution to template resolution if capture card resized
    if current_image.size != template_image.size:
        current_image = current_image.resize(template_image.size, Image.Resampling.BILINEAR)

    cur_gray, cur_edge = _prepare_gray_and_edge(current_image)
    tpl_gray_full, tpl_edge_full = _prepare_gray_and_edge(template_image)

    def crop_anchor_tpl(anchor: dict[str, Any]) -> tuple[Image.Image, Image.Image]:
        x, y, w, h = int(anchor['x']), int(anchor['y']), int(anchor['w']), int(anchor['h'])
        box = (x, y, x + w, y + h)
        return tpl_gray_full.crop(box), tpl_edge_full.crop(box)

    if mode != 'window':
        results = []
        all_passed = True
        for anchor in anchors:
            ax, ay = int(anchor['x']), int(anchor['y'])
            tg, te = crop_anchor_tpl(anchor)
            bx, by, score = _coarse_refine_anchor(cur_gray, cur_edge, tg, te, ax, ay, search_margin)
            passed = score >= threshold
            if not passed:
                all_passed = False
            results.append({
                'id': str(anchor.get('id') or ''),
                'label': str(anchor.get('label') or ''),
                'role': str(anchor.get('role') or 'verify'),
                'score': round(score, 4),
                'expected_x': ax, 'expected_y': ay,
                'matched_x': bx, 'matched_y': by,
                'w': int(anchor['w']), 'h': int(anchor['h']),
                'passed': passed,
            })
        return {
            'matched': all_passed,
            'mode': 'fullscreen',
            'reason': '' if all_passed else 'screen_mismatch',
            'offset': {'dx': 0, 'dy': 0},
            'anchors': results,
            'elapsed_ms': round((time.monotonic() - started) * 1000.0, 2),
        }

    # Window mode: locate primary anchor across full screen, verify relative geometry of secondary anchors
    locator_index = next(
        (idx for idx, item in enumerate(anchors) if item.get('role') == 'locator'),
        0,
    )
    locator = anchors[locator_index]
    verifiers = [item for idx, item in enumerate(anchors) if idx != locator_index]
    loc_tg, loc_te = crop_anchor_tpl(locator)
    loc_x, loc_y = int(locator['x']), int(locator['y'])
    loc_w, loc_h = int(locator['w']), int(locator['h'])

    # Compute downsample scale so coarse search runs in ~10ms on RV1126B
    scale = 1
    for candidate_scale in (4, 3, 2, 1):
        if loc_w // candidate_scale >= 14 and loc_h // candidate_scale >= 10:
            scale = candidate_scale
            break

    if scale > 1:
        small_cur = cur_gray.resize(
            (max(1, cur_gray.width // scale), max(1, cur_gray.height // scale)),
            Image.Resampling.BILINEAR,
        )
        small_tpl = loc_tg.resize(
            (max(1, loc_w // scale), max(1, loc_h // scale)),
            Image.Resampling.BILINEAR,
        )
        coarse_step = 2 if small_cur.width >= 320 else 1
        peaks = _search_topk(
            small_cur.tobytes(), small_cur.width, small_cur.height,
            small_tpl.tobytes(), small_tpl.width, small_tpl.height,
            0, 0, small_cur.width - small_tpl.width, small_cur.height - small_tpl.height,
            step=coarse_step, min_dist=max(6, min(small_tpl.width, small_tpl.height) // 2), max_k=5,
        )
        candidate_points = [(px * scale, py * scale) for px, py, _ in peaks]
    else:
        peaks = _search_topk(
            cur_gray.tobytes(), cur_gray.width, cur_gray.height,
            loc_tg.tobytes(), loc_w, loc_h,
            0, 0, cur_gray.width - loc_w, cur_gray.height - loc_h,
            step=4, min_dist=max(12, min(loc_w, loc_h) // 2), max_k=5,
        )
        candidate_points = [(px, py) for px, py, _ in peaks]

    # Always include original anchor coordinates as a candidate (fast path when window did not move)
    if all((cx - loc_x) ** 2 + (cy - loc_y) ** 2 > 16 * 16 for cx, cy in candidate_points):
        candidate_points.insert(0, (loc_x, loc_y))

    verifier_tpls = [(v, *crop_anchor_tpl(v)) for v in verifiers]
    best_eval: dict[str, Any] | None = None
    best_rank = (-1, -2.0, -2.0)

    refine_margin = max(12, scale * 3)
    for cand_x, cand_y in candidate_points:
        rx, ry, loc_score = _coarse_refine_anchor(cur_gray, cur_edge, loc_tg, loc_te, cand_x, cand_y, refine_margin)
        dx = rx - loc_x
        dy = ry - loc_y
        anchor_rows = [{
            'id': str(locator.get('id') or ''),
            'label': str(locator.get('label') or ''),
            'role': 'locator',
            'score': round(loc_score, 4),
            'expected_x': loc_x, 'expected_y': loc_y,
            'matched_x': rx, 'matched_y': ry,
            'w': loc_w, 'h': loc_h,
            'passed': loc_score >= threshold,
        }]
        all_ok = loc_score >= threshold
        min_score = loc_score
        sum_score = loc_score
        for v, vg, ve in verifier_tpls:
            vx, vy = int(v['x']), int(v['y'])
            vw, vh = int(v['w']), int(v['h'])
            pred_x = vx + dx
            pred_y = vy + dy
            if pred_x < -verify_margin or pred_y < -verify_margin or pred_x + vw > cur_gray.width + verify_margin or pred_y + vh > cur_gray.height + verify_margin:
                v_bx, v_by, v_score = pred_x, pred_y, 0.0
            else:
                v_bx, v_by, v_score = _coarse_refine_anchor(
                    cur_gray, cur_edge, vg, ve, pred_x, pred_y, verify_margin
                )
            v_ok = v_score >= threshold
            if not v_ok:
                all_ok = False
            min_score = min(min_score, v_score)
            sum_score += v_score
            anchor_rows.append({
                'id': str(v.get('id') or ''),
                'label': str(v.get('label') or ''),
                'role': 'verify',
                'score': round(v_score, 4),
                'expected_x': pred_x, 'expected_y': pred_y,
                'matched_x': v_bx, 'matched_y': v_by,
                'w': vw, 'h': vh,
                'passed': v_ok,
            })
        avg_score = sum_score / len(anchor_rows)
        rank = (1 if all_ok else 0, min_score, avg_score)
        if rank > best_rank:
            best_rank = rank
            best_eval = {
                'matched': all_ok,
                'mode': 'window',
                'reason': '' if all_ok else 'screen_mismatch',
                'offset': {'dx': int(dx), 'dy': int(dy)},
                'anchors': anchor_rows,
            }
        if all_ok and min_score >= max(threshold + 0.05, 0.92):
            break

    if best_eval is None:
        best_eval = {
            'matched': False,
            'mode': 'window',
            'reason': 'screen_mismatch',
            'offset': {'dx': 0, 'dy': 0},
            'anchors': [],
        }
    best_eval['elapsed_ms'] = round((time.monotonic() - started) * 1000.0, 2)
    return best_eval


def apply_action_offset(
    actions: list[dict[str, Any]],
    dx: int,
    dy: int,
    screen_width: int,
    screen_height: int,
    template_width: int = 0,
    template_height: int = 0,
) -> list[dict[str, Any]]:
    """Shift action coordinates by window offset (dx, dy) and reject out-of-bounds targets."""
    if dx == 0 and dy == 0:
        return copy.deepcopy(actions)
    scale_x = (screen_width / template_width) if template_width > 0 else 1.0
    scale_y = (screen_height / template_height) if template_height > 0 else 1.0
    shift_x = int(round(dx * scale_x))
    shift_y = int(round(dy * scale_y))

    def shift_one(action: dict[str, Any]) -> dict[str, Any]:
        item = copy.deepcopy(action)
        kind = item.get('type')
        if kind in {'click', 'double_click', 'input_field'}:
            nx = int(item.get('x', 0)) + shift_x
            ny = int(item.get('y', 0)) + shift_y
            if not (0 <= nx < screen_width and 0 <= ny < screen_height):
                raise ValueError('screen_target_out_of_bounds')
            item['x'] = nx
            item['y'] = ny
        elif kind == 'condition' and isinstance(item.get('action'), dict):
            item['action'] = shift_one(item['action'])
        elif kind == 'gender_branch':
            for branch_key in ('male_actions', 'female_actions'):
                if isinstance(item.get(branch_key), list):
                    item[branch_key] = [shift_one(step) for step in item[branch_key]]
        return item

    return [shift_one(a) for a in actions]


def discover_capture_devices() -> list[dict[str, Any]]:
    """Discover USB UVC capture devices on Linux, excluding internal Rockchip ISP nodes."""
    found: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    by_id = Path('/dev/v4l/by-id')
    if by_id.is_dir():
        for entry in sorted(by_id.iterdir()):
            name = entry.name
            if 'index1' in name or 'index2' in name:
                continue
            try:
                resolved = str(entry.resolve())
            except OSError:
                continue
            if not resolved.startswith('/dev/video') or resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            found.append({
                'path': resolved,
                'by_id': str(entry),
                'name': name.replace('usb-', '').replace('-video-index0', '').replace('_', ' '),
                'preferred': True,
            })

    sys_v4l = Path('/sys/class/video4linux')
    if sys_v4l.is_dir():
        for node in sorted(sys_v4l.iterdir()):
            dev_path = f'/dev/{node.name}'
            if dev_path in seen_paths:
                continue
            try:
                card_name = (node / 'name').read_text(encoding='utf-8', errors='replace').strip()
            except OSError:
                continue
            lower = card_name.lower()
            if not card_name or any(lower.startswith(p) for p in INTERNAL_VIDEO_PREFIXES):
                continue
            try:
                idx = (node / 'index').read_text(encoding='utf-8', errors='replace').strip()
                if idx and idx != '0':
                    continue
            except OSError:
                pass
            seen_paths.add(dev_path)
            found.append({
                'path': dev_path,
                'by_id': '',
                'name': card_name,
                'preferred': 'usb' in lower or 'hdmi' in lower or 'capture' in lower,
            })

    found.sort(key=lambda item: (not item['preferred'], item['path']))
    return found


def resolve_capture_device(configured: str) -> str:
    spec = str(configured or 'auto').strip()
    if spec and spec != 'auto':
        if Path(spec).exists():
            return spec
        raise RuntimeError(f'指定的采集卡设备不存在：{spec}')
    devices = discover_capture_devices()
    if not devices:
        raise RuntimeError('未检测到 USB 采集卡设备，请检查采集卡连接')
    return devices[0]['path']


class CaptureCardReader:
    """Low-FPS warm MJPEG reader using ffmpeg so frame grabs return in <50ms."""

    def __init__(self, idle_timeout_seconds: float = 60.0) -> None:
        self.idle_timeout_seconds = idle_timeout_seconds
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self._device = ''
        self._size = (1920, 1080)
        self._latest_frame: bytes = b''
        self._latest_at: float = 0.0
        self._last_access: float = 0.0
        self._keep_warm: bool = False
        self._last_error: str = ''
        self._stop_flag = False

    def set_keep_warm(self, enabled: bool) -> None:
        with self._lock:
            self._keep_warm = bool(enabled)

    def _stop_locked(self) -> None:
        self._stop_flag = True
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass
        self._cond.notify_all()

    def close(self) -> None:
        with self._lock:
            self._keep_warm = False
            self._stop_locked()

    def _start_locked(self, device: str, width: int, height: int) -> None:
        self._stop_locked()
        self._stop_flag = False
        self._device = device
        self._size = (width, height)
        self._latest_frame = b''
        self._latest_at = 0.0
        self._last_error = ''
        # MacroSilicon MS2109 tears at 1080p@10/30/60fps; 20fps + stream copy stays clean and low-CPU
        cmd = [
            'ffmpeg', '-loglevel', 'error',
            '-f', 'v4l2', '-input_format', 'mjpeg',
            '-video_size', f'{width}x{height}',
            '-framerate', '20',
            '-i', device,
            '-c:v', 'copy',
            '-f', 'mjpeg', '-',
        ]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as exc:
            self._last_error = f'无法启动采集卡进程：{exc}'
            raise RuntimeError(self._last_error) from exc
        self._proc = proc
        self._thread = threading.Thread(target=self._reader_loop, args=(proc,), daemon=True)
        self._thread.start()

    def _reader_loop(self, proc: subprocess.Popen[bytes]) -> None:
        buf = bytearray()
        stdout = proc.stdout
        stderr_tail: list[str] = []

        def _drain_stderr() -> None:
            if proc.stderr is None:
                return
            try:
                for raw in proc.stderr:
                    line = raw.decode('utf-8', 'replace').strip()
                    if line:
                        stderr_tail.append(line)
                        if len(stderr_tail) > 4:
                            del stderr_tail[:-4]
            except Exception:
                pass

        stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
        stderr_thread.start()
        frame_count = 0
        started_at = time.monotonic()
        signal_locked = False

        def _is_black_warmup_frame(jpg_bytes: bytes) -> bool:
            # MS2109 emits ~41KB pure-black frames for ~1s while locking HDMI signal on cold start
            if len(jpg_bytes) > 65536:
                return False
            try:
                img = Image.open(io.BytesIO(jpg_bytes)).convert('L')
                _, hi = img.getextrema()
                return hi <= 12
            except Exception:
                return False

        try:
            while stdout is not None:
                with self._lock:
                    if self._stop_flag or self._proc is not proc:
                        break
                    if not self._keep_warm and self._last_access > 0 and time.monotonic() - self._last_access > self.idle_timeout_seconds:
                        self._stop_locked()
                        break
                chunk = stdout.read(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                latest_jpg: bytes | None = None
                while True:
                    s = buf.find(SOI)
                    if s < 0:
                        buf.clear()
                        break
                    e = buf.find(EOI, s + 2)
                    if e < 0:
                        if s > 0:
                            del buf[:s]
                        if len(buf) > 4 * 1024 * 1024:
                            buf.clear()
                        break
                    jpg = bytes(buf[s:e + 2])
                    del buf[:e + 2]
                    if len(jpg) > 1024:
                        frame_count += 1
                        # Discard the very first cold-start frame from UVC cards
                        if frame_count >= 2:
                            latest_jpg = jpg
                if latest_jpg is not None:
                    if not signal_locked:
                        if time.monotonic() - started_at < 2.0 and _is_black_warmup_frame(latest_jpg):
                            continue
                        signal_locked = True
                    with self._lock:
                        if self._proc is proc:
                            self._latest_frame = latest_jpg
                            self._latest_at = time.monotonic()
                            self._last_error = ''
                            self._cond.notify_all()
        finally:
            stderr_thread.join(timeout=0.5)
            err_msg = ' | '.join(stderr_tail)[-200:]
            with self._lock:
                if self._proc is proc:
                    self._proc = None
                    if not self._stop_flag and err_msg:
                        self._last_error = err_msg
                    self._cond.notify_all()

    def get_frame(self, device: str, width: int = 1920, height: int = 1080, timeout: float = 5.0, max_age: float = 1.5) -> bytes:
        now = time.monotonic()
        with self._lock:
            self._last_access = now
            need_start = (
                self._proc is None
                or self._proc.poll() is not None
                or self._device != device
                or self._size != (width, height)
            )
            if need_start:
                self._start_locked(device, width, height)
            elif self._latest_frame and now - self._latest_at <= max_age:
                return self._latest_frame

            deadline = time.monotonic() + timeout
            while True:
                if self._latest_frame and time.monotonic() - self._latest_at <= max_age:
                    return self._latest_frame
                if self._proc is None or self._proc.poll() is not None:
                    raise RuntimeError(self._last_error or '采集卡读取画面失败，请检查信号源连接')
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError('等待采集卡画面超时，请确认设备 HDMI 输出正常')
                self._cond.wait(timeout=min(0.25, remaining))


class ScreenGuardManager:
    def __init__(
        self,
        storage_dir: Path | str,
        frame_provider: Callable[[str, int, int], bytes] | None = None,
    ) -> None:
        self.storage_dir = Path(storage_dir)
        self.reader = CaptureCardReader()
        self._frame_provider = frame_provider
        self.last_result: dict[str, Any] | None = None

    @property
    def template_path(self) -> Path:
        return self.storage_dir / 'template.jpg'

    def close(self) -> None:
        self.reader.close()

    def sync_warm_state(self, guard_config: dict[str, Any]) -> None:
        self.reader.set_keep_warm(bool(guard_config.get('enabled', False)))

    def list_devices(self, guard_config: dict[str, Any]) -> dict[str, Any]:
        devices = discover_capture_devices()
        has_template = self.template_path.is_file()
        return {
            'devices': devices,
            'configured_device': str(guard_config.get('device') or 'auto'),
            'has_template': has_template,
            'template_updated_at': int(guard_config.get('template_updated_at') or 0),
            'native_accel': _get_native_matcher() is not None,
        }

    def grab_frame_bytes(self, guard_config: dict[str, Any]) -> bytes:
        width = int(guard_config.get('capture_width', 1920))
        height = int(guard_config.get('capture_height', 1080))
        if self._frame_provider is not None:
            return self._frame_provider(str(guard_config.get('device') or 'auto'), width, height)
        device = resolve_capture_device(str(guard_config.get('device') or 'auto'))
        return self.reader.get_frame(device, width=width, height=height)

    def capture_template(self, guard_config: dict[str, Any]) -> dict[str, Any]:
        jpeg_bytes = self.grab_frame_bytes(guard_config)
        image = Image.open(io.BytesIO(jpeg_bytes))
        image.load()
        w, h = image.size
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(self.template_path, jpeg_bytes, 0o600)
        ts = int(time.time())
        return {
            'template_id': f'tpl_{ts}',
            'template_width': w,
            'template_height': h,
            'template_updated_at': ts,
            'bytes': len(jpeg_bytes),
        }

    def read_template_bytes(self) -> bytes:
        if not self.template_path.is_file():
            raise FileNotFoundError('尚未截取预设基准画面')
        return self.template_path.read_bytes()

    def verify_current_screen(self, guard_config: dict[str, Any]) -> dict[str, Any]:
        if not self.template_path.is_file():
            result = {
                'matched': False,
                'mode': str(guard_config.get('mode') or 'fullscreen'),
                'reason': 'screen_template_missing',
                'offset': {'dx': 0, 'dy': 0},
                'anchors': [],
                'elapsed_ms': 0.0,
                'checked_at': int(time.time()),
            }
            self.last_result = result
            return result
        try:
            cur_bytes = self.grab_frame_bytes(guard_config)
        except RuntimeError as exc:
            result = {
                'matched': False,
                'mode': str(guard_config.get('mode') or 'fullscreen'),
                'reason': 'screen_capture_unavailable',
                'error': str(exc),
                'offset': {'dx': 0, 'dy': 0},
                'anchors': [],
                'elapsed_ms': 0.0,
                'checked_at': int(time.time()),
            }
            self.last_result = result
            return result

        cur_img = Image.open(io.BytesIO(cur_bytes))
        cur_img.load()
        tpl_img = Image.open(io.BytesIO(self.template_path.read_bytes()))
        tpl_img.load()
        result = match_screen_image(cur_img, tpl_img, guard_config)
        result['checked_at'] = int(time.time())
        result['template_width'] = tpl_img.width
        result['template_height'] = tpl_img.height
        self.last_result = result
        return result
