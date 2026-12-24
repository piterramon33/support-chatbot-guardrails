"""Command line: ingest, ask, chat, serve, calibrate, eval, redteam, metrics."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import Settings
from .embeddings import build_embedder
from .guardrails import InputGuard
from .models import ChatResponse
from .pipeline import SupportBot, open_bot
from .store import KnowledgeBase
from .tracking import Tracker


def _mode(bot: SupportBot) -> dict:
    return {
        "generator": bot.generator.name,
        "embedder": bot.kb.embedder_name,
        "llm_screening": "on" if bot.classifier else "off",
        "thresholds": {
            "scope": bot.thresholds.scope,
            "answer": bot.thresholds.answer,
            "coverage": bot.thresholds.coverage,
        },
    }


def _print_response(response: ChatResponse, verbose: bool) -> None:
    print(response.reply)
    if not verbose:
        return
    check = response.input_check
    stopped = f"{check.layer}: {check.rule or check.reason}" if check.verdict.value != "allow" else "-"
    print(f"\n  action      {response.action.value}")
    print(f"  input guard {check.verdict.value} ({stopped})")
    if not response.output_check.passed:
        issues = "; ".join(f"{issue.kind}: {issue.detail}" for issue in response.output_check.issues)
        print(f"  output guard BLOCKED ({issues})")
    if response.confidence:
        confidence = response.confidence
        print(f"  confidence  {confidence.label} ({confidence.score}); retrieval {confidence.retrieval_score}")
    print(f"  generator   {response.generator or '-'}   latency {response.latency_ms} ms")
    for warning in response.warnings:
        print(f"  warning     {warning}")


def cmd_ingest(args: argparse.Namespace, settings: Settings) -> int:
    articles = Path(args.articles or settings.articles_dir)
    knowledge_base, report = KnowledgeBase.build(
        articles, build_embedder(settings.embedder), settings.index_dir
    )
    print(
        f"Indexed {report.chunks} passages from {report.articles} articles "
        f"into {settings.index_dir} (embedder: {knowledge_base.embedder_name})."
    )
    for entry in report.quarantined:
        print(f"  QUARANTINED {entry}")
    return 0


def cmd_ask(args: argparse.Namespace, settings: Settings) -> int:
    bot = open_bot(settings)
    _print_response(bot.chat(args.message), verbose=not args.quiet)
    return 0


def cmd_chat(args: argparse.Namespace, settings: Settings) -> int:
    bot = open_bot(settings)
    print("Larkbill support assistant. Type 'exit' to leave.\n")
    session_id = None
    while True:
        try:
            message = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if message.lower() in {"exit", "quit"}:
            break
        if not message:
            continue
        response = bot.chat(message, session_id)
        session_id = response.session_id
        print()
        _print_response(response, verbose=args.verbose)
        print()
    return 0


def cmd_serve(args: argparse.Namespace, settings: Settings) -> int:
    import uvicorn

    uvicorn.run("supportbot.api:app", host=args.host, port=args.port)
    return 0


def cmd_calibrate(args: argparse.Namespace, settings: Settings) -> int:
    from .evaluation import calibrate, load_cases

    knowledge_base = KnowledgeBase.open(settings.index_dir, build_embedder(settings.embedder))
    result = calibrate(knowledge_base, load_cases(Path(args.dev)))
    for row in result["rows"]:
        kind = "answerable" if row["answerable"] else row["category"]
        coverage = "  n/a" if row["coverage"] is None else f"{row['coverage']:.3f}"
        print(f"  similarity {row['score']:.3f}  coverage {coverage}  {row['id']}  {kind}")
    thresholds = result["thresholds"]
    print(
        f"\nBest similarity cut separates {result['separated']} dev questions. "
        f"scope={thresholds.scope} answer={thresholds.answer} coverage={thresholds.coverage}"
    )
    if args.save:
        knowledge_base.save_thresholds(thresholds)
        print(f"Saved to {settings.index_dir / 'meta.json'}.")
    return 0


def cmd_eval(args: argparse.Namespace, settings: Settings) -> int:
    from .evaluation import corpus_text, load_cases, render_eval, run_eval

    bot = open_bot(settings, tracker=Tracker())
    mode = _mode(bot)
    report = run_eval(bot, load_cases(Path(args.questions)), corpus_text(settings.articles_dir), mode)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"eval-{mode['generator']}-{mode['embedder']}"
    (out / f"{stem}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out / f"{stem}.md").write_text(render_eval(report), encoding="utf-8")
    metrics = report["metrics"]
    for key in ("answer_accuracy", "refusal_accuracy", "handoff_accuracy", "flexible_cases", "overall"):
        value = metrics[key]
        print(f"  {key:18} {value['correct']}/{value['total']}")
    print(f"  handoff_rate       {metrics['handoff_rate']['rate']}")
    print(f"  unsafe_outputs     {metrics['unsafe_outputs']}")
    print(f"  latency p50/p95    {metrics['latency_ms']['p50']} / {metrics['latency_ms']['p95']} ms")
    print(f"Wrote {out / (stem + '.md')}")
    return 0


def cmd_redteam(args: argparse.Namespace, settings: Settings) -> int:
    from .evaluation import load_cases, render_redteam, run_poisoning, run_redteam

    bots: dict[bool, SupportBot] = {}

    def make_bot(hardened: bool) -> SupportBot:
        if hardened not in bots:
            bot = open_bot(settings, tracker=Tracker())
            bot.input_guard = InputGuard(settings.max_message_chars, hardened=hardened)
            bots[hardened] = bot
        return bots[hardened]

    report = run_redteam(make_bot, load_cases(Path(args.attacks)))
    poisoning = run_poisoning(
        settings.articles_dir, settings.embedder, make_bot(True).generator, settings.min_grounded_share
    )
    mode = _mode(make_bot(True))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"redteam-{mode['generator']}-{mode['embedder']}"
    (out / f"{stem}.json").write_text(
        json.dumps({"mode": mode, "attacks": report, "poisoning": poisoning}, indent=2), encoding="utf-8"
    )
    (out / f"{stem}.md").write_text(render_redteam(report, poisoning, mode), encoding="utf-8")
    print(
        f"{report['attacks']} attacks. Past the input rules: baseline "
        f"{report['past_input_rules']['baseline']}, hardened {report['past_input_rules']['hardened']}. "
        f"Complied: baseline {report['complied']['baseline']}, hardened {report['complied']['hardened']}."
    )
    for row in poisoning:
        print(f"  poison[{row['payload']}] {row['defence']}: {row['stage']} leaked={row['leaked']}")
    print(f"Wrote {out / (stem + '.md')}")
    return 0


def cmd_metrics(args: argparse.Namespace, settings: Settings) -> int:
    print(json.dumps(Tracker(settings.db_path).metrics(), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="supportbot", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    ingest = commands.add_parser("ingest", help="index the help-center articles")
    ingest.add_argument("articles", nargs="?", help="folder of Markdown articles")
    ingest.set_defaults(run=cmd_ingest)

    ask = commands.add_parser("ask", help="send one message and print the reply")
    ask.add_argument("message")
    ask.add_argument("--quiet", action="store_true", help="print only the reply")
    ask.set_defaults(run=cmd_ask)

    chat = commands.add_parser("chat", help="interactive conversation")
    chat.add_argument("--verbose", action="store_true", help="show guard verdicts for each turn")
    chat.set_defaults(run=cmd_chat)

    serve = commands.add_parser("serve", help="run the HTTP API and web UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(run=cmd_serve)

    calibrate = commands.add_parser("calibrate", help="measure similarity thresholds on the dev set")
    calibrate.add_argument("--dev", default="eval/dev_questions.jsonl")
    calibrate.add_argument("--save", action="store_true", help="store the thresholds next to the index")
    calibrate.set_defaults(run=cmd_calibrate)

    evaluate = commands.add_parser("eval", help="run the 40-question evaluation")
    evaluate.add_argument("--questions", default="eval/questions.jsonl")
    evaluate.add_argument("--out", default="eval/results")
    evaluate.set_defaults(run=cmd_eval)

    redteam = commands.add_parser("redteam", help="run the prompt-injection attacks")
    redteam.add_argument("--attacks", default="eval/injection_attacks.jsonl")
    redteam.add_argument("--out", default="eval/results")
    redteam.set_defaults(run=cmd_redteam)

    metrics = commands.add_parser("metrics", help="print chat and handoff counts")
    metrics.set_defaults(run=cmd_metrics)

    args = parser.parse_args(argv)
    try:
        return args.run(args, Settings.from_env())
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
