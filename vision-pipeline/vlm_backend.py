"""本地视觉大模型后端（Qwen2.5-VL，transformers 直接推理）。

不需要 Ollama，模型文件放在 models/Qwen2.5-VL-3B-Instruct 下即可。
有 CUDA 显卡时自动用 GPU，否则退回 CPU（较慢但能跑）。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

# 必须在导入 transformers 前设置：禁止联网下载加速内核（本机访问不了 HuggingFace）
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

from prompts import SYSTEM_PROMPT

TYPES = ["工程现场照片", "票据单据", "报告截图", "目标检测"]

_MODEL = None
_PROC = None
_DEVICE = None


def _load(model_dir: Path):
    global _MODEL, _PROC, _DEVICE
    if _MODEL is not None:
        return _MODEL, _PROC, _DEVICE

    import torch
    from transformers import AutoProcessor, Qwen2_5_VLForConditionalGeneration

    _DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
    _PROC = AutoProcessor.from_pretrained(str(model_dir), local_files_only=True)

    if _DEVICE == "cuda":
        # 6GB 显存装不下 bf16（约 7GB），用 4-bit 量化压到约 2GB
        from transformers import BitsAndBytesConfig

        bnb = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_compute_dtype=torch.bfloat16,
            bnb_4bit_use_double_quant=True,
        )
        _MODEL = Qwen2_5_VLForConditionalGeneration.from_pretrained(
            str(model_dir),
            quantization_config=bnb,
            device_map={"": 0},
            low_cpu_mem_usage=True,
            local_files_only=True,
            use_kernels=False,
        ).eval()
    else:
        _MODEL = Qwen2_5_VLForConditionalGeneration.from_pretrained(
            str(model_dir),
            torch_dtype=torch.bfloat16,
            low_cpu_mem_usage=True,
            local_files_only=True,
            use_kernels=False,
        ).to(_DEVICE).eval()
    return _MODEL, _PROC, _DEVICE


def _parse(text: str) -> dict:
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("{"):]
    try:
        data = json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", t, re.S)
        if not m:
            raise
        data = json.loads(m.group(0))

    rtype = data.get("type")
    if rtype not in TYPES:
        raise ValueError(f"无法识别的类型: {rtype!r}")
    fields = data.get("fields") if isinstance(data.get("fields"), dict) else {}
    return {
        "type": rtype,
        "fields": fields,
        "confidence": float(data.get("confidence") or 0.0),
        "notes": str(data.get("notes") or ""),
    }


def structure_text(ocr_text: str, model_dir: Path, image_path: Path | None = None) -> dict:
    """把 OCR 文字 + 原图一起交给模型做结构化。

    光给文字会丢失版式线索（幻灯片会被当成现场照片）；
    给图 + 精确文字，既保留上下文又不会念错数字。
    """
    import os

    import torch
    from qwen_vl_utils import process_vision_info

    torch.set_num_threads(min(20, os.cpu_count() or 8))
    model, processor, device = _load(model_dir)

    user = (
        "下面是从这张图片里 OCR 识别出的文字（顺序可能乱，可能有个别识别错误）。\n"
        "请结合图片本身判断类型，并按要求把信息整理成 JSON。\n"
        "所有要点都要收进关键数据，不要遗漏数字、列表项和图注。\n\n"
        "=== OCR 文字开始 ===\n"
        f"{ocr_text}\n"
        "=== OCR 文字结束 ==="
    )
    content = []
    if image_path is not None:
        content.append({"type": "image", "image": str(image_path)})
    content.append({"type": "text", "text": user})
    messages = [
        {"role": "system", "content": [{"type": "text", "text": SYSTEM_PROMPT}]},
        {"role": "user", "content": content},
    ]

    text = processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    image_inputs, video_inputs = process_vision_info(messages)
    inputs = processor(
        text=[text],
        images=image_inputs,
        videos=video_inputs,
        padding=True,
        return_tensors="pt",
        max_pixels=512 * 28 * 28,
    ).to(device)
    with torch.inference_mode():
        out = model.generate(**inputs, max_new_tokens=320, do_sample=False)
    trimmed = [o[len(i):] for i, o in zip(inputs.input_ids, out)]
    answer = processor.batch_decode(trimmed, skip_special_tokens=True, clean_up_tokenization_spaces=False)[0]
    return _parse(answer)


def analyze(path: Path, model_dir: Path, max_pixels: int = 512 * 28 * 28) -> dict:
    import os

    import torch
    from qwen_vl_utils import process_vision_info

    torch.set_num_threads(min(20, os.cpu_count() or 8))
    model, processor, device = _load(model_dir)

    messages = [
        {"role": "system", "content": [{"type": "text", "text": SYSTEM_PROMPT}]},
        {
            "role": "user",
            "content": [
                {"type": "image", "image": str(path)},
                {"type": "text", "text": "请分析这张图片，只输出 JSON。"},
            ],
        },
    ]

    text = processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    image_inputs, video_inputs = process_vision_info(messages)
    # 限制视觉 token 数：默认约 1280*28*28（~100 万像素），降到一半可快 2-3 倍
    inputs = processor(
        text=[text],
        images=image_inputs,
        videos=video_inputs,
        padding=True,
        return_tensors="pt",
        max_pixels=max_pixels,
    ).to(device)

    with torch.inference_mode():
        out = model.generate(**inputs, max_new_tokens=256, do_sample=False)

    trimmed = [o[len(i):] for i, o in zip(inputs.input_ids, out)]
    answer = processor.batch_decode(trimmed, skip_special_tokens=True, clean_up_tokenization_spaces=False)[0]
    return _parse(answer)
