"""Collapses specific genres (e.g. "symphonic black metal") onto your own short list.

The rules live in Settings -> Genres (stored in /config/genres.yml); this script only applies them.
Edit this file if you want different behaviour - for example, always add "Soundtrack" to anything
whose title contains "OST".
"""
from orchenizer import genres

NAME = "Genre downsampler"
DESCRIPTION = "Maps MusicBrainz genres onto your own genre list (rules: Settings -> Genres)."
# This script owns the Genres tab in Settings: it is shown only while the script is enabled.
SETTINGS_TAB = {"label": "Genres", "page": "genres"}


def on_process(album, ctx):
    rules = ctx.genre_rules()
    candidates = [(name, int(weight)) for name, weight in album.get("genre_candidates", [])]
    album["genres"] = genres.downsample(candidates, rules)
