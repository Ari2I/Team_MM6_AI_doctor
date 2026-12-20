"""Start the MM6 prototype with a four-sheet workbook, a directory or a synthetic demo."""

from pathlib import Path
import argparse
from datetime import datetime
import json
import sys
import sqlite3

AI = Path(__file__).resolve().parent
REPO = AI.parent
LOCAL = AI / ".local" / "clinical-rag"
sys.path.insert(0, str(AI / "src"))
if (LOCAL / "deps" / "socksio").is_dir():
    sys.path.append(str(LOCAL / "deps"))

from llm_rag.clinical_rag.application import Application
from llm_rag.clinical_rag.database import ClinicalIndex
from llm_rag.clinical_rag.demo import make_demo
from llm_rag.clinical_rag.engines import settings
from llm_rag.clinical_rag.indexer import LocalTrigrams
from llm_rag.clinical_rag.lsa import LocalLSA
from llm_rag.clinical_rag.report import save
from llm_rag.integration_excel import WorkbookFormatError, WorkbookReadError


def team(sources, output, open_report):
    from llm_rag.clinical_rag.sync import config, paths, refresh
    from llm_rag.integration import IntegrationOptions, analyze_request
    from llm_rag.integration_excel import read_integration_card, write_integration_report
    from llm_rag.ml2.registry import RegistrySnapshot

    base, cfg = config()
    root, registry = paths(base, cfg)
    _, state = refresh(root, cfg, RegistrySnapshot.load(registry))
    print("КР", len(state["counts"]), "· пропущено пакетов Lite", len(state["lite_skipped"]), flush=True)
    failed = False
    for i, path in enumerate(sources, 1):
        try:
            request = read_integration_card(path)
            result = analyze_request(request, options=IntegrationOptions(clinical_dir=str(root.resolve())))
            destination = output / f"{i:03d}"
            write_integration_report(result, destination)
            page = destination / "report.html"
            print(f"{path.name} → {page}", flush=True)
            failed |= result.completeness != "COMPLETE" or any(
                set(pair.reasons).intersection({"SOURCE_ERROR", "AI_UNAVAILABLE", "AI_INVALID_RESPONSE"})
                for pair in result.pairs
            )
            if open_report:
                import webbrowser

                webbrowser.open(page.resolve().as_uri())
        except (ValueError, WorkbookReadError, WorkbookFormatError, OSError) as exc:
            print(f"{path.name} · {type(exc).__name__}", file=sys.stderr)
            failed = True
    return int(failed)


def run(args):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    output = args.output / stamp
    if args.input is None:
        output.mkdir(parents=True, exist_ok=False)
        path = output / "demo.xlsx"
        make_demo(path)
        sources = [path]
    elif args.input.is_dir():
        sources = sorted(p for p in args.input.glob("*.xlsx") if not p.name.startswith("~$"))
    else:
        sources = [args.input]
    if not sources or any(not p.is_file() for p in sources):
        raise ValueError("Не найден файл XLSX.")
    if args.team:
        return team(sources, output, args.open)
    if args.max_packets < 1:
        raise ValueError("Лимит пакетов должен быть положительным.")
    LOCAL.mkdir(exist_ok=True, parents=True)
    embedder = {"lsa": LocalLSA(), "fts": None, "trigrams": LocalTrigrams(), "giga": None}[args.mode]
    if args.mode == "lsa":
        try:
            import numpy  # noqa: F401
        except ImportError:
            print("NumPy недоступен. Использую полнотекстовый поиск.")
            embedder = None
    with ClinicalIndex(LOCAL / "editions.sqlite3") as index:
        app = Application(
            index,
            args.sources,
            args.registry,
            embedder,
            cfg=settings(REPO) if args.pro else None,
            max_packets=args.max_packets,
            vector_cfg=settings(REPO) if args.mode == "giga" else None,
            cache=LOCAL / "embeddings",
        )
        errors = 0
        try:
            print(f"{app.engine} · файлов: {len(sources)}", flush=True)
            for i, path in enumerate(sources, 1):
                try:
                    data = app.run(path)
                except (ValueError, WorkbookReadError, WorkbookFormatError, OSError) as exc:
                    print(f"{path.name}: файл не обработан. {exc}", file=sys.stderr)
                    errors += 1
                    continue
                page = save(data, output / f"{i:03d}")
                print(f"{path.name} → {page}", flush=True)
                for row in data["rows"]:
                    print(
                        "  ", row["item"], row["diagnosis_id"] or "—", row["category"] or "—", row["status"]
                    )
                if args.open:
                    import webbrowser

                    webbrowser.open(page.resolve().as_uri())
            if app.live:
                usage = dict(app.live.provider.usage_totals, calls=app.live.provider.api_calls)
                output.mkdir(exist_ok=True, parents=True)
                (output / "usage.json").write_text(json.dumps(usage, indent=2), encoding="utf-8")
                print("GigaChat Pro · вызовов", usage["calls"], "· токенов", usage["total_tokens"])
        finally:
            app.close()
    return int(bool(errors))


def main():
    parser = argparse.ArgumentParser(description="MM6 · Excel → проверка по локальным КР → отчёт")
    parser.add_argument(
        "input", type=Path, nargs="?", help="XLSX или папка. Без аргументов — синтетический пример"
    )
    parser.add_argument(
        "--sources", type=Path, default=REPO.parents[1] / "verification/test-set-1/official-sources"
    )
    parser.add_argument("--registry", type=Path, default=REPO / ".local/official-inputs/grls/registry.json")
    parser.add_argument("--output", type=Path, default=LOCAL / "runs")
    parser.add_argument(
        "--mode",
        choices=["fts", "trigrams", "lsa", "giga"],
        default="lsa",
        help="giga вызывает внешний API эмбеддингов для всей выбранной КР",
    )
    parser.add_argument("--max-packets", type=int, default=4, help="Лимит Pro на пару")
    parser.add_argument("--pro", action="store_true", help="Включить API GigaChat Pro для публичных выдержек")
    parser.add_argument("--open", action="store_true", help="Открыть отчёт в браузере")
    parser.add_argument(
        "--team",
        action="store_true",
        help="Синхронизация КР, Lite, EmbeddingsGigaR и Pro через analyze_request",
    )
    args = parser.parse_args()
    if args.team and (
        args.pro
        or args.mode != "lsa"
        or args.max_packets != 4
        or args.registry != REPO / ".local/official-inputs/grls/registry.json"
        or args.sources != REPO.parents[1] / "verification/test-set-1/official-sources"
    ):
        parser.error("--team использует настройки RAG_CLINICAL_* и собственные параметры моделей.")
    try:
        return run(args)
    except (OSError, ValueError, KeyError, sqlite3.Error, ImportError, RuntimeError) as exc:
        print(
            f"Не удалось запустить прототип. Проверьте снимки, зависимости и настройки. {exc}",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
