"""从 ModelScope 断点续传下载 Qwen2.5-VL 模型权重。

用法:
    python download_model.py [--model Qwen/Qwen2.5-VL-3B-Instruct] [--dir models/xxx]

特点：
- 支持 Range 断点续传，中断后重跑会接着下
- 单个文件内部循环重试，网络抖动不会整体失败
- 每 10 秒打印一次进度和速度
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import requests

WANTED = [
    "model-00001-of-00002.safetensors",
    "model-00002-of-00002.safetensors",
    "model.safetensors.index.json",
    "tokenizer.json",
    "preprocessor_config.json",
]


def fetch(meta: str, name: str, dest: Path) -> None:
    url = f"https://modelscope.cn/models/{meta}/resolve/master/{name}"
    for attempt in range(1, 1000):
        have = dest.stat().st_size if dest.exists() else 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        try:
            with requests.get(url, headers=headers, stream=True, timeout=(20, 90)) as r:
                if r.status_code == 416:
                    print(f"  已完成 {name}", flush=True)
                    return
                if r.status_code == 200 and have:
                    have = 0  # 服务端不支持断点，从头写
                total = int(r.headers.get("Content-Length", 0)) + have
                mode = "ab" if have and r.status_code == 206 else "wb"
                if mode == "wb":
                    have = 0
                last = time.time()
                start_have = have
                with open(dest, mode) as f:
                    for chunk in r.iter_content(chunk_size=256 * 1024):
                        if not chunk:
                            continue
                        f.write(chunk)
                        have += len(chunk)
                        if time.time() - last >= 10:
                            spd = (have - start_have) / (time.time() - last) / 1024
                            pct = f"{have / total * 100:.1f}%" if total else "?"
                            print(f"  {name} {have/1024/1024:.0f}MB/{total/1024/1024:.0f}MB ({pct}) {spd:.0f}KB/s", flush=True)
                            last = time.time()
                            start_have = have
            if total and have >= total:
                print(f"  完成 {name} ({have/1024/1024:.0f}MB)", flush=True)
                return
        except Exception as exc:  # noqa: BLE001
            print(f"  重试 {name} 第{attempt}次: {type(exc).__name__}", flush=True)
            time.sleep(5)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="Qwen/Qwen2.5-VL-3B-Instruct")
    ap.add_argument("--dir", default=None)
    args = ap.parse_args()

    dest_dir = Path(args.dir) if args.dir else Path(__file__).parent / "models" / args.model.split("/")[-1]
    dest_dir.mkdir(parents=True, exist_ok=True)
    print(f"下载 {args.model} -> {dest_dir}", flush=True)

    for name in WANTED:
        print(f"=== {name} ===", flush=True)
        try:
            fetch(args.model, name, dest_dir / name)
        except Exception as exc:  # noqa: BLE001
            print(f"  跳过 {name}: {exc}", flush=True)

    total = sum(f.stat().st_size for f in dest_dir.rglob("*") if f.is_file())
    print(f"全部结束，共 {total/1024/1024/1024:.2f} GB", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
