"""uv run python -m evals --provider nvidia"""

import argparse
import asyncio
import dataclasses
import time
from pathlib import Path

from laxmana import config, providers

from .harness import dump, exam
from .scenarios import SCENARIOS


def main():
    p = argparse.ArgumentParser(prog="evals", description="Test how well a model drives Laxmana. Nothing on the computer is changed.")
    p.add_argument("--provider", choices=config.PROVIDERS, required=True)
    p.add_argument("--model", help="try this model instead of the one in the settings (nvidia only)")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--only", choices=[s.name for s in SCENARIOS], nargs="+")
    args = p.parse_args()
    settings = dataclasses.replace(config.load(), provider=args.provider, backups=[])  # one model at a time
    if args.model:
        if args.provider in ("fake", "local"):
            p.error("--model only works with a cloud service")
        settings.model = args.model
    if args.provider not in ("fake", "local"):
        print("This sends made-up questions, files and tool results to NVIDIA, never your own files or chats. If the model "
              "asks about this computer, it is told the processor, memory, disk and battery levels.")
    try:
        provider = providers.make(settings)
    except RuntimeError as e:
        raise SystemExit(str(e))
    chosen = [s for s in SCENARIOS if not args.only or s.name in args.only]
    rows = asyncio.run(exam(provider, chosen, args.repeat))
    label = args.provider + (f"-{args.model.split('/')[-1]}" if args.model else "")
    out = Path(__file__).parent / "results" / f"{label}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    dump(rows, out)
    print(f"\n{sum(r['passed'] for r in rows)} of {len(rows)} passed. Answers: {out}")


if __name__ == "__main__":
    main()
