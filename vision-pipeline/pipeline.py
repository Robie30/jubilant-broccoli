"""视觉分析流水线：批量图片 → 类型判别 + 结构化抽取 → Excel 台账。

用法:
    python pipeline.py                 # 用 config.json 的默认配置
    python pipeline.py --input 某目录 --output 某目录
    python pipeline.py --mock          # 不调模型，用假数据验证 Excel 输出
    python pipeline.py --limit 5       # 只处理前 5 张，便于试跑
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    print("缺少 Pillow，请先执行: python -m pip install pillow", file=sys.stderr)
    raise SystemExit(1)

from prompts import build_messages

ROOT = Path(__file__).resolve().parent
TYPES = ["工程现场照片", "票据单据", "报告截图", "目标检测"]

# 每类在 Excel 里的列定义
TYPE_COLUMNS = {
    "工程现场照片": ["场景", "检查项", "问题描述", "风险等级", "整改建议"],
    "票据单据": ["单据类型", "编号", "日期", "金额", "开票方", "备注"],
    "报告截图": ["标题", "关键数据", "结论"],
    "目标检测": ["目标类别", "数量", "位置描述"],
}


def load_config() -> dict:
    with open(ROOT / "config.json", encoding="utf-8") as f:
        return json.load(f)


def encode_image(path: Path, max_side: int) -> str:
    """读图、纠正方向、限尺寸，返回 base64 JPEG。"""
    with Image.open(path) as im:
        im = im.convert("RGB")
        w, h = im.size
        scale = min(1.0, max_side / max(w, h))
        if scale < 1.0:
            im = im.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def call_ollama(cfg: dict, image_b64: str) -> str:
    backend = cfg["backend"]
    payload = {
        "model": backend["model"],
        "messages": build_messages() + [{"role": "user", "images": [image_b64]}],
        "stream": False,
        "format": "json",
        "options": {
            "temperature": backend.get("temperature", 0.1),
            "num_ctx": backend.get("num_ctx", 8192),
        },
    }
    resp = requests.post(
        backend["endpoint"].rstrip("/") + "/api/chat",
        json=payload,
        timeout=backend.get("timeout_seconds", 180),
    )
    resp.raise_for_status()
    return resp.json()["message"]["content"]


def parse_result(raw: str) -> dict:
    """容错解析模型输出，确保结构完整。"""
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{") :]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end == -1:
            raise
        data = json.loads(text[start : end + 1])

    rtype = data.get("type")
    if rtype not in TYPES:
        raise ValueError(f"模型返回了无法识别的类型: {rtype!r}")

    fields = data.get("fields") or {}
    if not isinstance(fields, dict):
        fields = {}

    return {
        "type": rtype,
        "fields": fields,
        "confidence": float(data.get("confidence") or 0.0),
        "notes": str(data.get("notes") or ""),
    }


def analyze_image(cfg: dict, path: Path) -> dict:
    max_side = cfg["input"].get("max_side", 1600)
    retry = cfg["runtime"].get("retry", 1)
    b64 = encode_image(path, max_side)

    last_err = None
    for attempt in range(retry + 1):
        try:
            raw = call_ollama(cfg, b64)
            return parse_result(raw)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if attempt < retry:
                time.sleep(2)
    raise RuntimeError(f"{path.name} 分析失败: {last_err}")


def analyze_with_backend(cfg: dict, path: Path) -> dict:
    """按 config.backend.type 分派到对应后端。"""
    btype = cfg["backend"].get("type", "auto")
    model_dir = ROOT / cfg["backend"].get("local_dir", "models/Qwen2.5-VL-3B-Instruct")

    if btype == "rapidocr":
        import ocr_backend

        return ocr_backend.analyze(path)
    if btype == "ollama":
        return analyze_image(cfg, path)
    if btype == "local":
        import vlm_backend

        return vlm_backend.analyze(path, model_dir)
    if btype == "auto":
        # 分流规则：
        #   票据       → OCR 直接抽字段（数字准确，2 秒）
        #   文字够多   → OCR 读全文 + 模型只做结构化（不靠模型认字，最准）
        #   几乎没有字 → 模型看图做场景理解
        import ocr_backend

        res = ocr_backend.analyze(path)
        lines = res.pop("_lines", 0)
        text = res.pop("_text", "")

        if res["type"] == "票据单据" and lines >= 5:
            res["notes"] = (res["notes"] + "；OCR 抽取").lstrip("；")
            return res

        import vlm_backend

        try:
            if lines >= 5:
                vlm = vlm_backend.structure_text(text, model_dir, image_path=path)
                vlm["notes"] = (vlm["notes"] + f"；OCR 全文结构化({lines} 行)").lstrip("；")
                return vlm
            vlm = vlm_backend.analyze(path, model_dir)
            vlm["notes"] = (vlm["notes"] + "；文字不足，模型读图").lstrip("；")
            return vlm
        except Exception as exc:  # noqa: BLE001
            res["notes"] = f"{res['notes']}；模型失败({type(exc).__name__})"
            return res
    raise ValueError(f"未知后端类型: {btype}")


def mock_result(path: Path, index: int) -> dict:
    rtype = TYPES[index % len(TYPES)]
    samples = {
        "工程现场照片": {"场景": "车间地面", "检查项": "5S-定置管理", "问题描述": "物料未归位", "风险等级": "中", "整改建议": "按区域重新划线定置"},
        "票据单据": {"单据类型": "增值税普通发票", "编号": "MOCK-0001", "日期": "2026-12-05", "金额": "1,280.00", "开票方": "示例公司", "备注": ""},
        "报告截图": {"标题": "月度安全报表", "关键数据": ["事故 0 起", "隐患整改率 96%"], "结论": "总体可控"},
        "目标检测": {"目标类别": "叉车", "数量": 3, "位置描述": "左侧两辆、通道口一辆"},
    }
    return {"type": rtype, "fields": samples[rtype], "confidence": 0.82, "notes": "mock 数据"}


def _fmt(v) -> str:
    """把任意字段值渲染成可读字符串（兼容 dict / list）。"""
    if isinstance(v, dict):
        return "；".join(f"{k}: {_fmt(val)}" for k, val in v.items())
    if isinstance(v, list):
        return "；".join(_fmt(x) for x in v)
    return str(v)


def flatten(rec: dict) -> str:
    parts = [f"{k}:{_fmt(v)}" for k, v in rec["fields"].items() if v not in (None, "", [])]
    return "; ".join(str(p) for p in parts)


def write_excel(cfg: dict, records: list[dict], out_dir: Path) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="4472C4")
    wrap = Alignment(wrap_text=True, vertical="top")

    def style_header(ws, ncols):
        for c in range(1, ncols + 1):
            cell = ws.cell(row=1, column=c)
            cell.font = head_font
            cell.fill = head_fill
            cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.freeze_panes = "A2"

    # 总表
    ws = wb.active
    ws.title = "总表"
    headers = ["序号", "文件名", "类型", "关键内容", "置信度", "需复核", "复核备注"]
    ws.append(headers)
    for i, rec in enumerate(records, 1):
        ws.append([
            i,
            rec["file"],
            rec["type"],
            flatten(rec),
            round(rec["confidence"], 2),
            "是" if rec["needs_review"] else "否",
            rec["notes"],
        ])
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = wrap
    style_header(ws, len(headers))
    widths = [6, 30, 16, 60, 10, 10, 30]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    # 分类页
    for rtype in TYPES:
        subset = [r for r in records if r["type"] == rtype]
        if not subset:
            continue
        sheet = wb.create_sheet(rtype)
        cols = TYPE_COLUMNS[rtype]
        sheet.append(["文件名", *cols, "置信度", "复核备注"])
        for rec in subset:
            values = []
            for col in cols:
                v = rec["fields"].get(col)
                if v is None:
                    values.append("")
                else:
                    values.append(_fmt(v))
            sheet.append([rec["file"], *values, round(rec["confidence"], 2), rec["notes"]])
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = wrap
        style_header(sheet, len(cols) + 3)
        sheet.column_dimensions["A"].width = 30
        for i in range(2, len(cols) + 2):
            sheet.column_dimensions[get_column_letter(i)].width = 22

    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / cfg["output"].get("excel_name", "视觉分析台账.xlsx")
    wb.save(path)
    return path


def main() -> int:
    try:  # 避免 Windows 控制台默认编码导致中文乱码
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default=None)
    parser.add_argument("--output", default=None)
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--backend", choices=["auto", "ollama", "rapidocr", "local"], default=None,
                        help="覆盖 config.json 的 backend.type")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    cfg = load_config()
    if args.backend:
        cfg["backend"]["type"] = args.backend
    in_dir = Path(args.input) if args.input else ROOT / cfg["input"]["dir"]
    out_dir = Path(args.output) if args.output else ROOT / cfg["output"]["dir"]

    if not in_dir.exists():
        print(f"输入目录不存在: {in_dir}", file=sys.stderr)
        return 2

    exts = {e.lower() for e in cfg["input"]["extensions"]}
    images = sorted(p for p in in_dir.iterdir() if p.suffix.lower() in exts)
    if args.limit:
        images = images[: args.limit]
    if not images:
        print(f"输入目录里没有图片: {in_dir}", file=sys.stderr)
        return 2

    print(f"共 {len(images)} 张图片，后端: {cfg['backend']['type']}, 模型: {cfg['backend']['model']}, mock={args.mock}")
    records, failed = [], []
    t0 = time.time()

    for i, path in enumerate(images, 1):
        try:
            if args.mock:
                res = mock_result(path, i - 1)
            else:
                res = analyze_with_backend(cfg, path)
            res["file"] = path.name
            res["needs_review"] = res["confidence"] < cfg["runtime"].get("min_confidence", 0.6)
            records.append(res)
            flag = "需复核" if res["needs_review"] else "OK"
            print(f"[{i}/{len(images)}] {path.name} -> {res['type']} ({res['confidence']:.2f}) {flag}")
        except Exception as exc:  # noqa: BLE001
            failed.append(path.name)
            print(f"[{i}/{len(images)}] {path.name} -> 失败: {exc}", file=sys.stderr)

    if not records:
        print("没有任何成功结果，未生成台账", file=sys.stderr)
        return 1

    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl = out_dir / "明细.jsonl"
    with open(jsonl, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    xlsx = write_excel(cfg, records, out_dir)

    elapsed = time.time() - t0
    print("-" * 50)
    print(f"成功 {len(records)} / 失败 {len(failed)}，耗时 {elapsed:.1f}s")
    print(f"需人工复核: {sum(1 for r in records if r['needs_review'])} 张")
    if failed:
        print(f"失败文件: {', '.join(failed)}")
    print(f"Excel 台账: {xlsx}")
    print(f"明细 JSONL: {jsonl}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
