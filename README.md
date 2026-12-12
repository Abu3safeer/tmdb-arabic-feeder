# tmdb-arabic-feeder

Feeds **Arabic (ar-SA) episode titles and overviews** into TMDB from official sources
(Crunchyroll now, Netflix next). Separate from the rusumi site.

## How it works: map first, then fill
1. `build_plan.py` compares the Crunchyroll episode list with TMDB (air date ±2 days + English title
   similarity + episode number) and writes a verified map `plans/<show>.json`:
   `entries` (verified: tmdb_tv, season, episode, cr_episode_id, cr_label, ar_name, ar_overview,
   match_method, canon), `needs_review` and `unmatched` (never executed, never guessed).
2. `run_plan.py` executes **only** `entries`, to exactly the TMDB season/episode in the map.
   Existing Arabic text is never overwritten, locked fields are skipped, OVA/specials are skipped,
   only the title and overview are written, and the run waits 3 s after each finished save.
   It stops cleanly on HTTP 429, a lost login or 3 failures in a row.
3. `state/` is committed back to `main` during and after every run.

## Files
- `sources/crunchyroll.py`, `sources/netflix.py` (phase 2 stub): one interface, `episodes(series_id)`
- `core/`: `tmdb_api.py` (read API), `tmdb_web.py` (login + edit form), `matching.py`, `planner.py`, `engine.py`, `textclean.py`, `state.py`, `gitsync.py`
- `state/synced.json`: episodes already done · `state/missing_show_titles.json`: shows whose main
  Arabic title/overview is missing on TMDB (fill by hand) · `state/show_map.json`: Crunchyroll→TMDB show matches
- `data/cr_series_catalog.json`: Crunchyroll catalog · `data/show_overrides.json`: manual {cr_id: tmdb_id}

## Workflows (Actions → Run workflow)
- **Run verified plan** (`run_plan.yml`): runs one or more plan files
- **Backfill one show** (`backfill_show.yml`): builds the plan, then runs it
- **Catalog backfill** (`catalog_backfill.yml`): plans the next N catalog shows, then runs them

Secrets: `TMDB_USERNAME`, `TMDB_PASSWORD`, `TMDB_API_KEY`.

## Whole Crunchyroll catalog (map first, then queue)
- `build_all_crunchyroll_plans.py` (run locally, read-only): maps every Arabic Crunchyroll series to TMDB and writes `plans/crunchyroll/<slug>.json` (only shows with >= 1 verified missing episode) + `plans/crunchyroll_index.json` (most popular first). Uncertain shows -> `state/unmatched_shows.json` (fix with `data/show_overrides.json`), shows without a main Arabic title -> `state/missing_show_titles.json`, progress -> `state/plan_build_progress.json`.
- **Crunchyroll queue** (`run_crunchyroll_queue.yml`): `run_queue.py` fills the index in order (3 s after each save), commits `state/` every 50 saves, and starts the next run itself while episodes remain (no chaining after HTTP 429, a login failure, 3 errors in a row or a run with no progress).

## Netflix (separate source, runs in parallel with Crunchyroll)

Arabic episode titles/synopses come from Netflix's public no-login web GraphQL (`sources/netflix.py`,
method from the "Netflix Episode title and description Extractor" userscript).

1. `python build_netflix_catalog.py` – every Netflix TV series reachable without login (Netflix sitemap +
   public genre pages + Wikidata Netflix IDs, each verified with GraphQL) -> `state/netflix_catalog.json`.
2. `python build_netflix_plans.py` – matches each series to TMDB (Wikidata link or English name, verified
   with episode structure / English episode titles), checks live TMDB `ar-SA` data and writes
   `plans/netflix/*.json` + `plans/netflix_index.json` (most popular first), `state/netflix_unmatched.json`,
   `state/netflix_missing_show_titles.json`. **Crunchyroll priority:** a TMDB show with a Crunchyroll plan,
   and any episode in `state/synced.json`, is never planned or written by Netflix.
3. Actions → **Netflix queue** (`run_netflix_queue.yml`, concurrency group `tmdb-writer-netflix`) runs
   `run_netflix_queue.py`; it writes and commits only `state/netflix_synced.json`,
   `state/netflix_queue_status.json` and `docs/netflix_data.json` (`core/gitsync.py paths=`, 5 push retries
   with `pull --rebase --autostash`). The Crunchyroll queue (`tmdb-writer`) never stages Netflix files, so
   both run at the same time.

Dashboard: `docs/netflix.html` (data `docs/netflix_data.json`, built by `build_netflix_dashboard_data.py`),
with tabs at the top of both pages to switch between كرانشي رول and نتفلكس.
