import logging
import threading
import time
from pathlib import Path

from flask import Flask, abort, flash, redirect, render_template, request, send_file, url_for

from . import artists
from .config import Config
from .musicbrainz import MusicBrainz
from .pipeline import Pipeline
from .store import Store

DEFAULT_GENRES = Path(__file__).resolve().parent.parent / "defaults" / "genres.yml"
if not DEFAULT_GENRES.exists():  # running from a source checkout
    DEFAULT_GENRES = Path(__file__).resolve().parent.parent / "config" / "genres.yml"


def create_app(cfg: Config | None = None, mb=None) -> tuple[Flask, Pipeline]:
    cfg = cfg or Config.from_env()
    pipe = Pipeline(cfg, Store(cfg.state_file), mb or MusicBrainz(cfg.mb_contact), DEFAULT_GENRES)
    app = Flask(__name__)
    app.secret_key = "orchenizer-local"  # only used for flash messages

    def bg(fn, *a):
        threading.Thread(target=fn, args=a, daemon=True).start()

    @app.get("/health")
    def health():
        return "ok"

    @app.get("/")
    def index():
        recs = sorted(pipe.store.all().values(), key=lambda r: r["rel"].lower())
        return render_template(
            "index.html",
            review=[r for r in recs if r["status"] == "review"],
            problems=[r for r in recs if r["status"] in ("error", "skipped")],
            moved=[r for r in recs if r["status"] == "moved"][-10:],
            status=pipe.status, holding=cfg.holding_dir,
            existing=artists.list_artists(cfg.music_dir, cfg.holding_dir),
        )

    @app.post("/scan")
    def scan():
        bg(pipe.check, True)
        return redirect(url_for("index"))

    @app.post("/album/<aid>/approve")
    def approve(aid):
        try:
            dest = pipe.approve(aid, request.form["artist"], request.form["folder"], request.form["genres"])
            flash(f"Filed under {dest}")
        except Exception as e:
            flash(f"Could not file album: {e}")
        return redirect(url_for("index"))

    @app.post("/approve-all")
    def approve_all():
        ok = 0
        for r in pipe.store.all().values():
            if r["status"] == "review":
                try:
                    pipe.approve(r["id"], r["dest_artist"], r["folder_name"], "; ".join(r["genres"]))
                    ok += 1
                except Exception as e:
                    flash(f"{r['rel']}: {e}")
        flash(f"Filed {ok} album(s)")
        return redirect(url_for("index"))

    @app.post("/album/<aid>/skip")
    def skip(aid):
        pipe.skip(aid)
        return redirect(url_for("index"))

    @app.post("/album/<aid>/reprocess")
    def reprocess(aid):
        bg(pipe.reprocess, aid)
        return redirect(url_for("index"))

    @app.get("/album/<aid>/cover")
    def cover(aid):
        rec = pipe.store.get(aid)
        if not rec or not rec.get("cover_abs"):
            abort(404)
        path = Path(rec["cover_abs"]).resolve()
        allowed = (cfg.holding_dir.resolve(), (cfg.config_dir / "covers").resolve())
        if not any(a in path.parents for a in allowed) or not path.is_file():
            abort(404)
        return send_file(path)

    return app, pipe


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    cfg = Config.from_env()
    app, pipe = create_app(cfg)

    def loop():
        while True:
            try:
                pipe.check()
            except Exception:
                logging.exception("scan failed")
            if cfg.scan_interval <= 0:
                return
            time.sleep(cfg.scan_interval)

    threading.Thread(target=loop, daemon=True).start()
    from waitress import serve
    logging.info("Orchenizer on :%s  library=%s  holding=%s", cfg.port, cfg.music_dir, cfg.holding_dir)
    serve(app, host="0.0.0.0", port=cfg.port, threads=4)
