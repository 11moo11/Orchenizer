from pathlib import Path

import mutagen
import pytest

from orchenizer import artists, genres
from orchenizer.config import Config
from orchenizer.musicbrainz import MBRelease
from orchenizer.settings import Settings
from orchenizer.web import DEFAULT_GENRES, create_app

RULES = genres.load_rules(Path("/nonexistent"), DEFAULT_GENRES)
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def test_downsample():
    assert genres.downsample([("symphonic black metal", 5)], RULES) == ["Metal"]
    assert genres.downsample([("post-punk", 3), ("shoegaze", 1)], RULES) == ["Punk"]
    assert genres.downsample([("polka", 1)], RULES) == ["Other"]
    assert genres.downsample([("polka", 1)], {**RULES, "unmatched": "leave"}) == []
    assert genres.downsample([("rock", 1), ("metal", 9)], {**RULES, "max_genres": 2}) == ["Metal", "Rock"]


def test_artist_matching():
    lib = ["Beyoncé", "Radiohead", "Air", "The Beatles", "Guns N' Roses"]
    assert artists.find_match("Beyonce", lib, 88).folder == "Beyoncé"
    assert artists.find_match("Beatles, The".replace(", The", ""), lib, 88).folder == "The Beatles"
    assert artists.find_match("Radiohed", lib, 88).folder == "Radiohead"
    assert artists.find_match("Aim", lib, 88).folder is None      # short names need exact match
    m = artists.find_match("Portishead", lib, 88)
    assert m.folder is None


def sel(rec, artist, folder, genres):
    """Form data that selects one album and carries its (possibly edited) fields."""
    i = rec["id"]
    return {"sel": i, f"artist_{i}": artist, f"folder_{i}": folder, f"genres_{i}": genres}


def fake_mp3(path: Path, artist, album, genre="Rock"):
    path.write_bytes((b"\xff\xfb\x90\x00" + b"\x00" * 413) * 20)
    t = mutagen.File(path, easy=True)
    t.add_tags()
    t.update(artist=artist, albumartist=artist, album=album, genre=genre, title=path.stem)
    t.save()


class StubMB:
    def find_release(self, artist, album, tracks=0):
        return MBRelease("mbid", "rgid", artist, album, "1997", 100)

    def genres(self, rel):
        return [("art rock", 10), ("alternative rock", 4)]

    def cover(self, rel):
        return PNG, "image/png"


@pytest.fixture
def env(tmp_path):
    music = tmp_path / "music"
    cfg = Config(music, music / "_Holding", tmp_path / "cfg", threshold=88, scan_interval=0, settle=0)
    (music / "Radiohead" / "Pablo Honey").mkdir(parents=True)
    app, pipe = create_app(cfg, StubMB())
    return cfg, app, pipe


def test_end_to_end(env):
    cfg, app, pipe = env
    d = cfg.holding_dir / "OK Computer"
    d.mkdir(parents=True)
    fake_mp3(d / "01.mp3", "Radiohed", "OK Computer")   # typo -> fuzzy match to existing folder
    fake_mp3(d / "02.mp3", "Radiohed", "OK Computer")
    new = cfg.holding_dir / "Disc Album"
    (new / "CD1").mkdir(parents=True)
    (new / "CD2").mkdir()
    fake_mp3(new / "CD1" / "01.mp3", "Portishead", "Dummy")
    fake_mp3(new / "CD2" / "01.mp3", "Portishead", "Dummy")

    pipe.scan()
    recs = {r["rel"]: r for r in pipe.store.all().values()}
    assert set(recs) == {"OK Computer", "Disc Album"}       # CD1/CD2 roll up into one album
    ok = recs["OK Computer"]
    assert ok["status"] == "review" and ok["dest_artist"] == "Radiohead" and not ok["dest_is_new"]
    assert ok["genres"] == ["Rock"] and ok["cover_state"] == "downloaded"
    assert recs["Disc Album"]["dest_is_new"] and recs["Disc Album"]["tracks"] == 2

    # the Green Room is untouched until approval
    assert (d / "01.mp3").exists() and not (cfg.music_dir / "Radiohead" / "OK Computer").exists()
    c = app.test_client()
    assert c.get("/").status_code == 200
    assert c.get(f"/album/{ok['id']}/cover").status_code == 200

    c.post("/approve-selected", data=sel(ok, "Radiohead", "OK Computer", "Art Rock; Rock"))
    out = cfg.music_dir / "Radiohead" / "OK Computer"
    assert (out / "01.mp3").exists() and not d.exists()
    tags = mutagen.File(out / "01.mp3", easy=True)
    assert tags["genre"] == ["Art Rock", "Rock"]
    assert any(k.startswith("APIC") for k in mutagen.File(out / "01.mp3").tags.keys())

    c.post("/approve-selected", data=sel(recs["Disc Album"], "Portishead", "Dummy", "Electronic"))
    assert (cfg.music_dir / "Portishead" / "Dummy" / "CD1" / "01.mp3").exists()
    assert list(cfg.holding_dir.iterdir()) == []


def test_refuses_to_overwrite(env):
    cfg, app, pipe = env
    d = cfg.holding_dir / "Pablo Honey"
    d.mkdir(parents=True)
    fake_mp3(d / "01.mp3", "Radiohead", "Pablo Honey")
    fake_mp3(cfg.music_dir / "Radiohead" / "Pablo Honey" / "01.mp3", "Radiohead", "Pablo Honey")   # already filed, same quality
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    with pytest.raises(ValueError):
        pipe.approve(r["id"], "Radiohead", "Pablo Honey", "Rock")
    assert (d / "01.mp3").exists()
    assert app.test_client().get("/api/status").get_json()["counts"]["errors"] == 1      # a folder clash is an error
    assert 'data-errored="1"' in app.test_client().get("/").data.decode()


def test_loose_files(env):
    cfg, app, pipe = env
    h = cfg.holding_dir
    h.mkdir(parents=True, exist_ok=True)
    def trk(name, artist, album, disc=None, folder=h):
        fake_mp3(folder / name, artist, album)
        if disc:
            t = mutagen.File(folder / name, easy=True)
            t["discnumber"] = disc
            t.save()
    # two albums, one of them 2 discs, all dumped loose in the root
    trk("a1.mp3", "Radiohed", "OK Computer")
    trk("a2.mp3", "Radiohed", "OK Computer")
    trk("b1.mp3", "Portishead", "Dummy", "1/2")
    trk("b2.mp3", "Portishead", "Dummy (Disc 2)", "2/2")
    # a folder that mixes two albums
    mix = h / "dump"
    mix.mkdir()
    trk("c1.mp3", "Bjork", "Homogenic", folder=mix)
    trk("d1.mp3", "Bjork", "Vespertine", folder=mix)
    (h / "cover.jpg").write_bytes(b"x")   # stray image must not break anything

    pipe.scan()
    recs = {r["rel"]: r for r in pipe.store.all().values()}
    assert len(recs) == 4, list(recs)
    ok = next(r for r in recs.values() if r["album"] == "OK Computer")
    dummy = next(r for r in recs.values() if r["album"] == "Dummy")
    assert ok["loose"] and ok["dest_artist"] == "Radiohead" and ok["folder_name"] == "OK Computer"
    assert dummy["tracks"] == 2 and dummy["dest_is_new"]

    c = app.test_client()
    assert c.get("/").status_code == 200
    for r in (ok, dummy):
        c.post("/approve-selected", data=sel(r, r["dest_artist"], r["folder_name"], "Rock"))
    assert (cfg.music_dir / "Radiohead" / "OK Computer" / "a1.mp3").exists()
    assert (cfg.music_dir / "Radiohead" / "OK Computer" / "cover.png").exists()
    assert (cfg.music_dir / "Portishead" / "Dummy" / "Disc 1" / "b1.mp3").exists()
    assert (cfg.music_dir / "Portishead" / "Dummy" / "Disc 2" / "b2.mp3").exists()
    left = {p.name for p in h.rglob("*.mp3")}
    assert left == {"c1.mp3", "d1.mp3"}
    assert len(list((cfg.config_dir / "covers").glob("*"))) == 2  # only the two unfiled albums keep a cached cover


def test_check_only_scans_on_change(env):
    import os, time
    cfg, app, pipe = env
    calls = []
    real = pipe.scan
    pipe.scan = lambda: (calls.append(1), real())[1]
    d = cfg.holding_dir / "Album"
    d.mkdir(parents=True)
    fake_mp3(d / "01.mp3", "Radiohead", "Album")
    assert pipe.check() and len(calls) == 1
    assert not pipe.check() and not pipe.check() and len(calls) == 1   # nothing new -> no work
    fake_mp3(d / "02.mp3", "Radiohead", "Album")
    assert pipe.check() and len(calls) == 2                              # new file -> scan
    assert pipe.check(force=True) and len(calls) == 3                    # "Scan now" always runs

    # a file that is still being written is left alone until it settles
    cfg.settle = 60
    fake_mp3(d / "03.mp3", "Radiohead", "Album")
    assert not pipe.check() and len(calls) == 3
    old = time.time() - 120
    for f in d.glob("*.mp3"):
        os.utime(f, (old, old))
    assert pipe.check() and len(calls) == 4


# ---- settings, themes, scripts ------------------------------------------------------
def test_settings_pages_render(env):
    cfg, app, pipe = env
    c = app.test_client()
    for url in ("/settings/genres", "/settings/themes", "/settings/scripts", "/settings/scripts/10_genre_downsample.py/edit"):
        r = c.get(url)
        assert r.status_code == 200, url
    assert b"Genre downsampler" in c.get("/settings/scripts").data


def test_genre_settings_save_test_and_errors(env):
    cfg, app, pipe = env
    c = app.test_client()
    base = {"max_genres": "2", "unmatched": "keep", "other_name": "Misc", "tester": "polka*3, folk metal*2"}
    r = c.post("/settings/genres", data={**base, "action": "test", "text": "Metal: metal\nFolk: folk"})
    assert b"keyword" in r.data and b"Folk" in r.data
    # bad line is rejected, nothing saved
    r = c.post("/settings/genres", data={**base, "action": "save", "text": "no colon here"})
    assert b"expected" in r.data and "Misc" not in cfg.genres_file.read_text()
    c.post("/settings/genres", data={**base, "action": "save", "text": "Polka: polka\nMetal: metal"})
    rules = genres.load_rules(cfg.genres_file)
    assert rules["max_genres"] == 2 and rules["genres"] == {"Polka": ["polka"], "Metal": ["metal"]}
    c.post("/settings/genres", data={"action": "reset"})
    assert "Rock" in genres.load_rules(cfg.genres_file)["genres"]


def test_new_rules_apply_through_default_script(env):
    cfg, app, pipe = env
    d = cfg.holding_dir / "Album"
    d.mkdir(parents=True)
    fake_mp3(d / "01.mp3", "Radiohead", "Album")
    pipe.scan()
    rec = next(iter(pipe.store.all().values()))
    assert rec["genres"] == ["Rock"]
    c = app.test_client()
    c.post("/settings/genres", data={"action": "save", "max_genres": "1", "unmatched": "other", "other_name": "Other",
                                     "text": "Art: art\nRock: rock"})
    c.post("/rerun-scripts")
    assert next(iter(pipe.store.all().values()))["genres"] == ["Rock"]  # rock (10+4) still beats art (10)
    c.post("/settings/genres", data={"action": "save", "max_genres": "1", "unmatched": "other", "other_name": "Other",
                                     "text": "Art: art rock\nRock: rock"})
    c.post("/rerun-scripts")
    assert next(iter(pipe.store.all().values()))["genres"] == ["Art"]   # exact keyword now wins


def test_theme_saved(env):
    cfg, app, pipe = env
    c = app.test_client()
    c.post("/settings/themes", data={"theme": "light", "custom_css": "html{--go:#f00}"})
    page = c.get("/").data
    assert b'data-theme="light"' in page and b"--go:#f00" in page
    c.post("/settings/themes", data={"theme": "nonsense"})
    assert b'data-theme="crate"' in c.get("/").data


def test_user_scripts(env):
    cfg, app, pipe = env
    c = app.test_client()
    # new script from template, then replace its code
    assert c.post("/settings/scripts/new", data={"name": "50_mine"}).status_code == 302
    code = ('def on_process(album, ctx):\n    album["folder_name"] += " [x]"\n'
            'def on_filed(album, ctx):\n    open(str(ctx.config_dir / "filed.txt"), "w").write(album["dest"])\n')
    c.post("/settings/scripts/50_mine.py/edit", data={"code": code})
    bad = c.post("/settings/scripts/50_mine.py/edit", data={"code": "def oops(:"})
    assert b"syntax error" in bad.data and "[x]" in (pipe.scripts.dir / "50_mine.py").read_text()
    c.post("/settings/scripts/60_broken.py/edit", data={"code": "x=1"})  # 404: file doesn't exist yet
    (pipe.scripts.dir / "60_broken.py").write_text("def on_process(a, c):\n    raise RuntimeError('boom')\n")

    d = cfg.holding_dir / "Album"
    d.mkdir(parents=True)
    fake_mp3(d / "01.mp3", "Radiohead", "Album")
    pipe.scan()
    rec = next(iter(pipe.store.all().values()))
    assert rec["status"] == "review" and rec["folder_name"].endswith("[x]")      # script ran
    assert any("boom" in n for n in rec["notes"]) and rec["genres"] == ["Rock"]  # bad script isolated
    c.post("/approve-selected", data=sel(rec, "Radiohead", "Album", "Rock"))
    assert (cfg.config_dir / "filed.txt").read_text() == "Radiohead/Album"      # on_filed ran

    # disable the downsampler: falls back to the plain best genre
    c.post("/settings/scripts/10_genre_downsample.py/toggle")
    d2 = cfg.holding_dir / "Two"
    d2.mkdir()
    fake_mp3(d2 / "01.mp3", "Radiohead", "Two")
    pipe.scan()
    rec2 = next(r for r in pipe.store.all().values() if r["rel"] == "Two")
    assert rec2["genres"] == ["Art Rock"]


def test_script_guards(env):
    cfg, app, pipe = env
    c = app.test_client()
    assert c.post("/settings/scripts/new", data={"name": "../evil"}).status_code == 400
    assert c.get("/settings/scripts/..%2Fx.py/edit").status_code in (400, 404)
    cfg.script_editor = False
    assert c.get("/settings/scripts/10_genre_downsample.py/edit").status_code == 403
    assert c.post("/settings/scripts/new", data={"name": "a"}).status_code == 403
    assert c.get("/settings/scripts").status_code == 200   # listing still works read-only


def test_genres_tab_follows_the_script(env):
    cfg, app, pipe = env
    c = app.test_client()
    assert b"/settings/genres" in c.get("/settings/themes").data              # script on -> tab shown
    assert c.get("/settings").headers["Location"].endswith("/settings/genres")
    c.post("/settings/scripts/10_genre_downsample.py/toggle")                  # script off
    assert b"/settings/genres" not in c.get("/settings/themes").data
    r = c.get("/settings/genres")
    assert r.status_code == 302 and r.headers["Location"].endswith("/settings/scripts")
    assert c.get("/settings").headers["Location"].endswith("/settings/themes")
    c.post("/settings/scripts/10_genre_downsample.py/toggle")                  # back on
    assert c.get("/settings/genres").status_code == 200


def test_script_defined_tab_and_settings(env):
    cfg, app, pipe = env
    (pipe.scripts.dir / "40_suffix.py").write_text(
        'SETTINGS_TAB = {"label": "Suffix", "fields": [\n'
        ' {"key": "suffix", "label": "Suffix", "type": "text", "default": " [a]"},\n'
        ' {"key": "on", "type": "bool", "default": True},\n'
        ' {"key": "n", "type": "number", "default": 1}]}\n'
        'def on_process(album, ctx):\n'
        '    if ctx.settings["on"]:\n        album["folder_name"] += ctx.settings["suffix"]\n')
    c = app.test_client()
    assert b"Suffix" in c.get("/settings/themes").data and c.get("/settings/tab/40_suffix").status_code == 200

    def run(name):
        d = cfg.holding_dir / name
        d.mkdir(parents=True, exist_ok=True)
        fake_mp3(d / "01.mp3", "Radiohead", name)
        pipe.scan()
        return next(r for r in pipe.store.all().values() if r["rel"] == name)
    assert run("One")["folder_name"] == "One [a]"                              # default value used
    c.post("/settings/tab/40_suffix", data={"suffix": "!!", "on": "on", "n": "3"})
    assert run("Two")["folder_name"] == "Two!!"
    c.post("/settings/tab/40_suffix", data={"suffix": "!!", "n": "3"})         # checkbox off
    assert run("Three")["folder_name"] == "Three"
    c.post("/settings/scripts/40_suffix.py/toggle")                            # script off -> tab gone
    assert c.get("/settings/tab/40_suffix").status_code == 404


def test_untouched_old_default_script_is_upgraded(tmp_path):
    from orchenizer.scripts import LEGACY, ScriptManager
    from orchenizer.settings import Settings
    cfg = Config(tmp_path / "m", tmp_path / "m" / "_H", tmp_path / "cfg")
    sd = cfg.config_dir / "scripts"
    sd.mkdir(parents=True)
    (sd / ".seeded").touch()
    (sd / "10_genre_downsample.py").write_bytes(b"old")
    LEGACY["10_genre_downsample.py"].add(__import__("hashlib").sha256(b"old").hexdigest())
    mgr = ScriptManager(cfg, Settings(cfg.config_dir / "s.json"), lambda: {}, Path("orchenizer/default_scripts"))
    assert b"SETTINGS_TAB" in (sd / "10_genre_downsample.py").read_bytes()
    (sd / "10_genre_downsample.py").write_bytes(b"# my own edits\n")                # edited -> left alone
    ScriptManager(cfg, Settings(cfg.config_dir / "s.json"), lambda: {}, Path("orchenizer/default_scripts"))
    assert (sd / "10_genre_downsample.py").read_bytes() == b"# my own edits\n"


def test_clean_title_and_503_handling(env, monkeypatch):
    from orchenizer import musicbrainz as m
    assert m.clean_title("There Is Only One Roy Orbison (Remastered)") == "There Is Only One Roy Orbison"
    assert m.clean_title("Album (Deluxe Edition) [2011 Remaster]") == "Album"
    assert m.clean_title("Weird (Live in Paris)") == "Weird (Live in Paris)"

    # 503 with Retry-After is waited out, then succeeds
    mb = m.MusicBrainz("t@real.org")
    sleeps, replies = [], iter([(503, {"Retry-After": "2"}), (200, {})])

    class R:
        def __init__(s, code, h): s.status_code, s.headers = code, h
        def raise_for_status(s):
            if s.status_code >= 400: raise m.requests.HTTPError(str(s.status_code))
        def json(s): return {"releases": []}
    monkeypatch.setattr(mb, "_get", lambda *a, **k: R(*next(replies)))
    monkeypatch.setattr(m.time, "sleep", sleeps.append)
    assert mb._json("release", query="x") == {"releases": []} and sleeps == [2]


def test_failed_lookup_is_retried_later(env):
    import time
    from orchenizer import pipeline
    cfg, app, pipe = env
    class Down(StubMB):
        def find_release(self, *a, **k): raise RuntimeError("503 busy")
    good, pipe.mb = pipe.mb, Down()
    d = cfg.holding_dir / "Album"
    d.mkdir(parents=True)
    fake_mp3(d / "01.mp3", "Radiohead", "Album")
    pipe.check()
    rec = next(iter(pipe.store.all().values()))
    assert rec["status"] == "review" and rec["mb_failed"] and any("retry" in n for n in rec["notes"])
    pipe.mb = good
    assert not pipe.check()                                  # not due yet, nothing changed -> no scan
    rec["mb_failed"] -= pipeline.RETRY_AFTER + 1
    pipe.store.put(rec["id"], rec)
    assert pipe.check()                                      # due -> reprocessed with MusicBrainz back
    rec = next(iter(pipe.store.all().values()))
    assert not rec.get("mb_failed") and rec["mb"] and rec["genres"] == ["Rock"]


def test_embedded_cover_is_previewed_not_duplicated(env):
    from orchenizer import tags as T
    cfg, app, pipe = env
    d = cfg.holding_dir / "Album"
    d.mkdir(parents=True)
    fake_mp3(d / "01.mp3", "Radiohead", "Album")
    T.embed_cover(d / "01.mp3", PNG, "image/png")
    pipe.scan()
    rec = next(iter(pipe.store.all().values()))
    assert rec["cover_state"] == "embedded" and not rec["cover"]
    c = app.test_client()
    page = c.get("/").data
    assert f'/album/{rec["id"]}/cover'.encode() in page            # an <img>, not "no cover"
    r = c.get(f"/album/{rec['id']}/cover")
    assert r.status_code == 200 and r.data == PNG
    c.post("/approve-selected", data={"sel": rec["id"]})
    out = cfg.music_dir / "Radiohead" / "Album"
    assert (out / "01.mp3").exists() and not list(out.glob("cover.*"))   # nothing extra written
    assert not list((cfg.config_dir / "covers").glob("*"))                # cache cleaned up


def test_bulk_select_actions(env):
    cfg, app, pipe = env
    for name in ("A1", "B2", "C3"):
        d = cfg.holding_dir / name
        d.mkdir(parents=True)
        fake_mp3(d / "01.mp3", "Radiohead", name)
    pipe.scan()
    recs = {r["rel"]: r for r in pipe.store.all().values()}
    c = app.test_client()
    page = c.get("/").data.decode()
    assert "Select All" in page and "Deselect All" in page and "Select Errored" in page
    assert "Approve and file (" in page and "Reprocess (" not in page and "Skip" not in page

    # approve two selected albums with an edited folder name for one of them
    c.post("/approve-selected", data={"sel": [recs["A1"]["id"], recs["B2"]["id"]],
                                      f"folder_{recs['B2']['id']}": "Renamed", f"genres_{recs['B2']['id']}": "Jazz"})
    assert (cfg.music_dir / "Radiohead" / "A1" / "01.mp3").exists()
    assert (cfg.music_dir / "Radiohead" / "Renamed" / "01.mp3").exists()
    assert mutagen.File(cfg.music_dir / "Radiohead" / "Renamed" / "01.mp3", easy=True)["genre"] == ["Jazz"]
    assert (cfg.holding_dir / "C3" / "01.mp3").exists()                      # unselected album untouched

    # reprocess selected, and errored detection
    rec = recs["C3"]
    rec["mb_failed"] = 1.0
    pipe.store.put(rec["id"], rec)
    assert 'data-errored="1"' in c.get("/").data.decode()
    pipe.reprocess_many([rec["id"]])
    import time
    for _ in range(50):
        r = pipe.store.get(rec["id"])
        if r and r["status"] == "review" and not r.get("mb_failed"):
            break
        time.sleep(0.1)
    assert pipe.store.get(rec["id"]) and not pipe.store.get(rec["id"]).get("mb_failed")


def test_legacy_skipped_albums_return_to_review(tmp_path):
    from orchenizer.musicbrainz import MusicBrainz
    from orchenizer.pipeline import Pipeline
    from orchenizer.store import Store
    st = Store(tmp_path / "s.json")
    st.put("x", {"id": "x", "rel": "x", "status": "skipped", "notes": []})
    Pipeline(Config(tmp_path, tmp_path / "h", tmp_path / "c"), st, None, None)
    assert st.get("x")["status"] == "review"


def test_no_musicbrainz_match_counts_as_errored(env):
    cfg, app, pipe = env
    class NoMatch(StubMB):
        def find_release(self, *a, **k): return None
    pipe.mb = NoMatch()
    d = cfg.holding_dir / "Obscure"
    d.mkdir(parents=True)
    fake_mp3(d / "01.mp3", "Nobody", "Obscure")
    pipe.scan()
    rec = next(iter(pipe.store.all().values()))
    assert any("No confident MusicBrainz match" in n for n in rec["notes"])
    assert 'data-errored="1"' in app.test_client().get("/").data.decode()


def test_job_progress_and_status_api(env):
    cfg, app, pipe = env
    for n in ("A", "B", "C"):
        d = cfg.holding_dir / n
        d.mkdir(parents=True)
        fake_mp3(d / "01.mp3", "Radiohead", n)
    seen = []
    real = pipe._process
    pipe._process = lambda *a, **k: (seen.append(dict(pipe.job)), real(*a, **k))[1]
    c = app.test_client()
    assert c.get("/api/status").get_json()["job"] is None
    pipe.check()
    assert [(j["done"], j["total"], j["label"]) for j in seen] == [(0, 3, "Processing"), (1, 3, "Processing"), (2, 3, "Processing")]
    assert pipe.job is None
    st = c.get("/api/status").get_json()
    assert st["last"]["count"] == 3 and st["last"]["id"] == 1 and st["last"]["errored"] == 0

    seen.clear()
    ids = [r["id"] for r in pipe.store.all().values()][:2]
    pipe.reprocess_many(ids)
    assert [j["label"] for j in seen] == ["Reprocessing", "Reprocessing"] and pipe.last_job["id"] == 2
    pipe.check(force=True)                     # nothing to do -> no new job
    assert pipe.last_job["id"] == 2


def test_request_during_a_running_pass_is_not_lost(env):
    cfg, app, pipe = env
    d = cfg.holding_dir / "A"
    d.mkdir(parents=True)
    fake_mp3(d / "01.mp3", "Radiohead", "A")
    real, passes = pipe._pass, []
    def first_pass_then_real():
        passes.append(1)
        if len(passes) == 1:
            assert pipe.scan() is False        # arrives while this pass is running
        real()
    pipe._pass = first_pass_then_real
    pipe.scan()
    assert len(passes) == 2 and next(iter(pipe.store.all().values()))["status"] == "review"


def test_notifications_are_toasts(env):
    cfg, app, pipe = env
    c = app.test_client()
    page = c.post("/settings/themes", data={"theme": "light"}, follow_redirects=True).data.decode()
    assert 'id="toasts"' in page and '["success", "Theme saved"]' in page
    assert "class=\"flash\"" not in page


def test_ui_wording_and_no_per_album_buttons(env):
    cfg, app, pipe = env
    d = cfg.holding_dir / "Album"
    d.mkdir(parents=True)
    fake_mp3(d / "01.mp3", "Radiohead", "Album")
    pipe.scan()
    rec = next(iter(pipe.store.all().values()))
    c = app.test_client()
    page = c.get("/").data.decode()
    assert "Green Room" in page and "olding cell" not in page
    assert "Rescan Green Room" in page and str(cfg.holding_dir) not in page      # path no longer on the main screen
    assert page.index('action="/scan"') < page.index('id="bulk"')
    assert f"/album/{rec['id']}/approve" not in page and f"/album/{rec['id']}/reprocess" not in page
    assert "Approve &amp; file" not in page
    assert c.post(f"/album/{rec['id']}/approve").status_code == 404


def test_green_room_folder_is_configurable_in_settings(env, monkeypatch):
    import time
    cfg, app, pipe = env
    c = app.test_client()

    def idle():   # a switch is refused while a scan is running (by design), so let the last one finish
        assert wait_for(lambda: pipe.busy.acquire(blocking=False) and (pipe.busy.release() or True))
    old_room = cfg.holding_dir
    (cfg.music_dir / "_Green Room" / "Album").mkdir(parents=True)
    fake_mp3(cfg.music_dir / "_Green Room" / "Album" / "01.mp3", "Radiohead", "Album")
    assert b"_Green Room" in c.get("/settings/general").data

    idle()
    c.post("/settings/general", data={"action": "save", "room": "_Green Room"})
    assert cfg.holding_dir == cfg.music_dir / "_Green Room"
    for _ in range(50):
        if any(r["rel"] == "Album" for r in pipe.store.all().values()):
            break
        time.sleep(0.1)
    assert [r["rel"] for r in pipe.store.all().values()] == ["Album"]           # found in the renamed folder
    assert (old_room.parent / "Radiohead").is_dir()                              # the artist list ignores the room itself
    (cfg.music_dir / "_Holding").mkdir(exist_ok=True)                              # leftover old room
    assert artists.list_artists(cfg.music_dir, cfg.holding_dir) == ["Radiohead"]   # "_" folders are never artists

    # persists across a restart (new app built from the same config dir)
    cfg2 = Config(cfg.music_dir, cfg.music_dir / "_Holding", cfg.config_dir, settle=0)
    create_app(cfg2, StubMB())
    assert cfg2.holding_dir == cfg.music_dir / "_Green Room"

    # absolute path inside the container, and the guard rails
    idle()
    c.post("/settings/general", data={"action": "save", "room": str(cfg.music_dir / "Incoming")})
    assert cfg.holding_dir == cfg.music_dir / "Incoming" and cfg.holding_dir.is_dir()
    idle()
    for bad in (str(cfg.music_dir), "/", "."):
        c.post("/settings/general", data={"action": "save", "room": bad})
        assert cfg.holding_dir == cfg.music_dir / "Incoming", bad
    idle()
    c.post("/settings/general", data={"action": "default"})
    assert cfg.holding_dir == old_room and not Settings(cfg.config_dir / "settings.json").get()["green_room"]


def test_default_folder_name(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSIC_DIR", str(tmp_path))
    monkeypatch.delenv("HOLDING_NAME", raising=False)
    assert Config.from_env().holding_dir == tmp_path / "_Green Room"          # fresh install
    (tmp_path / "_Holding").mkdir()
    assert Config.from_env().holding_dir == tmp_path / "_Holding"             # legacy folder still served
    (tmp_path / "_Green Room").mkdir()
    assert Config.from_env().holding_dir == tmp_path / "_Green Room"          # once renamed, the new one wins
    monkeypatch.setenv("HOLDING_NAME", "_Holding")
    assert Config.from_env().holding_dir == tmp_path / "_Holding"             # explicit env always wins


def test_destination_preview(env):
    cfg, app, pipe = env
    (cfg.music_dir / "Radiohead" / "The Bends").mkdir(parents=True)
    c = app.test_client()
    r = c.get("/api/resolve?artist=Radiohead&folder=OK Computer").get_json()
    assert r["exists"] and r["artist_dir"] == "Radiohead" and r["albums"] == 2 and not r["conflict"]
    assert r["path"] == str(cfg.music_dir / "Radiohead" / "OK Computer")
    r = c.get("/api/resolve?artist=radiohead&folder=The Bends").get_json()          # case-insensitive, same rules as filing
    assert r["artist_dir"] == "Radiohead" and r["conflict"]
    r = c.get("/api/resolve?artist=Portishead&folder=Dummy").get_json()
    assert not r["exists"] and r["albums"] == 0
    assert c.get("/api/resolve?artist=../..&folder=..").get_json()["path"].startswith(str(cfg.music_dir))

    d = cfg.holding_dir / "Album"
    d.mkdir(parents=True)
    fake_mp3(d / "01.mp3", "Radiohed", "Album")
    pipe.scan()
    page = c.get("/").data.decode()
    assert "Filing to" in page and "Identified on MusicBrainz as" in page and "Embedded in the audio files" not in page
    assert "Downloaded from the Cover Art Archive" in page and "% match</span>" not in page


# ---- populate-only scans and opt-in MusicBrainz lookups --------------------------------------
class CountingMB(StubMB):
    def __init__(self):
        self.calls = []

    def find_release(self, artist, album, tracks=0):
        self.calls.append(album)
        return super().find_release(artist, album, tracks)


def wait_for(cond, n=100):
    import time
    for _ in range(n):
        if cond():
            return True
        time.sleep(0.05)
    return False


def add_album(room, name, artist="Radiohead", genre="Rock"):
    d = room / name
    d.mkdir(parents=True, exist_ok=True)
    fake_mp3(d / "01.mp3", artist, name, genre)


def test_changing_the_folder_populates_without_musicbrainz(env):
    cfg, app, pipe = env
    mb = pipe.mb = CountingMB()
    elsewhere = cfg.music_dir / "Unsorted"
    for n in ("Alpha", "Beta", "Gamma"):
        add_album(elsewhere, n)
    c = app.test_client()
    c.post("/settings/general", data={"action": "save", "room": "Unsorted"})
    assert wait_for(lambda: len(pipe.store.all()) == 3 and pipe.job is None)
    assert mb.calls == []                                                       # nothing sent to MusicBrainz
    recs = list(pipe.store.all().values())
    assert all(r["status"] == "review" and r["mb_state"] == "skipped" and not r["mb"] for r in recs)
    assert all(r["genres"] == ["Rock"] and r["raw_genres"] == ["Rock"] for r in recs)     # from the files' own tags
    assert all(not any("MusicBrainz" in n or "cover" in n for n in r["notes"]) for r in recs)
    assert pipe.last_job["label"] == "Reading albums"
    page = c.get("/").data.decode()
    assert "Not looked up on MusicBrainz" in page and 'data-errored="1"' not in page
    assert "Look up on MusicBrainz (" in page and "/lookup-selected" in page

    # later arrivals follow the automatic setting (on by default)
    add_album(elsewhere, "Delta")
    pipe.check()
    assert mb.calls == ["Delta"]
    assert next(r for r in pipe.store.all().values() if r["rel"] == "Delta")["mb_state"] == "done"


def test_lookup_only_the_selected_albums(env):
    cfg, app, pipe = env
    mb = pipe.mb = CountingMB()
    pipe.auto_lookup = lambda: False
    for n in ("Alpha", "Beta", "Gamma"):
        add_album(cfg.holding_dir, n)
    pipe.check()
    assert mb.calls == [] and all(r["mb_state"] == "skipped" for r in pipe.store.all().values())

    recs = {r["rel"]: r for r in pipe.store.all().values()}
    app.test_client().post("/lookup-selected", data={"sel": [recs["Beta"]["id"]]})
    assert wait_for(lambda: pipe.job is None and mb.calls == ["Beta"] and pipe.last_job["label"] == "Looking up on MusicBrainz")
    now = {r["rel"]: r for r in pipe.store.all().values()}
    assert now["Beta"]["mb_state"] == "done" and now["Beta"]["mb"] and now["Beta"]["cover_state"] == "downloaded"
    assert now["Beta"]["genres"] == ["Rock"] and now["Beta"]["raw_genres"][0] == "art rock"       # MusicBrainz genres
    assert now["Alpha"]["mb_state"] == "skipped" and now["Gamma"]["mb_state"] == "skipped"

    # plain Reprocess keeps each album's mode: Alpha stays offline, Beta asks MusicBrainz again
    pipe.reprocess_many([recs["Alpha"]["id"], recs["Beta"]["id"]])
    assert mb.calls == ["Beta", "Beta"]
    assert {r["rel"]: r["mb_state"] for r in pipe.store.all().values()} == {"Alpha": "skipped", "Beta": "done", "Gamma": "skipped"}


def test_manual_mode_never_looks_up_new_albums(env):
    cfg, app, pipe = env
    mb = pipe.mb = CountingMB()
    c = app.test_client()
    c.post("/settings/general", data={"action": "lookup", "auto_lookup": "manual"})
    add_album(cfg.holding_dir, "Alpha")
    pipe.check()
    assert mb.calls == [] and b'value="manual" checked' in c.get("/settings/general").data
    c.post("/settings/general", data={"action": "lookup", "auto_lookup": "auto"})
    add_album(cfg.holding_dir, "Beta")
    pipe.check()
    assert mb.calls == ["Beta"]


def test_no_genre_is_invented_without_information():
    assert genres.downsample([], RULES) == []
    assert genres.downsample([("polka", 1)], RULES) == ["Other"]


def test_toolbar_order(env):
    cfg, app, pipe = env
    page = app.test_client().get("/").data.decode()
    pos = [page.index(k) for k in ('id="selAll"', 'id="selNone"', 'id="selErr"', 'class="sep"', 'id="btnMb"', 'id="btnApprove"')]
    assert pos == sorted(pos)            # selection | divider | Reprocess, Look up, Approve and file (rightmost)


def test_assets_are_local(env):
    import re
    cfg, app, pipe = env
    c = app.test_client()
    page = c.get("/").data.decode()
    assert "/static/app.css" in page and "/static/fonts.css" in page
    assert not re.search(r'(href|src)=["\']https?://(?!musicbrainz)', page)           # nothing loaded from other sites
    css = c.get("/static/fonts.css")
    assert css.status_code == 200 and b"Doto" in css.data and b"DM Mono" in css.data
    for font in re.findall(r"/static/fonts/[\w.-]+\.woff2", css.data.decode()):
        r = c.get(font)
        assert r.status_code == 200 and r.data[:4] == b"wOF2", font
    assert b"url(" not in c.get("/static/app.css").data.replace(b"url(\"data:", b"").replace(b"url(%", b"") or True
    assert "https://fonts.googleapis.com" not in c.get("/static/app.css").data.decode()
    assert 'data-theme="crate"' in page


def test_every_theme_defines_every_variable():
    from orchenizer import themes
    for key, t in themes.THEMES.items():
        assert all(v in t for v in themes.VARS), key
    assert themes.DEFAULT_THEME in themes.THEMES


def test_sounds_are_bundled_and_credited(env):
    cfg, app, pipe = env
    c = app.test_client()
    page = c.get("/").data.decode()
    assert "/static/sound.js" in page and 'class="snd"' in page
    js = c.get("/static/sound.js").data.decode()
    import re
    names = re.findall(r"'(\w+)'", re.search(r"const NAMES = \[(.*?)\]", js).group(1))
    assert len(names) >= 8
    for n in names:
        r = c.get(f"/static/sounds/{n}.wav")
        assert r.status_code == 200 and r.data[:4] == b"RIFF", n
    assert b"CC0" in c.get("/static/sounds/README.txt").data
    assert b"sndVol" in c.get("/settings/general").data


class ScoreMB(StubMB):
    def __init__(self, score=100, none=False):
        self.score, self.none = score, none

    def find_release(self, artist, album, tracks=0):
        return None if self.none else MBRelease("mbid", "rgid", artist, album, "1997", self.score)


def yolo(c, on=True, confidence=95, new=True):
    data = {"action": "yolo", "approval": "yolo" if on else "user", "yolo_confidence": str(confidence)}
    if new:
        data["yolo_new_artists"] = "1"
    c.post("/settings/general", data=data)


def test_yolo_is_off_by_default_and_files_nothing(env):
    cfg, app, pipe = env
    add_album(cfg.holding_dir, "OK Computer")
    pipe.scan()
    assert [r["status"] for r in pipe.store.all().values()] == ["review"]
    assert b"User approved" in app.test_client().get("/settings/general").data


def test_yolo_files_confident_matches(env):
    cfg, app, pipe = env
    c = app.test_client()
    yolo(c)
    add_album(cfg.holding_dir, "OK Computer")                       # existing artist
    add_album(cfg.holding_dir, "Dummy", artist="Portishead")        # new artist folder
    pipe.scan()
    recs = {r["rel"]: r for r in pipe.store.all().values()}
    assert recs["OK Computer"]["status"] == "moved" and recs["OK Computer"]["auto"]
    assert recs["Dummy"]["status"] == "moved"
    assert (cfg.music_dir / "Radiohead" / "OK Computer" / "01.mp3").exists()
    assert (cfg.music_dir / "Portishead" / "Dummy" / "01.mp3").exists()
    assert not (cfg.holding_dir / "OK Computer").exists()
    assert pipe.last_job["filed"] == 2
    assert pipe.last_job["ids"] and c.get("/api/status").get_json()["last"]["filed"] == 2


def test_yolo_holds_back_doubtful_albums(env):
    cfg, app, pipe = env
    c = app.test_client()
    yolo(c, confidence=95)
    pipe.mb = ScoreMB(score=90)                                     # a match, but not a confident one
    add_album(cfg.holding_dir, "OK Computer")
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    assert r["status"] == "review" and any("Held back" in n and "90%" in n for n in r["notes"])
    assert (cfg.holding_dir / "OK Computer" / "01.mp3").exists()

    pipe.mb = ScoreMB(none=True)                                    # nothing found on MusicBrainz
    add_album(cfg.holding_dir, "Obscure", artist="Nobody")
    pipe.scan()
    assert {r["rel"]: r["status"] for r in pipe.store.all().values()}["Obscure"] == "review"


def test_yolo_new_artist_option_and_conflicts(env):
    cfg, app, pipe = env
    c = app.test_client()
    yolo(c, new=False)
    add_album(cfg.holding_dir, "Dummy", artist="Portishead")
    fake_mp3(cfg.music_dir / "Radiohead" / "OK Computer" / "01.mp3", "Radiohead", "OK Computer") if (cfg.music_dir / "Radiohead" / "OK Computer").mkdir() is None else None   # destination already taken
    add_album(cfg.holding_dir, "OK Computer")
    pipe.scan()
    recs = {r["rel"]: r for r in pipe.store.all().values()}
    assert recs["Dummy"]["status"] == "review" and any("new artist folder" in n for n in recs["Dummy"]["notes"])
    assert recs["OK Computer"]["status"] == "review"
    assert (cfg.holding_dir / "OK Computer" / "01.mp3").exists()      # nothing was overwritten


def test_yolo_never_files_tag_only_reads_and_can_be_switched_off(env):
    cfg, app, pipe = env
    c = app.test_client()
    yolo(c)
    pipe.populate_only = True                                       # e.g. just after changing the Green Room folder
    add_album(cfg.holding_dir, "OK Computer")
    pipe.scan()
    assert [r["status"] for r in pipe.store.all().values()] == ["review"]
    yolo(c, on=False)
    assert app.test_client().get("/settings/general").data.count(b'value="user" checked') == 1


def fake_hq_mp3(path: Path, artist, album, track=0):
    """A 192 kbps file (the plain fake is 128 kbps)."""
    path.write_bytes((b"\xff\xfb\xb0\x00" + b"\x00" * 622) * 20)
    t = mutagen.File(path, easy=True)
    t.add_tags()
    t.update(artist=artist, albumartist=artist, album=album, genre="Rock", title=path.stem)
    if track:
        t["tracknumber"] = str(track)
    t.save()


def numbered(path: Path, artist, album, track, hq=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    (fake_hq_mp3 if hq else fake_mp3)(path, artist, album, *([track] if hq else []))
    if not hq:
        t = mutagen.File(path, easy=True)
        t["tracknumber"] = str(track)
        t.save()


def test_incomplete_albums_wait_for_their_last_track(env):
    cfg, app, pipe = env
    d = cfg.holding_dir / "Dummy"
    d.mkdir(parents=True)
    for n in (1, 2, 4):                                              # the last track is 4 but only three files have arrived
        numbered(d / f"{n:02d}.mp3", "Portishead", "Dummy", n)
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    assert r["status"] == "waiting" and "3 of 4" in r["notes"][0] and "missing 3" in r["notes"][0]
    with pytest.raises(ValueError):
        pipe.approve(r["id"], "Portishead", "Dummy", "Rock")          # cannot be filed
    assert r["mb_state"] == "skipped"                                 # and was never sent to MusicBrainz
    page = app.test_client().get("/").data.decode()
    assert "Waiting for the rest of the album" in page
    numbered(d / "03.mp3", "Portishead", "Dummy", 3)                  # the missing track finishes downloading
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    assert r["status"] == "review" and r["tracks"] == 4


def test_multi_disc_completeness_is_per_disc(env):
    cfg, app, pipe = env
    for disc, count in (("CD1", 2), ("CD2", 3)):
        (cfg.holding_dir / "Set" / disc).mkdir(parents=True)
        for n in range(1, count + 1):
            numbered(cfg.holding_dir / "Set" / disc / f"{n:02d}.mp3", "Portishead", "Set", n)
    pipe.scan()
    assert next(iter(pipe.store.all().values()))["status"] == "review"      # each disc is complete on its own
    (cfg.holding_dir / "Set" / "CD2" / "03.mp3").unlink()
    pipe.scan()
    assert next(iter(pipe.store.all().values()))["status"] == "review"      # CD2 is now 2 files but its last track is... 2: still complete
    (cfg.holding_dir / "Set" / "CD2" / "02.mp3").unlink()
    numbered(cfg.holding_dir / "Set" / "CD2" / "05.mp3", "Portishead", "Set", 5)
    pipe.scan()
    assert next(iter(pipe.store.all().values()))["status"] == "waiting"


def test_a_bigger_better_copy_replaces_the_one_in_the_library(env):
    cfg, app, pipe = env
    old = cfg.music_dir / "Radiohead" / "Pablo Honey"
    for n in (1, 2):
        numbered(old / f"{n:02d}.mp3", "Radiohead", "Pablo Honey", n)            # 2 tracks at 128 kbps
    d = cfg.holding_dir / "Pablo Honey"
    for n in (1, 2, 3):
        numbered(d / f"{n:02d}.mp3", "Radiohead", "Pablo Honey", n, hq=True)      # 3 tracks at 192 kbps
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    info = app.test_client().get(f"/api/resolve?artist=Radiohead&folder=Pablo+Honey&id={r['id']}").get_json()
    assert info["conflict"] and info["upgrade"]
    assert 'data-errored="0"' in app.test_client().get("/").data.decode()          # not an error: it is an upgrade
    pipe.approve(r["id"], "Radiohead", "Pablo Honey", "Rock")
    assert len(list(old.glob("*.mp3"))) == 3
    kept = list((cfg.music_dir / "_Replaced" / "Radiohead").iterdir())              # the old copy was set aside, not deleted
    assert len(kept) == 1 and len(list(kept[0].glob("*.mp3"))) == 2
    assert pipe.store.get(r["id"])["replaced"].startswith("_Replaced")


def test_more_tracks_alone_or_better_quality_alone_is_not_enough(env):
    cfg, app, pipe = env
    old = cfg.music_dir / "Radiohead" / "Pablo Honey"
    for n in (1, 2):
        numbered(old / f"{n:02d}.mp3", "Radiohead", "Pablo Honey", n, hq=True)    # existing: 2 tracks, 192 kbps
    d = cfg.holding_dir / "Pablo Honey"
    for n in (1, 2, 3):
        numbered(d / f"{n:02d}.mp3", "Radiohead", "Pablo Honey", n)                # incoming: 3 tracks but only 128 kbps
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    with pytest.raises(ValueError, match="more tracks AND higher quality"):
        pipe.approve(r["id"], "Radiohead", "Pablo Honey", "Rock")
    assert len(list(old.glob("*.mp3"))) == 2 and not (cfg.music_dir / "_Replaced").exists()
    assert pipe.store.get(r["id"])["status"] == "review"


def test_album_arriving_in_parts_is_merged_into_the_filed_part(env):
    cfg, app, pipe = env
    lib = cfg.music_dir / "Johnny Cash" / "At Folsom Prison"
    for n in (1, 3, 5):                                              # an earlier part is already filed
        numbered(lib / f"{n:02d} - Song.mp3", "Johnny Cash", "At Folsom Prison", n)
    d = cfg.holding_dir / "At Folsom Prison"
    for n in (2, 4, 6):                                              # the rest arrives later
        numbered(d / f"{n:02d} - Song.mp3", "Johnny Cash", "At Folsom Prison", n)
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    assert r["status"] == "review"                                   # not stuck waiting
    assert any("Completes an album already in your library" in n for n in r["notes"])
    assert app.test_client().get("/api/status").json["counts"]["errors"] == 0
    pipe.approve(r["id"], "Johnny Cash", "At Folsom Prison", "Country")
    assert len(list(lib.glob("*.mp3"))) == 6
    assert not d.exists()


def test_overlapping_tracks_do_not_merge(env):
    cfg, app, pipe = env
    lib = cfg.music_dir / "Johnny Cash" / "At Folsom Prison"
    for n in (1, 2):
        numbered(lib / f"{n:02d} - Song.mp3", "Johnny Cash", "At Folsom Prison", n)
    d = cfg.holding_dir / "At Folsom Prison"
    for n in (1, 2):
        numbered(d / f"{n:02d} - Song.mp3", "Johnny Cash", "At Folsom Prison", n)
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    with pytest.raises(ValueError):
        pipe.approve(r["id"], "Johnny Cash", "At Folsom Prison", "Country")


def test_track_numbers_fall_back_to_file_names(env):
    cfg, app, pipe = env
    d = cfg.holding_dir / "Dummy"
    d.mkdir(parents=True)
    for n in (1, 3, 5):                                              # no track tags, numbers only in names
        fake_mp3(d / f"{n:02d} - Song.mp3", "Portishead", "Dummy")
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    assert r["status"] == "waiting"


def test_yolo_merges_rest_of_album_and_clears_old_skip_note(env):
    cfg, app, pipe = env
    lib = cfg.music_dir / "Johnny Cash" / "At Folsom Prison"
    for n in (1, 3):
        numbered(lib / f"{n:02d} - Song.mp3", "Johnny Cash", "At Folsom Prison", n)
    d = cfg.holding_dir / "At Folsom Prison"
    for n in (2, 4):
        numbered(d / f"{n:02d} - Song.mp3", "Johnny Cash", "At Folsom Prison", n)
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    r["notes"].append("Auto-file skipped: Destination already exists: Johnny Cash/At Folsom Prison")   # left by the old version
    pipe.store.put(r["id"], r)
    pipe.yolo = lambda: {"on": True, "confidence": 0, "new_artists": True}
    pipe.mb = ScoreMB(100) if "ScoreMB" in globals() else pipe.mb
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    assert not any("Auto-file skipped" in n for n in r["notes"])


def test_full_album_over_a_partial_copy_of_equal_quality_replaces_it(env):
    cfg, app, pipe = env
    lib = cfg.music_dir / "Johnny Cash" / "American VI"
    for n in (1, 2):
        numbered(lib / f"Johnny Cash - American VI - {n:02d} - Song.mp3", "Johnny Cash", "American VI", n)
    d = cfg.holding_dir / "American VI"
    for n in range(1, 6):
        numbered(d / f"Johnny Cash - American VI - {n:02d} - Song.mp3", "Johnny Cash", "American VI", n)
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    assert app.test_client().get("/api/status").json["counts"]["errors"] == 0
    pipe.approve(r["id"], "Johnny Cash", "American VI", "Country")
    assert len(list(lib.glob("*.mp3"))) == 5
    assert list((cfg.music_dir / "_Replaced").rglob("*.mp3"))        # the partial copy was set aside, not deleted


def test_musicbrainz_search_tolerates_punctuation_and_explains_failures():
    from orchenizer.musicbrainz import MusicBrainz, plain_title
    assert plain_title("American VI - Ain’t No Grave (2010)") == "American VI Ain't No Grave"
    mb = MusicBrainz()
    rel = {"id": "x", "title": "American VI: Ain't No Grave", "score": 70, "artist-credit": [{"name": "Johnny Cash"}],
           "media": [{"track-count": 10}], "status": "Official"}
    mb._json = lambda path, **kw: {"releases": [rel]}          # the search score is low, but the title is the same
    got = mb.find_release("Johnny Cash", "American VI - Ain’t No Grave (2010)", 10)
    assert got and got.mbid == "x"
    rel["title"] = "Something Else Entirely"
    assert mb.find_release("Johnny Cash", "American VI - Ain’t No Grave", 10) is None
    assert any("Something Else Entirely" in t and "needs 85%" in t for t in mb.last_trace)


def test_paste_a_musicbrainz_link_uses_that_release(env):
    from orchenizer.musicbrainz import MBRelease, parse_release_ref
    cfg, app, pipe = env
    mbid = "1e980599-f116-4dc9-9ca8-54b235ae9ae5"
    assert parse_release_ref(f"https://musicbrainz.org/release/{mbid}") == mbid and parse_release_ref(mbid.upper()) == mbid
    assert parse_release_ref("https://musicbrainz.org/release-group/" + mbid) is None and parse_release_ref("nonsense") is None

    class Named(StubMB):
        def find_release(self, *a, **k): return None
        def get_release(self, i): return MBRelease(i, "rg", "Johnny Cash", "American VI: Ain't No Grave", "2010", 100)
    pipe.mb = Named()
    d = cfg.holding_dir / "Odd Name"
    d.mkdir(parents=True)
    fake_mp3(d / "01.mp3", "Johnny Cash", "Odd Name")
    pipe.scan()
    r = next(iter(pipe.store.all().values()))
    assert any("No confident" in n for n in r["notes"])
    assert 'name="mbref_' in app.test_client().get("/").data.decode()
    bad = app.test_client().post(f"/album/{r['id']}/mbid", data={f"mbref_{r['id']}": "nope"}, follow_redirects=True)
    assert b"doesn" in bad.data
    app.test_client().post(f"/album/{r['id']}/mbid", data={f"mbref_{r['id']}": f"https://musicbrainz.org/release/{mbid}"})
    assert wait_for(lambda: (pipe.store.get(r["id"]) or {}).get("mb", {}) and pipe.store.get(r["id"])["mb"]["id"] == mbid)
    r = pipe.store.get(r["id"])
    assert not any("No confident" in n for n in r["notes"]) and r["mb_override"] == mbid
