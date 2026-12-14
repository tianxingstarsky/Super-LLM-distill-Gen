"""Expand a private bank of reviewed dialogues. No training or paid model calls."""
import json


def configure(parser):
    parser.add_argument("--source", required=True, help="用户发言 JSONL，或保留原答模式下的已核对问答底稿")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--facts", help="已确认事实文本文件。按每轮真实上下文重新作答")
    mode.add_argument("--keep-answers", action="store_true", help="兼容旧底稿，仅改写用户发言，保留原答")
    parser.add_argument("--output", required=True, help="本次输出的新目录")
    parser.add_argument("--cache", default=".dataforge/open-conversation/receipts", help="本地请求收据目录")
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="本机 llama.cpp 兼容服务")
    parser.add_argument("--model", help="本机服务实际载入的模型 ID")
    parser.add_argument("--variants", type=int, help="仅保留原答时使用，默认改写 10 组，0 只整理原稿")
    parser.add_argument("--batch-size", type=int, help="仅按事实作答时使用。每批对话数，默认 1")
    parser.add_argument("--per-answer", type=int, help="完整答复组重复上限，按事实作答默认 1，保留原答默认 6")
    parser.add_argument("--exclude", dest="exclude_path", help="人工排除的候选 sample_id 文本文件，每行一个")
    parser.add_argument("--offline", action="store_true", help="仅回放匹配的本地收据")
    parser.set_defaults(func=run)


def run(args):
    from lib.bootstrap.open_conversation import expand_conversations
    if not args.keep_answers and not args.facts:
        raise ValueError("Specify a facts file or opt in to --keep-answers")
    if (args.facts and args.variants is not None) or (args.keep_answers and args.batch_size is not None):
        raise ValueError("--variants requires --keep-answers and --batch-size requires --facts")
    limit = args.per_answer if args.per_answer is not None else (1 if args.facts else 6)
    summary = expand_conversations(source=args.source, output=args.output, cache=args.cache,
                                   url=args.url, model=args.model, facts_path=args.facts,
                                   variants=args.variants if args.variants is not None else 10,
                                   batch_size=args.batch_size if args.batch_size is not None else 1,
                                   per_answer=limit, offline=args.offline, exclude_path=args.exclude_path)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
