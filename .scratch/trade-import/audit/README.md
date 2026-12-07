# 截图导入审计（跑批工具）

把一批真实同花顺截图的 OCR 结果喂给 `parseThsStatement`，逐张产出「候选笔 / 跳过行 / OCR 原文」，再生成一张可对照原图逐笔核对的 HTML；同一批结果还会走一遍导入计划（`buildImportPlan`），产出「金额是否真的被阻断 / 组头账目是否自洽 / 手续费缺失是不是警告档」的对账表。

## 这不是单测

- **不在 `npm test` 范围内**：`everything/vitest.config.ts` 的 root 是 `everything/`，扫不到这里，所以不会污染日常测试。
- **不是回归防线**：输入是外部 OCR 产物与真实截图，不是 fixture；计划层那段虽然带断言，但样本一变就可能红，且「没有对不上的行」时相关断言是空集。真正的回归防线在 `everything/src/data/import/parse-ths.test.ts` 与 `plan.test.ts`。
- **跑不动是常态**：需要 Python 环境与特定截图目录，见下面的前置条件。

## 目录内容

| 文件 | 作用 |
|---|---|
| `ocr_rapid.py` | 用 RapidOCR（PaddleOCR 系离线模型）识别图片，输出逐行文本 + 原图像素坐标 |
| `audit.test.ts` | 读 OCR 产物，逐张调用 `parseThsStatement`，写 `out/report.md` 与 `out/report.json`；再把同一批候选笔走一遍 `buildImportPlan`，写 `out/plan-audit.md` |
| `vitest.audit.config.ts` | 让 vitest 用 `everything/` 的依赖跑本目录的用例；路径按文件位置推算 |
| `build_report.py` | 读 `out/report.json` + 原图，生成内嵌缩略图的 `out/index.html` |
| `run-audit.ps1` | 上面三步的一键封装（Windows） |
| `ocr-rapid.json` | 上一次跑批的识别结果，入库保存；只重跑解析/报告时不必再跑 OCR |

`out/` 与 `.venv/` 已在根 `.gitignore` 里排除，不入库。

## 前置条件

- Node 22，`everything/` 已 `npm install`（vitest 从那里来）
- Python 3.11+，只在「识别」那一步需要；只重跑解析或报告则不需要
- 截图目录，默认 `everything/assets/ocr/tonghuashun/`

## 三步跑完

在**本目录**下执行。

**0. 一次性装 OCR 依赖**（约 2 分钟、300MB）

```bash
python -m venv .venv
./.venv/Scripts/python.exe -m pip install rapidocr-onnxruntime pillow   # Windows
# .venv/bin/python -m pip install rapidocr-onnxruntime pillow           # macOS / Linux
```

**1. 识别：图片 → `ocr-rapid.json`**

```bash
./.venv/Scripts/python.exe ocr_rapid.py ../../../everything/assets/ocr/tonghuashun ocr-rapid.json
```

22 张 1260×2800 的图在普通 CPU 上约 2 分钟。**必须用原图**：坐标是原图像素，`imageWidth` 参与列距阈值，换成压缩图会让列边界偏掉。

**2. 解析：`ocr-rapid.json` → `out/report.md` + `out/report.json` + `out/plan-audit.md`**

```bash
cd ../../../everything
npx vitest run --config ../.scratch/trade-import/audit/vitest.audit.config.ts
```

**3. 报告：`out/report.json` → `out/index.html`**

```bash
cd ../.scratch/trade-import/audit
python build_report.py
```

`out/index.html` 左侧是截图缩略图、右侧是解析结果，可直接发给别人核对。

## 一键脚本

```powershell
powershell -ExecutionPolicy Bypass -File run-audit.ps1                       # 全跑
powershell -ExecutionPolicy Bypass -File run-audit.ps1 -SkipOcr             # 跳过识别，只重跑解析与报告
powershell -ExecutionPolicy Bypass -File run-audit.ps1 -ImageDir D:\shots   # 换一批截图
```

## 可调环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `AUDIT_TODAY` | 今天（本地时区） | 解析基准日：校验「日期不得晚于今天」、给没有月份分组行的截图推断年份 |
| `AUDIT_OCR_JSON` | `ocr-rapid.json` | 换一个引擎产物 |
| `AUDIT_OCR_LABEL` | `RapidOCR（PaddleOCR 系离线模型）` | 报告抬头里的引擎名 |
| `AUDIT_REPORT` | `report.md` | markdown 报告的文件名 |

例：`AUDIT_TODAY=2026-12-06 npx vitest run --config ...`

## 产物

| 文件 | 内容 |
|---|---|
| `out/report.md` | 逐张的候选笔表格、跳过行、OCR 原文（按纵坐标） |
| `out/report.json` | 解析结果，`build_report.py` 的输入 |
| `out/plan-audit.md` | 计划层对账：候选→呈现/合并、金额自洽率与阻断情况、手续费缺失行、逐张组头账目 |
| `out/index.html` | 截图 + 表格对照页，缩略图以 base64 内嵌（单文件约 3MB） |

## 已知限制

- **引擎不是真机 ML Kit**。这里用 RapidOCR 只为拿到「行级文字 + 坐标」，真机走 `@react-native-ml-kit/text-recognition`。所以「哪个字读错了」的结论只对本引擎成立；而列定位、日期、手续费口径这些**流水线自身**的问题与引擎无关，真机同样会遇到。
- **费用格的 `--` 读不出来**。这批图里费用列显式写着 `--` 的行，本引擎一个都没识别成文字，因此「券商尚未更新（`pending`）」这条分支在跑批里观察不到——它只能由 `ths.ts` 的 fixture 覆盖；跑批里出现的都是「没读到（`unread`）」。
- **只支持同花顺版式**（`parse-ths.ts` 的列结构与操作名表）。
- **识别结果不做人工校正**。跑批的用途是发现问题，不是生产数据；不要拿 `out/report.json` 直接入库。
- 早期还试过 Windows 自带 OCR（`Windows.Media.Ocr`，不需要 Python），但它会在汉字之间插空格、把小数点读成 `·`，需要单独一层文本适配才能喂给解析器，已放弃；那份适配代码没有保留。

## 换一批图之后

1. 用 `-ImageDir` 或直接改 `ocr_rapid.py` 的目录参数；
2. 重跑第 2、3 步；
3. 新出现的失败样本，**写成 `parse-ths.test.ts` 的用例**（用 `fixtures/ths.ts` 的 `baseHeader()` / `rowBlock()` 构造），别指望这个跑批工具守门。
