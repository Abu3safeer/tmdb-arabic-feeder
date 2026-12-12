"""Metadata sources. Every source returns normalized episodes for one series:

  {"season_number", "episode_number", "episode_label", "season_title",
   "title", "description", "air_date" (YYYY-MM-DD), "is_special"}

Add a new platform by writing sources/<name>.py with a class exposing  episodes(series_id) -> (list, origin)
and registering it in SOURCES below.
"""
from .crunchyroll import CrunchyrollSource
from .netflix import NetflixSource

SOURCES = {"crunchyroll": CrunchyrollSource, "netflix": NetflixSource}
