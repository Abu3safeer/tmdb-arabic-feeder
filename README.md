# tmdb-arabic-feeder

Feeds TMDB with the titles and overviews that Crunchyroll and Netflix themselves publish, in **every
language they provide**. It started with Arabic; the sections after the next one describe those tools.

## All languages (runs by itself)

`all_languages.yml` → `run_all_languages.py`. For every show of both catalogs:

1. **Read** the show and its episodes in every candidate locale (`core/langs.py`), straight from the source.
   Both sources silently answer in another language when they have no text, so a language only counts when
   its overviews differ from English, from the source's default answer and from every other language, and a
   local language detector agrees. Text equal to the English title, "Episode 5"-style titles and cut-off text
   are left out. A language with translated titles but no overviews counts too, when most of its titles are no
   other language's and they read as that language. **Nothing is ever translated**; a language without source text stays empty.
2. **Match** episodes to TMDB with the same verified rules as below (air date, number, English title).
3. **Compare** with TMDB's live translations and keep only fields that are completely empty.
4. **Save** through the edit form. The live form is read right before each save, so text that someone added
   meanwhile is never overwritten (the API alone is not enough: it can be ~8 hours behind). Each save is read back. Locked fields are skipped.

Every third show of a run is a Netflix one, because most languages exist only there. When both sources have the
same show, Crunchyroll goes first and Netflix then fills what is still empty. Arabic show-level text is
excluded in `config/all_languages.json` because it is written separately.

Netflix does not show every title and season to every GitHub runner. Such a show gets the status `not_here` and is
never filled from a part of its seasons. `python read_netflix_text.py --loop`, run on a computer where Netflix answers
completely, reads those shows ahead (a small window at a time) into the branch `netflix-text`, and removes them when
they are finished. Without it the feeder still works: other runners try these shows again later.

**Watcher-Data** (branch `watcher-text`). `redwolf966/Watcher-Data` publishes the raw titles and descriptions of Shahid,
StarzPlay, TOD, Prime Video and Netflix. `build_watcher_text.py` prepares them, so a worker only downloads one small file
per show; it runs at the start of a run when a new version was published (rules: `core/watcher.py`).
- *Cleaned*: "Episode 3", "الحلقة 3", "Show S1 | E1", dates and numbers are not titles; "watch ..." lines, a description equal to
  the title or to the show's, and one synopsis used for several episodes are not descriptions; text in another script is not a translation.
- *Same show*: the title must fit and the year, cast, director, episode titles, dates or description must confirm it. Two equal candidates: neither.
- *Same numbering*: a season is used as it is only when its episode numbers are exactly TMDB's 1..N. The worker checks the count again before it writes.
- *Other numbering*: text always goes to TMDB's own season and episode number. From a season numbered differently an episode is used only when it is
  proven to be one TMDB episode: by its title or synopsis, by an Episode Group on TMDB cut exactly like the platform, by number and air date, by the same
  total with other season borders, by nearly all other seasons being equal, or by lengths that fit in one place only. Titles that disagree or lengths that
  do not fit reject it. The worker checks that each of these episodes still has the date and name it was matched with; the season may have grown.
- *On hold*: everything else stays in `pending_mismatches.json` and is **never written**. Arabic platforms often cut one long episode into two or three;
  those parts have no episode on TMDB. `partly_mapped` seasons list only what is left of them.
- Several platforms with the same show become one entry; each field comes from the first that has it. Crunchyroll still goes first.
- Netflix series the feeder already reads itself stay with that reader (more languages). Verified ones it did not know are added (`new_netflix.json`).
- Only series: the feeder writes shows and episodes, not films.

**Unattended operation**
- Up to 16 workers for 55 minutes, then the run merges the results and starts the next one.
- The half-hourly schedule restarts it after a failure or a run without progress.
- Every visit compares source and TMDB again, so a stopped run resumes without duplicates or losses.
- New episodes on Crunchyroll are picked up at the next run; airing shows are rechecked every 3 days, others every
  45 (this also finds newly added languages); failures after 5 days, unmatched shows after 21.
  New Crunchyroll series are added daily, new Netflix series weekly (`netflix_catalog.yml`).
- When TMDB answers 429 with a waiting time, **all** workers stop and nothing starts before that time is over.
- State is on the branch `multilang-state` (one commit, replaced each run). Statistics: `docs/languages.html`.

To stop it: disable the workflow in the Actions tab. To look at one show without writing:
`python run_all_languages.py look --only netflix:81087762`.
A show without a confirmed match can be mapped by hand in `data/show_overrides.json` (Crunchyroll).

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
