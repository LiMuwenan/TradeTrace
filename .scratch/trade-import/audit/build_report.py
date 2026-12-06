"""把 OCR 原始结果 + parse-ths 解析结果生成一张可逐张核对的 HTML 报告。

用法（在 audit 目录下）：
    python build_report.py [图片目录] [OCR JSON]

图片目录默认仓库内的 everything/assets/ocr/tonghuashun；解析结果读 out/report.json，
报告写到 out/index.html。缩略图内嵌在 HTML 里，所以单个文件可直接发给别人看。
"""
import base64
import html
import io
import json
import os
import sys

from PIL import Image

ROOT = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(ROOT, "..", "..", ".."))
IMG_DIR = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    REPO, "everything", "assets", "ocr", "tonghuashun"
)
OCR = os.path.abspath(sys.argv[2]) if len(sys.argv) > 2 else os.path.join(ROOT, "ocr-rapid.json")
PARSED = os.path.join(ROOT, "out", "report.json")
OUT = os.path.join(ROOT, "out", "index.html")

ocr = {item["file"]: item for item in json.load(open(OCR, encoding="utf-8"))}
parsed = json.load(open(PARSED, encoding="utf-8"))


def thumb(name: str, width: int = 620) -> str:
    image = Image.open(os.path.join(IMG_DIR, name))
    ratio = width / image.width
    image = image.resize((width, int(image.height * ratio)), Image.LANCZOS)
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "JPEG", quality=82, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def money(value: float) -> str:
    return f"{value:,.2f}"


def row_flags(row) -> str:
    """按买入/卖出交叉校验金额，返回可疑原因（空字符串表示自洽）"""
    if row["type"] not in ("买入", "卖出"):
        return ""
    gross = round(row["price"] * abs(row["shares"]), 2)
    expect = gross + row["commission"] if row["type"] == "买入" else gross - row["commission"]
    if abs(expect - abs(row["amount"])) <= 0.02:
        return ""
    return f"金额与价格×数量不符（应为 {money(expect)}）"


sections = []
total_rows = 0
total_bad = 0
total_skipped = 0

for image in parsed:
    name = image["file"]
    lines = ocr[name]["lines"]
    rows = image["candidates"]
    total_rows += len(rows)
    bad = [row for row in rows if row_flags(row)]
    total_bad += len(bad)
    total_skipped += len(image["skipped"])

    chips = [
        f'<span class="chip">模板 {image["templateId"]}</span>',
        f'<span class="chip">{image["width"]}×{image["height"]}</span>',
        f'<span class="chip">OCR {len(lines)} 行</span>',
        f'<span class="chip ok">候选 {len(rows)} 笔</span>',
    ]
    if image["accountHint"]:
        chips.append(f'<span class="chip">{html.escape(image["accountHint"])}</span>')
    if image["skipped"]:
        chips.append(f'<span class="chip warn">跳过 {len(image["skipped"])} 行</span>')
    if bad:
        chips.append(f'<span class="chip bad">金额可疑 {len(bad)} 笔</span>')

    body = []
    if rows:
        body.append(
            "<table><thead><tr><th>#</th><th>日期</th><th>时间</th><th>类型</th><th>名称</th>"
            "<th class='num'>价格</th><th class='num'>股数</th><th class='num'>金额</th>"
            "<th class='num'>费用</th><th class='num'>置信</th><th>提示 / 原文</th></tr></thead><tbody>"
        )
        for index, row in enumerate(rows, 1):
            flag = row_flags(row)
            notes = "；".join(row["warnings"])
            raw = " / ".join(row["rawBlock"])
            cls = ' class="suspicious"' if flag else ""
            body.append(
                f"<tr{cls}><td>{index}</td><td>{row['date']}</td><td>{row['time'] or '—'}</td>"
                f"<td>{row['type']}</td><td>{html.escape(row['name'])}</td>"
                f"<td class='num'>{row['price']}</td><td class='num'>{row['shares']}</td>"
                f"<td class='num'>{money(abs(row['amount']))}</td>"
                f"<td class='num'>{row['commission']}</td>"
                f"<td class='num'>{row['confidence']:.2f}</td>"
                f"<td class='note'>{html.escape(flag or notes)}"
                f"<div class='raw'>{html.escape(raw)}</div></td></tr>"
            )
        body.append("</tbody></table>")
    else:
        body.append('<p class="empty">这张图没有产出候选笔</p>')

    if image["skipped"]:
        body.append('<h4>被跳过的行</h4><table class="skipped"><thead><tr><th>类型</th><th>原因</th><th>原文</th></tr></thead><tbody>')
        for row in image["skipped"]:
            body.append(
                f"<tr><td>{row['kind']}</td><td>{html.escape(row['reason'])}</td>"
                f"<td class='raw'>{html.escape(row['raw'])}</td></tr>"
            )
        body.append("</tbody></table>")

    for warning in image["warnings"]:
        body.append(f'<p class="warning">⚠️ {html.escape(warning)}</p>')

    ocr_text = "\n".join(
        f"y={round(line['y']):>4}  x={round(line['x']):>4}  {line['text']}"
        for line in sorted(lines, key=lambda item: (item["y"], item["x"]))
    )
    body.append(
        "<details><summary>OCR 原文（引擎读到的行 + 坐标）</summary>"
        f"<pre>{html.escape(ocr_text)}</pre></details>"
    )

    sections.append(
        f"""<section id="img{image['index']}">
  <h2><span class="idx">{image['index']:02d}</span> {html.escape(name)}</h2>
  <div class="chips">{''.join(chips)}</div>
  <div class="grid">
    <div class="shot"><img loading="lazy" src="{thumb(name)}" alt="{html.escape(name)}"></div>
    <div class="data">{''.join(body)}</div>
  </div>
</section>"""
    )

summary_rows = "".join(
    f'<tr><td><a href="#img{image["index"]}">{image["index"]:02d}</a></td>'
    f"<td class='fname'>{html.escape(image['file'])}</td>"
    f"<td class='num'>{len(ocr[image['file']]['lines'])}</td>"
    f"<td class='num'>{len(image['candidates'])}</td>"
    f"<td class='num'>{sum(1 for row in image['candidates'] if row_flags(row))}</td>"
    f"<td class='num'>{len(image['skipped'])}</td></tr>"
    for image in parsed
)

document = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>同花顺对账单 OCR 审计</title>
<style>
:root {{ color-scheme: light; }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; padding: 32px 28px 64px; background: #f6f7f9; color: #1b1d21;
  font: 14px/1.55 -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; }}
h1 {{ font-size: 22px; margin: 0 0 6px; }}
.sub {{ color: #6b7280; font-size: 13px; margin-bottom: 20px; }}
.sub code {{ background: #eceef2; padding: 1px 5px; border-radius: 4px; }}
.cards {{ display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 24px; }}
.card {{ background: #fff; border: 1px solid #e6e8ec; border-radius: 12px; padding: 14px 18px; min-width: 150px; }}
.card b {{ display: block; font-size: 24px; line-height: 1.2; }}
.card span {{ color: #6b7280; font-size: 12px; }}
section {{ background: #fff; border: 1px solid #e6e8ec; border-radius: 14px; padding: 18px 20px 20px; margin-bottom: 20px; }}
h2 {{ font-size: 16px; margin: 0 0 10px; display: flex; align-items: center; gap: 8px; }}
.idx {{ background: #1b1d21; color: #fff; border-radius: 6px; padding: 1px 6px; font-size: 12px; }}
.chips {{ display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 14px; }}
.chip {{ background: #f1f2f5; border-radius: 999px; padding: 2px 10px; font-size: 12px; color: #4b5563; }}
.chip.ok {{ background: #e8f5ec; color: #1d6f42; }}
.chip.warn {{ background: #fff4e5; color: #96590f; }}
.chip.bad {{ background: #fdeaea; color: #a2231d; }}
.grid {{ display: grid; grid-template-columns: 300px minmax(0, 1fr); gap: 20px; align-items: start; }}
.shot img {{ width: 100%; border: 1px solid #e6e8ec; border-radius: 10px; display: block; }}
table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
th, td {{ text-align: left; padding: 6px 8px; border-bottom: 1px solid #eef0f3; vertical-align: top; }}
th {{ color: #6b7280; font-weight: 600; font-size: 12px; background: #fafbfc; }}
td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
td.note {{ color: #a2231d; font-size: 12px; }}
.raw {{ color: #9aa1ab; font-size: 11px; margin-top: 2px; word-break: break-all; }}
tr.suspicious td {{ background: #fffafa; }}
tr.suspicious td.num {{ color: #a2231d; font-weight: 600; }}
.skipped td {{ font-size: 12px; color: #4b5563; }}
h4 {{ font-size: 13px; margin: 16px 0 6px; color: #4b5563; }}
.empty {{ color: #9aa1ab; margin: 4px 0 8px; }}
.warning {{ background: #fff4e5; border-radius: 8px; padding: 6px 10px; color: #96590f; font-size: 12px; }}
details {{ margin-top: 14px; }}
summary {{ cursor: pointer; color: #4b5563; font-size: 12px; }}
pre {{ background: #fafbfc; border: 1px solid #eef0f3; border-radius: 8px; padding: 10px 12px;
  font-size: 11.5px; line-height: 1.6; overflow: auto; color: #4b5563; }}
.overview table {{ font-size: 12.5px; }}
.fname {{ font-family: ui-monospace, Consolas, monospace; font-size: 12px; }}
a {{ color: #2563eb; text-decoration: none; }}
</style></head><body>
<h1>同花顺对账单 OCR 审计</h1>
<div class="sub">识别：RapidOCR（PaddleOCR 系离线模型）· 解析：<code>everything/src/data/import/parse-ths.ts</code> 原样调用 · 基准日 2026-12-06</div>
<div class="cards">
  <div class="card"><b>{len(parsed)}</b><span>张截图</span></div>
  <div class="card"><b>{total_rows}</b><span>识别出的候选笔</span></div>
  <div class="card"><b>{total_bad}</b><span>金额自校验不通过</span></div>
  <div class="card"><b>{total_skipped}</b><span>被跳过的行</span></div>
</div>
<section class="overview"><h2>总览</h2>
<table><thead><tr><th>#</th><th>文件</th><th class="num">OCR 行</th><th class="num">候选笔</th>
<th class="num">金额可疑</th><th class="num">跳过行</th></tr></thead><tbody>{summary_rows}</tbody></table>
</section>
{''.join(sections)}
</body></html>
"""

with open(OUT, "w", encoding="utf-8") as handle:
    handle.write(document)
print(f"{OUT} ({os.path.getsize(OUT) / 1024 / 1024:.1f} MB)")
