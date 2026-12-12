"""Netflix source (phase 2 placeholder).

Planned: read Arabic episode titles/synopses for a Netflix title id (ar locale) and return them in the
same normalized shape as sources/crunchyroll.py, so run_show.py / run_catalog.py work unchanged:

  {"season_number", "episode_number", "episode_label", "season_title",
   "title", "description", "air_date", "is_special"}

Netflix exposes no public metadata API; the implementation will read the public title page
(https://www.netflix.com/sa/title/<id>) with Arabic locale. Data catalog: data/netflix_catalog.json.
"""


class NetflixSource:
    name = "netflix"

    def __init__(self, locale="ar-SA", cache_dir=None):
        self.locale = locale
        self.cache_dir = cache_dir

    def episodes(self, series_id):
        raise NotImplementedError("Netflix source is planned for phase 2")
