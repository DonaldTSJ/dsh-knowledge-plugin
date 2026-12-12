"""Local recognition on original pixels. Coordinates always refer to the whole image."""
from functools import lru_cache
import json
import math

from kb_privacy import redact_callbacks

REVISION = 1
MAX_LINES = 1000
MAX_CHARS = 48000


@lru_cache(maxsize=1)
def engine(directml=False):
    # This package includes its models. No network, temporary image files or remote OCR.
    import cv2
    from rapidocr_onnxruntime import RapidOCR

    cv2.setNumThreads(1)
    return RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1, det_limit_type='max',
                    max_side_len=2000, det_use_dml=directml, rec_use_dml=directml)


def spans(length):
    # Overlap keeps node labels crossing a seam readable. Small boards stay intact.
    if length <= 2752:
        return [(0, length)]
    count = math.ceil((length - 160) / 2160)
    step = (length - 160) / count
    return [(round(i * step), round((i + 1) * step) + 160) for i in range(count)]


def read_lines(data, *, directml=False):
    """Serialize bounded [line, left, top, right, bottom] records for local matching."""
    import numpy as np
    from picture_index import rgb_image

    image = rgb_image(data)
    if min(image.size) < 10 or max(image.size) < 32:
        return '[]'
    ocr = engine(directml)
    lines = []
    remaining = MAX_CHARS
    for top, bottom in spans(image.height):
        for left, right in spans(image.width):
            tile = image.crop((left, top, right, bottom))
            pixels = np.ascontiguousarray(np.asarray(tile)[:, :, ::-1])
            found, _ = ocr(pixels, use_cls=False)
            for points, label, confidence in found or ():
                label = ' '.join(redact_callbacks(label).split())[:512]
                if not label or confidence < .55:
                    continue
                xs, ys = zip(*points)
                x0, x1 = left + int(min(xs)), left + int(max(xs))
                y0, y1 = top + int(min(ys)), top + int(max(ys))
                if x1 <= x0 or y1 <= y0:
                    continue
                lines.append([label, x0, y0, x1, y1])
                remaining -= len(label)
                if len(lines) >= MAX_LINES or remaining <= 0:
                    break
            if len(lines) >= MAX_LINES or remaining <= 0:
                break
        if len(lines) >= MAX_LINES or remaining <= 0:
            break
    lines.sort(key=lambda line: (line[2], line[1]))
    return json.dumps(lines, ensure_ascii=False, separators=(',', ':'))
