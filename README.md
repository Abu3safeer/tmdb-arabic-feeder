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
