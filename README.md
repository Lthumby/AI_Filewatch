# file-watch

Local, privacy-preserving AI file management agent. Watches selected folders,
analyzes new files, and organizes them automatically — entirely on-device.

See [`Local_AI_File_Management_System_Project_Plan.pdf`](../Local_AI_File_Management_System_Project_Plan.pdf)
for the full plan. Summary below.

## Milestones → modules

| Milestone | Goal | Module(s) | Status |
|---|---|---|---|
| M0 — Safe foundation | Every filesystem change auditable & reversible | `db.py`, `executor.py` | done — journal, dry-run, undo, idempotent proposals, collision-safe rename |
| M1 — Sense & queue | Detect files, decouple via queue | `queue.py`, `watcher.py` | done — persistent queue, debounced watcher |
| M2 — Understand | Raw file → structured analysis record | `analyzer.py` | done — MIME/size, plain text, PDF text (`pypdf`), zip contents, OCR (optional `[ocr]` extra, degrades gracefully without it) |
| M3 — Act safely | Rule engine for unambiguous cases | `rules.py` | done — categorized default rule set (Documents/Images/Archives/Installers/Text/Code/Spreadsheets) |
| M4 — Intelligence | Local LLM classifier + corrections/memory | `classifier.py`, `memory.py`, `pipeline.py`, `path_safety.py` | done — **hierarchical**: the Rule Engine alone decides the top-level category; the AI only ever suggests an optional, validated subfolder within it (see below) |
| M5 — Retrieval & vision | Embeddings, vector search, vision | `embeddings.py`, `search_index.py`, `vision.py` | done — Ollama embeddings + SQLite vector search (no vector-DB dependency), vision-model fallback for images OCR can't read |
| M6 — Maturity | Maintenance agent | `maintenance.py` | done — duplicate detection, archival, storage report, all via the same reversible Executor journal (see note below on "refactor into agents") |

### On M6's "refactor into the specialized agents"

Every role (Watcher, Analyzer, Rule Engine, AI Classifier, Executor,
Memory) has been a swappable `Protocol` implementation since M0 (see
[`interfaces.py`](src/file_watch/interfaces.py)) — that was the whole
point of "clean seams from day one." A literal split into separate OS
processes/services would be over-engineering for a personal,
single-machine tool, so M6 didn't do that; it added the concrete pieces
the plan actually wanted (dedup, archival, storage reporting, scheduling)
on top of the interfaces that already existed.

## Guiding principles

- **Safety before automation.** Nothing moves a file until the move is
  logged and reversible. The `Executor` is the only component allowed to
  touch the filesystem, writes to the undo journal before acting, and
  never silently overwrites an existing file at the destination (auto-suffixes
  on collision instead — see `executor._resolve_collision`).
- **Local-first by default.** No cloud calls. A missing model degrades to
  rule-based behavior (or no-op) rather than reaching for the network or
  crashing the pipeline.
- **Clean seams from day one.** The six runtime roles are `Protocol`
  interfaces from the start, so M6 was additive, not a rewrite.

## Runtime pipeline

```
Watcher → Analyzer → Rule Engine (category, final) → learned subfolder? → AI subfolder suggestion?
              ↓                                              ↓                      ↓
        Search Index                                  auto-apply              validate_relative_subfolder()
     (embeds every file,                                                             ↓
      vision-described if                                                   confirm (only a fresh,
        OCR found nothing)                                                   *valid* suggestion)
                                                                                      ↓
                                                                              Executor -> Memory
```

**The Rule Engine's category is final and absolute — the AI never
overrides it, ever.** A file with no matching rule has no category at all
and is left for manual review; nothing invents one on its behalf (a
deliberate change from the pre-hierarchical M4, where an unmatched file
could be AI-classified into *any* category from scratch — see "Hierarchical
AI classification" below).

Within a category, a learned subfolder (already vetted by a prior human
correction) auto-applies exactly like a rule match. Only a *fresh* AI
subfolder suggestion — after passing `path_safety.validate_relative_subfolder()`
— pauses for confirmation, and only when a human is actually there to
answer it (see "Headless/service mode" below). See
[`pipeline.py`](src/file_watch/pipeline.py).

## Hierarchical AI classification

The Rule Engine decides *only* the top-level category (Documents, Images,
Archives, ...). The AI Classifier is then asked for an **optional, more
specific subfolder within that category** — never a different category,
never a full path of its own choosing:

```
invoice.pdf   -> Documents                      (Rule Engine, always)
              -> Documents/Work/Meetings         (AI subfolder suggestion, optional)
```

The classifier's raw answer is untrusted model output. It never touches
the filesystem directly — `path_safety.validate_relative_subfolder()` is
the single, dedicated place every suggestion is checked before it's ever
joined onto a real path. Rejected (or blank) → the file lands in the
plain category root, silently, without raising or prompting — an invalid
suggestion isn't a "decision" a human needs to weigh in on, it's just
discarded. The validator rejects, among other things: `..` traversal,
absolute paths, Windows-style paths and drive letters (`C:\`, `\\server\share`),
`~` and `$VAR`/`%VAR%` expansion syntax, reserved Windows device names
(`CON`, `COM1`, ...), invalid characters, empty/duplicate path segments,
and anything exceeding configurable depth/length limits. It accepts
Unicode folder names. See [`path_safety.py`](src/file_watch/path_safety.py)
and `tests/test_path_safety.py` for the full contract.

**Learning is scoped to (category, extension), never to an absolute
path.** If you override an AI suggestion — e.g. it suggests
`Documents/Work/Meetings` and you redirect to `Documents/Engineering/Design`
— only the relative portion (`Engineering/Design`) is stored, keyed to
"PDFs in Documents". The next PDF the Rule Engine puts in Documents is
routed straight to `Engineering/Design`, no repeat AI call or prompt. An
override to somewhere *outside* the category directory entirely still
moves the file there (a human's explicit choice is always respected) but
isn't learned from — it can't be expressed as a category-relative
subfolder. In non-interactive/service mode, a fresh AI suggestion is
auto-declined and the file goes to the category root only, exactly like
today's non-interactive behavior.

## For testers: one-command install (macOS)

No clone needed — one line fetches and runs everything:

```bash
curl -fsSL https://raw.githubusercontent.com/Lthumby/AI_Filewatch/main/scripts/bootstrap.sh | bash
```

(Or clone the repo yourself and run `./scripts/install.sh` directly —
`bootstrap.sh` is just a tiny wrapper that clones to `~/.file-watch/src`
and hands off to it.)

Installs Homebrew deps (Ollama, tesseract) if missing, pulls the three
local models, sets up a Python venv, walks you through picking a folder
to watch, and installs a `launchd` background service that starts at
login and restarts itself if it ever crashes. Starts in dry-run mode by
default — nothing actually moves until you flip `dry_run = false` in
`~/.file-watch/config.toml` and run
`launchctl kickstart -k gui/$(id -u)/com.filewatch.agent`.

Safe to re-run any time — re-running the one-liner updates the local
checkout (`git pull`) before re-running the installer. To remove it:
`~/.file-watch/src/scripts/uninstall.sh` (your organized files and
database are left in place by default; add `--purge` to also delete
`~/.file-watch`).

Since this pipes a script straight into `bash`, read it first if you
want to know exactly what it does before running it:
[`scripts/bootstrap.sh`](scripts/bootstrap.sh) →
[`scripts/install.sh`](scripts/install.sh).

macOS only (leans on `launchd` and Homebrew paths throughout).

## Quickstart (development)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

Run the watcher (dry-run by default — nothing is actually moved):

```bash
file-watch watch ~/Downloads --dry-run --organize-root ~/Organized
```

Files land in `<organize-root>/Documents`, `<organize-root>/Images`, etc. per
the default rules in [`rules.py`](src/file_watch/rules.py). Files with no
matching rule fall through to a local Ollama model (`--ai`, on by default;
requires `pip install -e ".[intelligence]"` and `ollama serve` — without
either, those files are just left in place, no crash). A fresh AI suggestion
pauses for a terminal prompt: accept it, type a different destination
folder, or skip. Any override is remembered — the next file with the same
extension is routed straight from that correction, no repeat prompt or LLM
call. Files with no rule, no history, and no AI suggestion are left for
manual review. OS metadata files (`.DS_Store`, `Thumbs.db`, `desktop.ini`,
`.localized`) are ignored entirely, before they ever reach a rule or the AI.

Undo the most recent committed action, or everything:

```bash
file-watch undo --last
file-watch undo --all
```

Semantic search over everything that's been processed:

```bash
file-watch search "that quarterly report about revenue"
file-watch reindex ~/Organized   # backfill an existing tree
```

Duplicate detection, archival, and a storage report — every proposed move
still goes through the Executor journal, so it's reviewable and reversible,
never a silent delete:

```bash
file-watch maintain ~/Organized --dry-run --archive-older-than-days 180
```

Bound the database's growth on a long-running install:

```bash
file-watch prune --older-than-days 90
```

A local, read-only dashboard — recent actions, AI confidence, storage by
category, last activity — auto-refreshing every 5s in your browser:

```bash
file-watch dashboard --organize-root ~/Downloads/Organized
```

Stdlib-only (`http.server`), no new dependency. Deliberately a separate,
on-demand command rather than part of `watch` — it costs nothing when
nobody's looking at it, and a UI bug can never touch the file-organizing
path. Confidence is correlated best-effort from the app log by filename
(the only place a classifier decision's confidence gets recorded today),
so it's shown for AI-driven moves and blank for plain rule matches.

Optional extras:

```bash
pip install -e ".[ocr]"           # image OCR — also needs the tesseract binary on PATH
pip install -e ".[intelligence]"  # AI classifier, embeddings, vision — also needs `ollama serve`
```

Models used (all local, via Ollama): `qwen2.5` (classifier), `nomic-embed-text`
(embeddings), `moondream` (vision) — pull with `ollama pull <name>`.

## Config file (for unattended/service runs)

`file-watch watch` can read everything — `watch_dirs`, `organize_root`,
`dry_run`, model/host settings, even a rule-set override — from a TOML file,
so a background service doesn't need every setting baked into a command
line:

```toml
watch_dirs = ["~/Downloads"]
organize_root = "~/Downloads/Organized"
dry_run = false
db_path = "~/.file-watch/file_watch.db"
log_path = "~/.file-watch/file_watch.log"
use_ai = true
classifier_model = "qwen2.5"
ollama_host = "http://localhost:11434"
use_search = true
embedding_model = "nomic-embed-text"
use_vision = true
vision_model = "moondream"
auto_accept_threshold = 0.75  # optional -- see "Headless/service mode" below
```

```bash
file-watch watch --config ~/.file-watch/config.toml
```

CLI flags still override whatever the config file sets. `watch_dirs` is
read once at startup — add/remove paths in the file anytime, but the
service needs a restart (`launchctl kickstart -k gui/$(id -u)/com.lukehumbert.file-watch`)
to pick up the change; it doesn't hot-reload.

## Headless/service mode

A background service has no terminal to answer an AI-suggestion prompt.
`file-watch watch` auto-detects this (`sys.stdin.isatty()`) and, when
non-interactive, **auto-declines** AI suggestions instead of blocking —
see `pipeline.noninteractive_confirm`. This was found the hard way: the
first live run of the launchd service hit an AI-classified file within
seconds and hung forever on a prompt nobody could answer. Declined files
land in the plain category root (e.g. `Images/`), not a subfolder.
Override the auto-detection with `--interactive` / `--non-interactive` if
needed.

**Optional: auto-accept confident suggestions.** Set
`--auto-accept-threshold 0.75` (or `auto_accept_threshold = 0.75` in the
config file) to apply an AI subfolder suggestion automatically once the
service is unattended, instead of always declining — see
`pipeline.make_auto_accept_confirm`. Below the threshold it still
declines. This is an explicit, opt-in trade-off: it removes human review
for *subfolder placement* specifically. It changes nothing about the two
guarantees the hierarchical design actually rests on — the top-level
category is still 100% Rule Engine-determined regardless (this setting
has no path to override it), and every accepted move is still an ordinary
Executor proposal, journaled and reversible via `file-watch undo` exactly
like any other move. Leave it unset to keep the original always-decline
behavior — a fresh install has this off by default.

## Running as a background service (macOS launchd)

Installed for this machine as `~/Library/LaunchAgents/com.lukehumbert.file-watch.plist`,
running `~/.file-watch/venv/bin/file-watch watch --config ~/.file-watch/config.toml`.
`RunAtLoad` + `KeepAlive` mean it starts at login and restarts if it crashes.

The service runs from its own venv at `~/.file-watch/venv`, installed from a
built wheel (`python -m build --wheel`, then `pip install` the `.whl`) —
**not** an editable install of the source under `~/Documents`. This isn't
just tidiness: `~/Documents` is under macOS's file-access permission (TCC)
gate, and a process launched directly by `launchd` doesn't inherit the Full
Disk Access that Terminal.app has. The first attempt (pointed straight at
the `~/Documents/...​/.venv`) crashed immediately with
`PermissionError: Operation not permitted` reading `pyvenv.cfg`. Installing
a real wheel into a venv under `~/.file-watch` (not TCC-protected) sidesteps
the issue entirely — no System Settings changes needed.

To deploy a code change to the running service:

```bash
cd ~/Documents/AI_FileWatch/file_watch
rm -rf build dist src/file_watch.egg-info
python3 -m build --wheel
~/.file-watch/venv/bin/pip install --force-reinstall --no-deps dist/file_watch-*.whl
launchctl kickstart -k gui/$(id -u)/com.lukehumbert.file-watch
```

Useful commands:

```bash
launchctl print gui/$(id -u)/com.lukehumbert.file-watch   # status, pid, last exit code
launchctl bootout gui/$(id -u)/com.lukehumbert.file-watch  # stop and unload
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.lukehumbert.file-watch.plist  # (re)load
```

Logs: `~/.file-watch/file_watch.log` (app-level: every proposed/committed
move) and `~/.file-watch/launchd.std{out,err}.log` (process-level: crashes,
Python errors before logging is even set up).

## Testing strategy

- **Scratch fixtures** — a disposable directory tree rebuilt per test run
  (`tests/conftest.py`).
- **Reversibility invariant** — for every executed move, applying the undo
  journal must restore the original tree exactly (`tests/test_reversibility.py`).
- **Per-type analyzer fixtures** — real PDF (via `reportlab`, dev-only), zip,
  text, and a deliberately-undecodable image to exercise the graceful OCR
  fallback (`tests/test_analyzer.py`).
- **Golden routing cases** — one per default category, asserting the exact
  destination path (`tests/test_rules.py`).
- **Idempotency** — duplicate proposals for the same pending src/dest collapse
  into one journal entry; a watcher debounce drops near-duplicate OS events
  before they even reach the queue (`tests/test_executor.py`, `tests/test_watcher.py`).
- **Collision safety** — committing into an occupied destination auto-suffixes
  rather than overwriting, and the journal reflects the actual path used so
  undo still reverses correctly (`tests/test_executor.py`).
- **Classifier / embeddings / vision** — `requests.post` is mocked (no live
  Ollama needed to run the suite): success, connection-refused, unrecognized
  response, and malformed JSON all degrade to `None` rather than raising
  (`tests/test_classifier.py`, `tests/test_embeddings.py`, `tests/test_vision.py`).
- **Search** — a deterministic bag-of-words fake embedder verifies ranking,
  upsert-not-duplicate, and per-model scoping without depending on a real
  model's output (`tests/test_search_index.py`).
- **Path safety** — every listed attack/edge case gets its own test: traversal,
  absolute paths, Windows paths/drive letters/UNC, reserved device names,
  duplicate separators, empty/blank input, non-string input, env-var and
  `~` expansion, invalid characters, excessive depth/length, and Unicode
  folder names (which must be *accepted*) (`tests/test_path_safety.py`).
- **Learning loop** — accept / override (with relative-subfolder extraction) /
  decline a hierarchical AI subfolder suggestion, a learned subfolder
  short-circuits both the classifier and the confirmation prompt on the
  next matching (category, extension) file, collision handling and undo
  both still work for nested subfolder destinations, dry-run previews a
  nested move without touching disk, non-interactive mode never blocks,
  the confidence-threshold auto-accept strategy applies above threshold /
  declines below it (with no learning recorded for a plain accept, same as
  a human accepting a prompt), and OS metadata files never reach the
  classifier at all (`tests/test_pipeline.py`, `tests/test_memory.py`).
- **Maintenance** — duplicate grouping, stale-file detection, and the storage
  breakdown (`tests/test_maintenance.py`).
- **Config** — TOML parsing, path expansion (`~`), and rule-override parsing
  (`tests/test_config.py`).

Every module above was also verified with a **live run** against this
machine's actual Ollama instance and real files (not just mocks) at least
once during development — including the background service itself, end to
end, catching both the collision bug and the headless-hang bug that unit
tests alone hadn't surfaced.

## Architectural decisions

- **Store format:** SQLite (`data/file_watch.db`) remains the durable
  source of truth for everything, including (M5) the embedding vectors
  themselves. Semantic search is served by `hnswlib` (a real ANN index,
  sub-linear search) rather than a brute-force scan, persisted to a
  file next to the database and rebuilt from SQLite automatically if
  that file is ever missing — see `search_index.py`. (An earlier attempt
  targeted `sqlite-vec` to keep literally everything in one file; that's
  off the table on this machine specifically because its Python build has
  SQLite extension loading disabled entirely, not something this project
  controls.)
- **AI never chooses top-level categories:** the Rule Engine's category
  decision is final; the AI Classifier's role is scoped to suggesting an
  optional subfolder within it, and even that suggestion is untrusted
  until `path_safety.validate_relative_subfolder()` clears it. See
  "Hierarchical AI classification" above.
- **Commit model:** the Executor records an *intended* move first; a
  separate `commit()` step performs it. Dry-run and approval mode are the
  default path, not a bolted-on flag.
- **Idempotency:** re-running the same decision is a no-op — enforced at two
  layers: the watcher debounces near-duplicate OS events per path, and
  `Executor.propose()` reuses an existing *pending* entry for the same
  src/dest pair rather than journaling a duplicate. A live test run
  surfaced this as a real bug (dry-run mode let a duplicate `created`+
  `modified` event pair double-journal the same move) before it was fixed.
- **Never overwrite silently:** `Executor.commit()` auto-suffixes
  (`file (1).pdf`) rather than clobbering an existing file at the
  destination, and updates the journal row to the resolved path so `undo`
  still reverses correctly.
- **Destructive actions stay proposals, not deletes:** M6's duplicate
  consolidation and archival move files into `Duplicates/`/`Archive/`
  through the ordinary Executor journal. Nothing in this project ever
  permanently deletes a file.
- **Retention has a cost, by design:** `file-watch prune` deletes resolved
  (committed/undone) journal rows older than a cutoff to bound database
  growth — which means those specific old actions can no longer be undone.
  The default (90 days) is deliberately conservative; pending entries are
  never touched regardless of age.
