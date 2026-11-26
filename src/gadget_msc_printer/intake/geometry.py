"""Project frozen OCR geometry into the camera frame without exposing OCR text."""
import math


def capture_overlay(raw, capture_id):
    empty = {'capture_roi': [], 'ocr_polygons': []}
    if not capture_id or raw.get('capture_id') != capture_id: return empty
    matrix = (raw.get('source') or {}).get('recognition_to_frame', raw.get('recognition_to_frame'))
    size = raw.get('image_size')
    if not isinstance(matrix, list) or len(matrix) != 9 or not isinstance(size, list) or len(size) != 2:
        return empty
    try:
        values = [float(item) for item in matrix]
        width, height = [float(item) for item in size]
        if not all(math.isfinite(item) for item in values + [width, height]) or min(width, height) <= 0: return empty

        def project(polygon):
            points = []
            if len(polygon) != 4: return []
            for point in polygon:
                x, y = [float(item) for item in point]
                denominator = values[6]*x + values[7]*y + values[8]
                if abs(denominator) < 1e-9: return []
                u, v = (values[0]*x + values[1]*y + values[2])/denominator, (values[3]*x + values[4]*y + values[5])/denominator
                if not math.isfinite(u) or not math.isfinite(v): return []
                points.append([round(u, 2), round(v, 2)])
            return points

        polygons = []
        for item in raw.get('ocr', [])[:2000]:
            polygon = item.get('polygon')
            if not polygon:
                left, top, right, bottom = item['box']
                polygon = [[left, top], [right, top], [right, bottom], [left, bottom]]
            mapped = project(polygon)
            if mapped: polygons.append(mapped)
        return {'capture_roi': project([[0, 0], [width, 0], [width, height], [0, height]]),
                'ocr_polygons': polygons}
    except (TypeError, ValueError, KeyError, OverflowError):
        return empty
