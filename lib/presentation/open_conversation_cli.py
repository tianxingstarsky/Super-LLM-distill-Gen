"""Expand a private bank of reviewed dialogues. No training or paid model calls."""
import json


def configure(parser):
    parser.add_argument("--source", required=True, help="已核对的问答底稿 JSONL")
    parser.add_argument("--output", required=True, help="本次输出的新目录")
    parser.add_argument("--cache", default=".dataforge/open-conversation/receipts", help="本地请求收据目录")
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="本机 llama.cpp 兼容服务")
    parser.add_argument("--model", help="本机服务实际载入的模型 ID")
    parser.add_argument("--variants", type=int, default=10, help="每份训练底稿的改写候选数，0 只整理原稿")
    parser.add_argument("--per-answer", type=int, default=6, help="相同完整答复组最多出现几次，含原稿")
    parser.add_argument("--exclude", dest="exclude_path", help="人工排除的候选 sample_id 文本文件，每行一个")
    parser.add_argument("--offline", action="store_true", help="仅回放匹配的本地收据")
    parser.set_defaults(func=run)


def run(args):
    from lib.bootstrap.open_conversation import expand_conversations
    summary = expand_conversations(source=args.source, output=args.output, cache=args.cache,
                                   url=args.url, model=args.model, variants=args.variants,
                                   per_answer=args.per_answer, offline=args.offline, exclude_path=args.exclude_path)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
