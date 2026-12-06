"""轻量 OCR 后端：RapidOCR（ONNX，中文），无需 GPU。

用于「票据单据」和「报告截图」两类——它们本质上是文字密集型图片。
现场照片/目标检测这类需要视觉理解，等 VLM 模型就绪后交给 Ollama 后端。
"""

from __future__ import annotations

import re
from pathlib import Path

_ENGINE = None


def get_engine():
    global _ENGINE
    if _ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR

        _ENGINE = RapidOCR()
    return _ENGINE


# ---------- 关键词分类 ----------

INVOICE_KEYS = [
    "发票", "税额", "价税合计", "开票日期", "购买方", "销售方", "纳税人识别号",
    "增值税", "合计", "小写", "机器编号", "校验码", "备注",
]
REPORT_KEYS = [
    "报表", "统计", "合计", "同比", "环比", "增长", "占比", "完成率", "指标",
    "单位", "月份", "季度", "年度", "汇总", "总计",
]
SCENE_KEYS = ["车间", "现场", "施工", "设备", "安全", "检查"]


def classify(text: str) -> str:
    """按命中关键词数量判断类型。"""
    t = text.replace(" ", "")
    inv = sum(1 for k in INVOICE_KEYS if k in t)
    rep = sum(1 for k in REPORT_KEYS if k in t)
    scene = sum(1 for k in SCENE_KEYS if k in t)
    if inv >= 2 and inv >= rep:
        return "票据单据"
    if rep >= 2:
        return "报告截图"
    if scene >= 1 or len(t) < 20:
        return "工程现场照片"
    return "报告截图"


# ---------- 字段抽取 ----------

DATE_RE = re.compile(r"(20\d{2})[-年./](\d{1,2})[-月./](\d{1,2})")
MONEY_RE = re.compile(r"[¥￥]?\s*(\d{1,3}(?:,\d{3})*(?:\.\d{2})|\d+\.\d{2})")
CODE_RE = re.compile(r"(?:发票号码|No\.?|编号)[:：\s]*([A-Za-z0-9\-]{6,})")
CODE_RE_ALT = re.compile(r"发票代码[:：\s]*([A-Za-z0-9\-]{6,})")


def _first(patterns: list[str], lines: list[str]) -> str | None:
    for p in patterns:
        if p in lines:
            idx = lines.index(p)
        else:
            idx = -1
            for i, line in enumerate(lines):
                if p in line:
                    idx = i
                    break
        if idx >= 0:
            # 值通常在标签右侧同一行，或下一行
            same = lines[idx].replace(p, "").strip(" :：")
            if same:
                return same
            if idx + 1 < len(lines):
                return lines[idx + 1].strip()
    return None


def extract_invoice(lines: list[str]) -> dict:
    joined = " ".join(lines)
    m_date = DATE_RE.search(joined)
    date = None
    if m_date:
        y, mo, d = m_date.groups()
        date = f"{y}-{int(mo):02d}-{int(d):02d}"

    amount = None
    # 优先取「价税合计」附近金额，否则取最大值
    for i, line in enumerate(lines):
        if "价税合计" in line or "合计" in line:
            window = " ".join(lines[max(0, i - 1) : i + 2])
            found = MONEY_RE.findall(window)
            if found:
                amount = found[-1]
                break
    if amount is None:
        allm = MONEY_RE.findall(joined)
        if allm:
            amount = max(allm, key=lambda x: float(x.replace(",", "")))

    code = None
    # 优先「发票号码」，没有再退回「发票代码」
    m_code = CODE_RE.search(joined) or CODE_RE_ALT.search(joined)
    if m_code:
        code = m_code.group(1)

    kind = "增值税发票" if "增值税" in joined else ("发票" if "发票" in joined else "单据")
    seller = _first(["销售方名称", "销售方", "开票方"], lines)
    return {
        "单据类型": kind,
        "编号": code,
        "日期": date,
        "金额": amount,
        "开票方": seller,
        "备注": "",
    }


def extract_report(lines: list[str]) -> dict:
    title = lines[0] if lines else "未识别"
    data, conclusion = [], None
    for line in lines[1:]:  # 跳过标题行，避免污染「关键数据」
        if conclusion is None and any(k in line for k in ("结论", "总结", "评价", "总体")):
            conclusion = line.split("：")[-1].split(":")[-1].strip() or line
            continue
        if re.search(r"\d", line) and 2 <= len(line) <= 40:
            data.append(line)
        if len(data) >= 6:
            break
    return {"标题": title, "关键数据": data, "结论": conclusion}


SCENE_SLOTS = ["场景", "检查项", "问题描述", "风险等级", "整改建议"]


def analyze(path: Path) -> dict:
    engine = get_engine()
    result, _elapse = engine(str(path))
    if not result:
        return {
            "type": "工程现场照片",
            "fields": {k: None for k in SCENE_SLOTS},
            "confidence": 0.2,
            "notes": "OCR 未识别到任何文字，可能是纯图像（需 VLM 处理）",
            "_lines": 0,
            "_text": "",
        }

    lines = [str(item[1]).strip() for item in result if str(item[1]).strip()]
    scores = [float(item[2]) for item in result]
    text = " ".join(lines)
    rtype = classify(text)

    if rtype == "票据单据":
        fields = extract_invoice(lines)
    elif rtype == "报告截图":
        fields = extract_report(lines)
    else:
        fields = {k: None for k in SCENE_SLOTS}
        fields["场景"] = "（OCR 仅识别到文字，场景判断需 VLM）"

    avg = sum(scores) / len(scores) if scores else 0.0
    confidence = round(min(0.95, avg), 2)
    notes = f"OCR 识别 {len(lines)} 行文字"
    if rtype == "工程现场照片":
        notes += "；该类需视觉模型才能准确判断"

    return {"type": rtype, "fields": fields, "confidence": confidence, "notes": notes,
            "_lines": len(lines), "_text": "\n".join(lines)}
