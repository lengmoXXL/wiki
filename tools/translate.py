#!/usr/bin/env python3
"""用百炼 Qwen-MT 翻译接口把 Markdown 底稿逐段译成中文。

按空行分段、长段按句子切块，图片引用行原样保留；结果按块缓存，可断点续跑。
凭据 DASHSCOPE_API_KEY 取自环境或 .env。用法：
    python tools/translate.py raw/<book>/raw.md -o draft.md --terms terms.json
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotenv import load_dotenv

API_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def split_chunks(text: str, limit: int) -> list[str]:
    """按空行分段；超长段按句子边界切块。图片引用行独立成块。"""
    chunks: list[str] = []
    buf = ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip("\n")
        if not para.strip():
            continue
        if para.lstrip().startswith("!["):
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(para)
            continue
        if len(para) > limit:
            if buf:
                chunks.append(buf)
                buf = ""
            piece = ""
            for sent in SENTENCE_RE.split(para):
                if piece and len(piece) + len(sent) + 1 > limit:
                    chunks.append(piece)
                    piece = ""
                piece = f"{piece} {sent}" if piece else sent
            if piece:
                chunks.append(piece)
            continue
        if buf and len(buf) + len(para) + 2 > limit:
            chunks.append(buf)
            buf = ""
        buf = f"{buf}\n\n{para}" if buf else para
    if buf:
        chunks.append(buf)
    return chunks


def translate_chunk(chunk: str, args, key: str, terms) -> str:
    if chunk.lstrip().startswith("!["):
        return chunk
    options = {"source_lang": args.source, "target_lang": args.target}
    if terms:
        options["terms"] = terms
    if args.domains:
        options["domains"] = args.domains
    body = json.dumps({
        "model": args.model,
        "messages": [{"role": "user", "content": chunk}],
        "translation_options": options,
    }).encode()
    cache_dir = Path(args.cache_dir)
    digest = hashlib.sha1(body).hexdigest()
    cache_file = cache_dir / f"{digest}.txt"
    if cache_file.exists():
        return cache_file.read_text(encoding="utf-8")
    for attempt in range(8):
        try:
            req = urllib.request.Request(
                API_URL, data=body,
                headers={"Authorization": f"Bearer {key}",
                         "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=300) as resp:
                result = json.load(resp)["choices"][0]["message"]["content"]
            cache_file.write_text(result, encoding="utf-8")
            return result
        except (urllib.error.URLError, TimeoutError, KeyError) as exc:
            if attempt == 7:
                raise
            if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                time.sleep(30 * (attempt + 1))
            else:
                time.sleep(2 ** attempt)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="待翻译的 Markdown 文件")
    parser.add_argument("-o", "--output", required=True)
    parser.add_argument("--model", default="qwen-mt-plus")
    parser.add_argument("--source", default="English")
    parser.add_argument("--target", default="Chinese")
    parser.add_argument("--terms", help="术语干预 JSON 文件（[{source, target}]）")
    parser.add_argument("--domains", help="领域提示（英文描述）")
    parser.add_argument("--chunk-chars", type=int, default=4000)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--cache-dir", default=".pi/mt-cache")
    args = parser.parse_args()

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    key = os.environ.get("DASHSCOPE_API_KEY")
    if not key:
        print("缺少 DASHSCOPE_API_KEY", file=sys.stderr)
        return 1

    text = Path(args.input).read_text(encoding="utf-8")
    chunks = split_chunks(text, args.chunk_chars)
    Path(args.cache_dir).mkdir(parents=True, exist_ok=True)
    terms = json.loads(Path(args.terms).read_text(encoding="utf-8")) if args.terms else None
    print(f"{len(chunks)} 块，{args.workers} 并发", flush=True)
    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(translate_chunk, c, args, key, terms) for c in chunks]
        results = []
        for fut in futures:
            results.append(fut.result())
            done += 1
            if done % 25 == 0 or done == len(chunks):
                print(f"进度 {done}/{len(chunks)}", flush=True)
    Path(args.output).write_text("\n\n".join(results) + "\n", encoding="utf-8")
    print(f"已写入 {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())