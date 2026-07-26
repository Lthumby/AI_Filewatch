"""Entry point wiring the pipeline together:

    Watcher -> queue -> Analyzer -> pipeline.route_file(...) -> Executor

See pipeline.py for the rules -> learned history -> AI classifier ->
confirm chain.
"""

from __future__ import annotations

import logging
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import click

from file_watch import db
from file_watch.analyzer import Analyzer
from file_watch.classifier import DEFAULT_HOST, DEFAULT_MODEL, OllamaClassifier
from file_watch.config import Settings, load_config
from file_watch.dashboard import DEFAULT_PORT as DEFAULT_DASHBOARD_PORT
from file_watch.dashboard import run_dashboard
from file_watch.embeddings import DEFAULT_MODEL as DEFAULT_EMBED_MODEL
from file_watch.embeddings import OllamaEmbedder
from file_watch.executor import Executor
from file_watch.logger import setup_logging
from file_watch.maintenance import find_duplicates, find_stale_files, storage_report
from file_watch.memory import CorrectionStore
from file_watch.pipeline import (
    IGNORED_FILENAMES,
    default_confirm,
    make_auto_accept_confirm,
    noninteractive_confirm,
    route_file,
)
from file_watch.queue import WorkQueue
from file_watch.rules import RuleEngine
from file_watch.search_index import SearchIndex
from file_watch.vision import DEFAULT_MODEL as DEFAULT_VISION_MODEL
from file_watch.vision import OllamaVisionAnalyzer
from file_watch.watcher import FilesystemWatcher

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path("data/file_watch.db")


def _hnsw_index_path(db_path: Path, model: str) -> Path:
    """A separate index file per embedding model -- different models
    produce different-dimension/meaning vectors that can't share one
    HNSW index (see search_index.py)."""
    return db_path.parent / f"{db_path.name}.{model}.hnsw"


def _wait_until_stable(path: Path, checks: int = 3, interval: float = 0.3) -> bool:
    """True once `path`'s size stops changing across `checks` samples, or
    the file's already gone (nothing to wait for). False if it's still
    changing after all checks -- the caller proceeds anyway rather than
    dropping the file; every move stays reversible either way, so a file
    caught mid-write is at worst mis-analyzed, never lost."""
    try:
        last_size = path.stat().st_size
    except OSError:
        return True
    for _ in range(checks):
        time.sleep(interval)
        try:
            size = path.stat().st_size
        except OSError:
            return True
        if size == last_size:
            return True
        last_size = size
    return False


@click.group()
def cli() -> None:
    pass


@cli.command()
@click.argument(
    "directories",
    nargs=-1,
    required=False,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
)
@click.option(
    "--config",
    "config_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="TOML file for unattended runs (e.g. the launchd service). CLI flags "
    "given here still override whatever the config file sets.",
)
@click.option(
    "--dry-run/--no-dry-run", default=None, help="Preview moves without performing them."
)
@click.option("--db-path", type=click.Path(path_type=Path), default=None)
@click.option(
    "--organize-root",
    type=click.Path(path_type=Path),
    default=None,
    help="Root directory that category subfolders (Documents/, Images/, ...) are created under.",
)
@click.option(
    "--ai/--no-ai",
    "use_ai",
    default=None,
    help="Fall back to a local Ollama model for files no rule matches. "
    "Degrades to skipping those files if Ollama isn't reachable.",
)
@click.option("--classifier-model", default=None, help="Ollama model name.")
@click.option("--ollama-host", default=None)
@click.option(
    "--search/--no-search",
    "use_search",
    default=None,
    help="Index processed files for `file-watch search`. Degrades to skipping "
    "indexing if Ollama isn't reachable.",
)
@click.option("--embedding-model", default=None)
@click.option(
    "--vision/--no-vision",
    "use_vision",
    default=None,
    help="Describe images OCR found no text in, using a local Ollama vision model. "
    "Degrades to skipping description if Ollama isn't reachable.",
)
@click.option("--vision-model", default=None)
@click.option(
    "--interactive/--non-interactive",
    "interactive",
    default=None,
    help="Whether to prompt for AI-suggested moves. Default: auto-detect from "
    "whether stdin is a terminal. A background service (no terminal attached) "
    "must never block on a prompt, so it auto-declines AI suggestions instead "
    "of hanging -- those files are left in place for a later interactive run, "
    "unless --auto-accept-threshold is set.",
)
@click.option(
    "--auto-accept-threshold",
    type=float,
    default=None,
    help="Non-interactive mode only: apply an AI subfolder suggestion automatically "
    "when its confidence is >= this value (0.0-1.0), no human review. Below it, "
    "still declines. The top-level category is never affected either way -- "
    "that's always Rule Engine-only -- and every accepted move is still an "
    "ordinary, reversible Executor proposal (`file-watch undo` works exactly the "
    "same). Omit to keep always-decline behavior in non-interactive mode.",
)
def watch(
    directories: tuple[Path, ...],
    config_path: Path | None,
    dry_run: bool | None,
    db_path: Path | None,
    organize_root: Path | None,
    use_ai: bool | None,
    classifier_model: str | None,
    ollama_host: str | None,
    use_search: bool | None,
    embedding_model: str | None,
    use_vision: bool | None,
    vision_model: str | None,
    interactive: bool | None,
    auto_accept_threshold: float | None,
) -> None:
    """Watch DIRECTORIES and organize new files as they arrive.

    DIRECTORIES may be omitted if --config sets watch_dirs. Precedence for
    every setting: CLI flag > --config file > built-in default.
    """
    config = load_config(config_path) if config_path else {}
    if interactive is None:
        interactive = sys.stdin.isatty()
    auto_accept_threshold = auto_accept_threshold or config.get("auto_accept_threshold")

    if interactive:
        confirm = default_confirm
    elif auto_accept_threshold is not None:
        confirm = make_auto_accept_confirm(auto_accept_threshold)
    else:
        confirm = noninteractive_confirm

    watch_dirs = list(directories) if directories else config.get("watch_dirs")
    if not watch_dirs:
        raise click.UsageError("Provide DIRECTORIES, or set watch_dirs in --config.")

    dry_run = dry_run if dry_run is not None else config.get("dry_run", True)
    db_path = db_path or config.get("db_path", DEFAULT_DB_PATH)
    organize_root = organize_root or config.get("organize_root", Path("organized"))
    use_ai = use_ai if use_ai is not None else config.get("use_ai", True)
    classifier_model = classifier_model or config.get("classifier_model", DEFAULT_MODEL)
    ollama_host = ollama_host or config.get("ollama_host", DEFAULT_HOST)
    use_search = use_search if use_search is not None else config.get("use_search", True)
    embedding_model = embedding_model or config.get("embedding_model", DEFAULT_EMBED_MODEL)
    use_vision = use_vision if use_vision is not None else config.get("use_vision", True)
    vision_model = vision_model or config.get("vision_model", DEFAULT_VISION_MODEL)

    settings_kwargs = dict(
        watch_dirs=watch_dirs,
        dry_run=dry_run,
        db_path=db_path,
        organize_root=organize_root,
    )
    if "log_path" in config:
        settings_kwargs["log_path"] = config["log_path"]
    if "rules" in config:
        settings_kwargs["rules"] = config["rules"]
    settings = Settings(**settings_kwargs)
    setup_logging(settings.log_path)

    conn = db.connect(settings.db_path)
    db.init_db(conn)

    work_queue = WorkQueue(conn)
    executor = Executor(conn, dry_run=settings.dry_run)
    vision = OllamaVisionAnalyzer(model=vision_model, host=ollama_host) if use_vision else None
    analyzer = Analyzer(vision=vision)
    rule_engine = RuleEngine(settings.organize_root, settings.rules)
    memory = CorrectionStore(conn)
    classifier = (
        OllamaClassifier(model=classifier_model, host=ollama_host) if use_ai else None
    )
    search_index = (
        SearchIndex(
            conn,
            OllamaEmbedder(model=embedding_model, host=ollama_host),
            index_path=_hnsw_index_path(settings.db_path, embedding_model),
        )
        if use_search
        else None
    )
    watcher = FilesystemWatcher(settings.watch_dirs, work_queue)

    watcher.start()
    click.echo(
        f"Watching {', '.join(str(d) for d in settings.watch_dirs)} "
        f"(dry_run={settings.dry_run}, ai={use_ai}, search={use_search}, vision={use_vision}, "
        f"interactive={interactive}, auto_accept_threshold={auto_accept_threshold})"
    )
    try:
        while True:
            event = work_queue.dequeue()
            if event is None:
                time.sleep(1)
                continue
            if not event.path.exists():
                continue
            if event.path.name in IGNORED_FILENAMES:
                continue

            # One bad file (permission denied, a corrupt document that
            # crashes a parser, a transient DB error) must not take the
            # whole service down -- log it and keep watching. Only
            # KeyboardInterrupt/SystemExit (not caught by `except
            # Exception`) should ever stop this loop.
            try:
                if not _wait_until_stable(event.path):
                    click.echo(f"warning: {event.path} is still being written; processing anyway")

                record = analyzer.analyze(event.path)
                final_path = route_file(
                    record,
                    rule_engine=rule_engine,
                    memory=memory,
                    classifier=classifier,
                    executor=executor,
                    confirm=confirm,
                )
                if search_index is not None and not settings.dry_run:
                    search_index.index(record, final_path)
            except Exception:
                logger.error(
                    "failed to process %s; skipping and continuing", event.path, exc_info=True
                )
    except KeyboardInterrupt:
        click.echo("\nStopping.")
    finally:
        watcher.stop()
        conn.close()


@cli.command()
@click.option("--last", "undo_last", is_flag=True, help="Undo the most recent committed action.")
@click.option("--all", "undo_all_flag", is_flag=True, help="Undo every committed action.")
@click.option("--db-path", type=click.Path(path_type=Path), default=DEFAULT_DB_PATH)
def undo(undo_last: bool, undo_all_flag: bool, db_path: Path) -> None:
    """Reverse committed moves via the undo journal."""
    conn = db.connect(db_path)
    db.init_db(conn)
    executor = Executor(conn, dry_run=False)

    if undo_all_flag:
        executor.undo_all()
        click.echo("Undid all committed actions.")
    elif undo_last:
        row = conn.execute(
            "SELECT id FROM journal WHERE status = 'committed' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            click.echo("Nothing to undo.")
        else:
            executor.undo(row["id"])
            click.echo(f"Undid entry {row['id']}.")
    else:
        click.echo("Specify --last or --all.")

    conn.close()


@cli.command()
@click.option("--db-path", type=click.Path(path_type=Path), default=DEFAULT_DB_PATH)
@click.option(
    "--older-than-days",
    type=int,
    default=90,
    help="Delete dequeued queue rows and resolved (committed/undone) journal "
    "entries older than this, then reclaim disk space. Pending entries are "
    "never touched. Note: pruning a committed entry means it can no longer "
    "be undone -- 90 days is a deliberately conservative default.",
)
def prune(db_path: Path, older_than_days: int) -> None:
    """Bound the database's growth on a long-running install."""
    conn = db.connect(db_path)
    db.init_db(conn)
    cutoff = (datetime.now() - timedelta(days=older_than_days)).isoformat()

    queue_deleted = conn.execute(
        "DELETE FROM queue WHERE dequeued = 1 AND detected_at < ?", (cutoff,)
    ).rowcount
    journal_deleted = conn.execute(
        "DELETE FROM journal WHERE status IN ('committed', 'undone') AND created_at < ?",
        (cutoff,),
    ).rowcount
    conn.commit()
    conn.execute("VACUUM")

    click.echo(
        f"Pruned {queue_deleted} queue row(s) and {journal_deleted} journal "
        f"row(s) older than {older_than_days} days."
    )
    conn.close()


@cli.command()
@click.argument("query", nargs=-1, required=True)
@click.option("--db-path", type=click.Path(path_type=Path), default=DEFAULT_DB_PATH)
@click.option("--ollama-host", default=DEFAULT_HOST)
@click.option("--embedding-model", default=DEFAULT_EMBED_MODEL)
@click.option("-n", "--top", "top_k", default=10, help="Number of results to show.")
def search(query: tuple[str, ...], db_path: Path, ollama_host: str, embedding_model: str, top_k: int) -> None:
    """Semantic search over previously indexed files."""
    conn = db.connect(db_path)
    db.init_db(conn)
    index = SearchIndex(
        conn,
        OllamaEmbedder(model=embedding_model, host=ollama_host),
        index_path=_hnsw_index_path(db_path, embedding_model),
    )

    results = index.search(" ".join(query), top_k=top_k)
    if not results:
        click.echo("No results (nothing indexed yet, or the embedding model is unreachable).")
    for path, score in results:
        click.echo(f"{score:.3f}  {path}")

    conn.close()


@cli.command()
@click.argument(
    "directories",
    nargs=-1,
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
)
@click.option("--db-path", type=click.Path(path_type=Path), default=DEFAULT_DB_PATH)
@click.option("--ollama-host", default=DEFAULT_HOST)
@click.option("--embedding-model", default=DEFAULT_EMBED_MODEL)
@click.option("--vision/--no-vision", "use_vision", default=True)
@click.option("--vision-model", default=DEFAULT_VISION_MODEL)
def reindex(
    directories: tuple[Path, ...],
    db_path: Path,
    ollama_host: str,
    embedding_model: str,
    use_vision: bool,
    vision_model: str,
) -> None:
    """Backfill the search index for existing files under DIRECTORIES
    (e.g. an already-organized tree), without moving anything."""
    conn = db.connect(db_path)
    db.init_db(conn)
    vision = OllamaVisionAnalyzer(model=vision_model, host=ollama_host) if use_vision else None
    analyzer = Analyzer(vision=vision)
    index = SearchIndex(
        conn,
        OllamaEmbedder(model=embedding_model, host=ollama_host),
        index_path=_hnsw_index_path(db_path, embedding_model),
    )

    pruned = index.prune_missing()

    count = 0
    for directory in directories:
        for path in Path(directory).rglob("*"):
            if path.is_file() and path.name not in IGNORED_FILENAMES:
                record = analyzer.analyze(path)
                index.index(record, path)
                count += 1

    click.echo(f"Indexed {count} file(s), pruned {pruned} stale entries.")
    conn.close()


@cli.command()
@click.argument(
    "organize_root", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
@click.option("--dry-run/--no-dry-run", default=True, help="Preview moves without performing them.")
@click.option("--db-path", type=click.Path(path_type=Path), default=DEFAULT_DB_PATH)
@click.option(
    "--dedupe/--no-dedupe",
    default=True,
    help="Consolidate duplicate files into ORGANIZE_ROOT/Duplicates/.",
)
@click.option(
    "--archive-older-than-days",
    type=int,
    default=None,
    help="Also move files last modified more than N days ago into ORGANIZE_ROOT/Archive/.",
)
def maintain(
    organize_root: Path,
    dry_run: bool,
    db_path: Path,
    dedupe: bool,
    archive_older_than_days: int | None,
) -> None:
    """Report storage usage and, optionally, propose deduplication/archival
    moves for ORGANIZE_ROOT. Every move goes through the same Executor
    journal as `watch` -- nothing is deleted, and `file-watch undo` reverses
    it just like any other action."""
    conn = db.connect(db_path)
    db.init_db(conn)
    executor = Executor(conn, dry_run=dry_run)

    report = storage_report(organize_root)
    click.echo(f"Storage under {organize_root}: {report.total_bytes / 1e6:.1f} MB total")
    for subdir, size in sorted(report.by_subdir.items(), key=lambda kv: -kv[1]):
        click.echo(f"  {subdir}: {size / 1e6:.1f} MB")

    if dedupe:
        groups = find_duplicates(organize_root)
        click.echo(f"\nFound {len(groups)} duplicate group(s).")
        for paths in groups.values():
            # Prefer keeping a file not already relocated to Duplicates/;
            # among those, keep the oldest (likely the original).
            ordered = sorted(paths, key=lambda p: (p.parent.name == "Duplicates", p.stat().st_mtime))
            keep, extras = ordered[0], ordered[1:]
            for dup in extras:
                if dup.parent.name == "Duplicates":
                    continue
                dest = organize_root / "Duplicates" / dup.name
                entry = executor.propose(dup, dest, f"duplicate of {keep}")
                executor.commit(entry.id)
                click.echo(f"  duplicate: {dup} (keeping {keep})")

    if archive_older_than_days is not None:
        stale = find_stale_files(organize_root, archive_older_than_days)
        click.echo(f"\nFound {len(stale)} file(s) older than {archive_older_than_days} days.")
        for path in stale:
            if path.parent.name in ("Archive", "Duplicates"):
                continue
            dest = organize_root / "Archive" / path.name
            entry = executor.propose(path, dest, f"older than {archive_older_than_days} days")
            executor.commit(entry.id)
            click.echo(f"  archiving: {path}")

    conn.close()


@cli.command()
@click.option("--db-path", type=click.Path(path_type=Path), default=DEFAULT_DB_PATH)
@click.option(
    "--organize-root",
    type=click.Path(path_type=Path),
    default=Path("organized"),
    help="Same organize root as `watch`, so storage/category stats reflect the real tree.",
)
@click.option("--log-path", type=click.Path(path_type=Path), default=Path("data/file_watch.log"))
@click.option("--port", type=int, default=DEFAULT_DASHBOARD_PORT)
@click.option("--open/--no-open", "open_browser", default=True, help="Open the page automatically.")
def dashboard(db_path: Path, organize_root: Path, log_path: Path, port: int, open_browser: bool) -> None:
    """Serve a local, read-only dashboard: recent actions, confidence,
    storage, and last activity. Separate from `watch` on purpose -- it
    costs nothing when nobody's looking at it, and a UI bug can never
    touch the file-organizing path."""
    run_dashboard(db_path, organize_root, log_path, port=port, open_browser=open_browser)


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
