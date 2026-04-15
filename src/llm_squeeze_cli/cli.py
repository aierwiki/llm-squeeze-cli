from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from llm_squeeze_cli.config import (
    format_effective_config,
    get_default_max_input_tokens,
    get_default_max_recompress_attempts,
    get_default_model,
    get_default_preserve_focus,
    get_default_target_tokens,
    init_env_file,
    load_runtime_env,
)
from llm_squeeze_cli.core import SqueezeError, SqueezeRequest, count_tokens, squeeze_text


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="llm-squeeze-cli",
        description="Compress text with an LLM while preserving critical information.",
    )
    parser.add_argument(
        "--init-config",
        action="store_true",
        help="Create a .env template in the current directory and exit.",
    )
    parser.add_argument(
        "--show-config",
        action="store_true",
        help="Show the effective configuration after loading .env and exit.",
    )
    parser.add_argument(
        "--count-tokens",
        action="store_true",
        help="Count input tokens with the current model and exit without calling the LLM.",
    )
    parser.add_argument("--input-file", type=Path, help="Path to the text file to compress.")
    parser.add_argument("--text", help="Raw text to compress. If omitted, read from stdin.")
    parser.add_argument("--output-file", type=Path, help="Write compressed output to a file.")
    parser.add_argument(
        "--target-tokens",
        type=int,
        default=get_default_target_tokens(),
        help="Preferred output token budget. Falls back to LLM_SQUEEZE_TARGET_TOKENS in .env if set.",
    )
    parser.add_argument(
        "--max-recompress-attempts",
        type=int,
        default=get_default_max_recompress_attempts(),
        help="If output exceeds target tokens, automatically recompress up to this many times. Default: 3",
    )
    parser.add_argument(
        "--preserve-focus",
        default=get_default_preserve_focus(),
        help="Aspect(s) that should be preserved with highest priority. Falls back to LLM_SQUEEZE_PRESERVE_FOCUS in .env if set.",
    )
    parser.add_argument("--model", default=get_default_model(), help="OpenAI model name.")
    parser.add_argument(
        "--max-input-tokens",
        type=int,
        default=get_default_max_input_tokens(),
        help="Reject input longer than this token limit.",
    )
    parser.add_argument("--api-key", help="Optional override for OPENAI_API_KEY.")
    parser.add_argument("--base-url", help="Optional override for OPENAI_BASE_URL.")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON metadata including token counts instead of summary only.",
    )
    return parser


def _read_input(args: argparse.Namespace) -> str:
    sources = [bool(args.input_file), bool(args.text)]
    if sum(sources) > 1:
        raise SqueezeError("use only one of --input-file or --text, or pipe data through stdin")

    if args.input_file:
        return args.input_file.read_text(encoding="utf-8")
    if args.text is not None:
        return args.text
    if not sys.stdin.isatty():
        return sys.stdin.read()
    raise SqueezeError("no input provided; use --input-file, --text, or stdin")


def main(argv: list[str] | None = None) -> int:
    load_runtime_env()
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.init_config:
        try:
            env_path = init_env_file(Path.cwd())
        except FileExistsError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"created config template: {env_path}")
        print("fill in the required values, especially OPENAI_API_KEY, then run the command again")
        return 0

    if args.show_config:
        print(format_effective_config())
        return 0

    try:
        text = _read_input(args)
        if args.count_tokens:
            token_count = count_tokens(text, args.model)
            if args.json:
                print(
                    json.dumps(
                        {
                            "tokens": token_count,
                            "model": args.model,
                            "max_input_tokens": args.max_input_tokens,
                            "within_limit": token_count <= args.max_input_tokens,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print(token_count)
            return 0

        result = squeeze_text(
            SqueezeRequest(
                text=text,
                model=args.model,
                max_input_tokens=args.max_input_tokens,
                target_tokens=args.target_tokens,
                max_recompress_attempts=args.max_recompress_attempts,
                preserve_focus=args.preserve_focus,
                api_key=args.api_key,
                base_url=args.base_url,
            )
        )
    except (SqueezeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    output = result.to_json() if args.json else result.summary
    if args.output_file:
        args.output_file.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)
    return 0