# 视觉分析流水线

批量图片 → 自动判别类型 → 结构化抽取 → **Excel 台账**。

针对场景：工程/现场照片、票据单据、报告截图、目标检测计数。

## 后端与自动分流

默认 `backend.type = "auto"`，按图片内容自动选路：

```
图片
 ├─ 票据（OCR 判定且文字 ≥5 行）→ OCR 直接抽字段（数字最准，约 2 秒）
 ├─ 文字多但不是票据（幻灯片/报表）→ OCR 读全文 + 模型看图结构化（约 25 秒）
 └─ 几乎没有文字（实景照片）→ 模型看图做场景理解（约 10 秒）
```

为什么分三路：**OCR 认数字最准，但不懂版式；模型懂版式，但 3B 4-bit 认不清小字**。
所以让 OCR 负责"读字"，模型负责"理解"。给模型同时喂图和 OCR 文字，比只给其中一个都准。

| 后端 | 速度 | 显存 | 适用 |
|---|---|---|---|
| `rapidocr` | 约 2 秒/张 | 无（CPU） | 票据、报表、截图 |
| `local`（Qwen2.5-VL-3B 4-bit） | 约 9 秒/张 | 2.4 GB | 现场照片、目标计数 |
| `ollama` | 未启用 | — | 备用 |

手动指定：`--backend rapidocr` / `--backend local`。

**实测对比**（同一张增值税发票）：

| 方式 | 金额 | 编号 | 开票方 | 耗时 |
|---|---|---|---|---|
| OCR | 9,763.20 ✅ | 12345678 ✅ | 销售方 ✅ | 2s |
| VLM 4-bit | ￥9,763.20 ✅ | No.12345678 ✅ | 取成购买方 ❌ | 9s |

所以数字类的活交给 OCR，VLM 只负责它擅长的画面理解。

## 运行环境

| 项目 | 说明 |
|---|---|
| Python | 3.13 |
| GPU | RTX A1000 6GB，torch 2.14.1+cu126 |
| OCR | RapidOCR（ONNX，模型随包自带，离线可用） |
| VLM | Qwen2.5-VL-3B-Instruct，4-bit 量化，模型在 `models/` |
| 网络 | 推理全程本地，**不联网**也能跑 |

## 快速开始

```powershell
cd C:\D\Deepseek\02电脑环境及工具\vision-pipeline

# 把图片放进 input\ 目录，然后：
python pipeline.py             # 自动分流，推荐
python pipeline.py --mock      # 不调模型，秒出假数据（检查流程是否正常）
python pipeline.py --limit 5   # 只处理前 5 张
python pipeline.py --input D:\照片\12月 --output D:\成果
```

结果在 `output\`：

- `视觉分析台账.xlsx` —— 总表 + 按类型分页
- `明细.jsonl` —— 每张图的完整结构化结果（便于二次处理/入库）

## 输出结构

**总表**：序号 / 文件名 / 类型 / 关键内容 / 置信度 / 需复核 / 复核备注

**分类页**（字段按类型不同）：

| 类型 | 字段 |
|---|---|
| 工程现场照片 | 场景、检查项、问题描述、风险等级、整改建议 |
| 票据单据 | 单据类型、编号、日期、金额、开票方 |
| 报告截图 | 标题、关键数据、结论 |
| 目标检测 | 目标类别、数量、位置描述 |

## 置信度与复核

置信度低于 `config.json` 里 `runtime.min_confidence`（默认 0.6）的行，
会在「需复核」列标 **是**。建议按这一列筛出来人工看一遍，
这比全量人工检查省时间，也比全自动更靠得住。

## 调参（config.json）

```json
{
  "backend": {
    "model": "qwen2.5vl:3b",     // 换模型就改这里，如 7b
    "temperature": 0.1,           // 提高会更灵活但也更不稳
    "num_ctx": 8192,              // 上下文长度
    "timeout_seconds": 180        // 单张超时
  },
  "input": { "max_side": 1600 },  // 图片长边上限，越大越清晰但越慢越吃显存
  "runtime": { "min_confidence": 0.6, "retry": 1 }
}
```

**6GB 显存注意**：`max_side` 调到 2000 以上可能爆显存；
3B 模型在 1600 下大约 4-5GB 占用，比较安全。

## 加一种新类型

1. `prompts.py` 里在类型列表和字段要求中各加一条
2. `pipeline.py` 的 `TYPES` 和 `TYPE_COLUMNS` 各加一项
3. 重跑，Excel 会自动多一个分类页

## 常见问题

**`缺少 Pillow`** → `python -m pip install pillow`

**`连不上 Ollama`**（ConnectionError）
```powershell
ollama serve            # 手动起服务
ollama list             # 确认模型在
```

**现场照片全是 null / 标「需复核」**
这是正常的——OCR 只能读文字，读不出场景。等 VLM 模型就绪后
用 `--backend ollama` 处理这类图片。

**模型下载中断了**
重跑下载命令即可，支持断点续传：
```powershell
python -m modelscope.cli.cli download --model Qwen/Qwen2.5-VL-3B-Instruct --local_dir models\Qwen2.5-VL-3B-Instruct
```

**显存不足 / 很慢**
```powershell
ollama ps               # 看当前占用的模型
```
把 `max_side` 降到 1200，或换更小的模型。

**中文乱码**：脚本已强制 UTF-8 输出；若仍乱码，
先执行 `$env:PYTHONIOENCODING='utf-8'`。

## 后续可扩展

- 接入 OCR（PaddleOCR）作为文字兜底，和 VLM 结果交叉校验
- 结果直接写入 SQLite，做历史趋势
- 接入 DSH 作为常驻工具：聊天里说一句「分析这个文件夹」就跑
