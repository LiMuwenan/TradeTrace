"""用 RapidOCR（PaddleOCR 系离线模型）识别目录下所有 jpg，输出逐行文本 + 像素坐标 JSON。"""
import glob
import json
import os
import sys

from PIL import Image
from rapidocr_onnxruntime import RapidOCR

img_dir = sys.argv[1]
out_path = sys.argv[2]

engine = RapidOCR()
results = []

for path in sorted(glob.glob(os.path.join(img_dir, "*.jpg")), key=os.path.basename):
    image = Image.open(path)
    width, height = image.size
    raw, _ = engine(path)
    lines = []
    for item in raw or []:
        box, text, score = item
        xs = [point[0] for point in box]
        ys = [point[1] for point in box]
        if not text or not text.strip():
            continue
        lines.append(
            {
                "text": text.strip(),
                "x": round(min(xs), 1),
                "y": round(min(ys), 1),
                "width": round(max(xs) - min(xs), 1),
                "height": round(max(ys) - min(ys), 1),
                "confidence": round(float(score), 3),
            }
        )
    results.append(
        {"file": os.path.basename(path), "width": width, "height": height, "lines": lines}
    )
    print(f"{os.path.basename(path)}: {len(lines)} lines", flush=True)

with open(out_path, "w", encoding="utf-8") as handle:
    json.dump(results, handle, ensure_ascii=False, indent=1)

print(f"done: {len(results)} images -> {out_path}")
