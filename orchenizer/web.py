import logging
import os
import threading
import time
from pathlib import Path

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, send_file, url_for

from . import __version__, artists, genres, scripts as scripts_mod, themes
from .config import Config
from .musicbrainz import MusicBrainz
from .pipeline import Pipeline
from .settings import Settings
from .store import Store

PKG = Path(__file__).resolve().parent
DEFAULT_GENRES = PKG.parent / "defaults" / "genres.yml"
if not DEFAULT_GENRES.exists():  # running from a source checkout
    DEFAULT_GENRES = PKG.parent / "config" / "genres.yml"


def create_app(cfg: Config | None = None, mb=None) -> tuple[Flask, Pipeline]:
    cfg = cfg or Config.from_env()
    settings = Settings(cfg.config_dir / "settings.json")
    default_room = cfg.holding_dir

    def resolve_room(value: str) -> Path:
        p = Path(value.strip())
        return p if p.is_absolute() else cfg.music_dir / p

    if settings.get()["green_room"]:  # a folder chosen in Settings overrides the environment
        cfg.holding_dir = resolve_room(settings.get()["green_room"])
    rules_fn = lambda: genres.load_rules(cfg.genres_file, DEFAULT_GENRES)  # noqa: E731
    scripts = scripts_mod.ScriptManager(cfg, settings, rules_fn, PKG / "default_scripts")
    pipe = Pipeline(cfg, Store(cfg.state_file), mb or MusicBrainz(cfg.mb_contact), scripts,
                    auto_lookup=lambda: settings.get()["auto_lookup"],
                    yolo=lambda: (lambda d: {"on": d["yolo"], "confidence": d["yolo_confidence"], "new_artists": d["yolo_new_artists"]})(settings.get()))
    app = Flask(__name__)
    app.secret_key = "orchenizer-local"  # only used for flash messages

    def bg(fn, *a):
        threading.Thread(target=fn, args=a, daemon=True).start()

    @app.context_processor
    def inject():
        s = settings.get()
        theme = s["theme"] if s["theme"] in themes.THEMES else themes.DEFAULT_THEME
        return {"theme": theme, "theme_css": themes.css(), "custom_css": s["custom_css"], "counts": counts(), "yolo_on": s["yolo"],
                "script_tabs": scripts.tabs(), "ver": __version__}

    @app.get("/health")
    def health():
        return "ok"

    # ---- review queue -------------------------------------------------------------
    def describe_dest(artist: str, folder: str, existing: list[str] | None = None, rec: dict | None = None) -> dict:
        """Where an album would be filed, using the same rules approve() applies."""
        existing = artists.list_artists(cfg.music_dir, cfg.holding_dir) if existing is None else existing
        match = artists.resolve_exact(artist, existing)
        adir, fdir = match or artists.sanitize(artist), artists.sanitize(folder)
        root = cfg.music_dir / adir
        info = {"artist_dir": adir, "exists": bool(match), "album_dir": fdir,
                "albums": sum(1 for p in root.iterdir() if p.is_dir()) if match and root.is_dir() else 0,
                "path": str(root / fdir), "conflict": (root / fdir).exists(), "upgrade": False, "merge": False}
        if info["conflict"] and rec:      # something is already there: is this album more music of higher quality?
            try:
                info.update(pipe.check_dest(rec, root / fdir))
            except Exception:
                pass
        return info

    def is_errored(r: dict, dest: bool = True) -> bool:
        """Anything that needs a human look: processing errors, failed lookups, no MusicBrainz match, a folder clash."""
        if r["status"] == "error" or r.get("mb_failed"):
            return True
        if any(k in n.lower() for n in r.get("notes", []) for k in ("failed", "no confident musicbrainz match", "auto-file skipped", "already exists")):
            return True
        if dest and r["status"] == "review":
            d = r.get("dest_info") or describe_dest(r["dest_artist"], r["folder_name"], rec=r)
            return bool(d["conflict"] and not d["upgrade"] and not d.get("merge"))
        return False

    def counts() -> dict:
        recs = [r for r in pipe.store.all().values() if r["status"] in ("review", "error")]
        return {"review": len(recs), "errors": sum(1 for r in recs if is_errored(r)),
                "waiting": sum(1 for r in pipe.store.all().values() if r["status"] == "waiting")}

    @app.get("/api/resolve")
    def api_resolve():
        rec = pipe.store.get(request.args.get("id", ""))
        return jsonify(describe_dest(request.args.get("artist", ""), request.args.get("folder", ""), rec=rec))

    @app.get("/")
    def index():
        recs = sorted(pipe.store.all().values(), key=lambda r: r["rel"].lower())
        existing = artists.list_artists(cfg.music_dir, cfg.holding_dir)
        for r in recs:
            if r["status"] == "review":
                r["dest_info"] = describe_dest(r["dest_artist"], r["folder_name"], existing, r)
            r["errored"] = is_errored(r)
            r["err_other"] = is_errored(r, dest=False)      # what stays an error whatever the folder fields say
        return render_template(
            "index.html", page="review",
            review=[r for r in recs if r["status"] == "review"],
            problems=[r for r in recs if r["status"] == "error"],
            waiting=[r for r in recs if r["status"] == "waiting"],
            moved=[r for r in recs if r["status"] == "moved"][-10:],
            status=pipe.status,
            mb_contact_unset=cfg.mb_contact.strip().lower() in ("", "unset") or "example.com" in cfg.mb_contact.lower(),
            existing=artists.list_artists(cfg.music_dir, cfg.holding_dir),
        )

    @app.get("/api/status")
    def api_status():
        job, last = pipe.job, pipe.last_job
        bad = sum(1 for i in last["ids"] if (r := pipe.store.get(i)) and is_errored(r))
        return jsonify(job=dict(job) if job else None, counts=counts(),
                       last={"id": last["id"], "label": last["label"], "count": last["count"], "errored": bad, "filed": last.get("filed", 0)})

    @app.post("/scan")
    def scan():
        bg(pipe.check, True)
        return redirect(url_for("index"))

    def file_one(aid: str, form) -> str:
        rec = pipe.store.get(aid)
        return pipe.approve(
            aid,
            form.get(f"artist_{aid}") or rec["dest_artist"],
            form.get(f"folder_{aid}") or rec["folder_name"],
            form.get(f"genres_{aid}", "; ".join(rec["genres"])),
        )

    @app.post("/approve-selected")
    def approve_selected():
        ok, skipped = 0, 0
        for aid in request.form.getlist("sel"):
            rec = pipe.store.get(aid)
            if not rec or rec["status"] != "review":
                skipped += 1
                continue
            try:
                file_one(aid, request.form)
                ok += 1
            except Exception as e:
                flash(f"{rec['rel']}: {e}", "error")
        flash(f"Filed {ok} album(s)" + (f"; {skipped} selected item(s) were not ready to file" if skipped else ""),
              "success" if ok else "warn")
        return redirect(url_for("index"))

    @app.post("/lookup-selected")
    def lookup_selected():
        ids = [i for i in request.form.getlist("sel") if pipe.store.get(i)]
        bg(pipe.reprocess_many, ids, True)
        flash(f"Looking up {len(ids)} album(s) on MusicBrainz", "info")
        return redirect(url_for("index"))

    @app.post("/album/<aid>/mbid")
    def use_release(aid):
        try:
            if not pipe.store.get(aid):
                raise ValueError("Album not found")
            pipe.use_release(aid, request.form.get(f"mbref_{aid}", ""))
            flash("Using that MusicBrainz release - reading the album again", "info")
        except ValueError as e:
            flash(str(e), "error")
        return redirect(url_for("index"))

    @app.get("/album/<aid>/cover")
    def cover(aid):
        found = pipe.ensure_preview(aid)
        if not found:
            abort(404)
        path = found.resolve()
        allowed = (cfg.holding_dir.resolve(), (cfg.config_dir / "covers").resolve())
        if not any(a in path.parents for a in allowed) or not path.is_file():
            abort(404)
        return send_file(path)

    # ---- settings -----------------------------------------------------------------
    @app.get("/settings")
    def settings_home():
        tabs = scripts.tabs()
        return redirect(tab_url(tabs[0]) if tabs else url_for("settings_themes"))

    def tab_url(t):
        return url_for("settings_genres") if t["page"] == "genres" else url_for("settings_script_tab", slug=t["slug"])

    @app.route("/settings/genres", methods=["GET", "POST"])
    def settings_genres():
        if not any(t["page"] == "genres" for t in scripts.tabs()):
            flash("The Genres tab comes from the Genre downsampler script, which is switched off.", "warn")
            return redirect(url_for("settings_scripts"))
        rules, tester, result = rules_fn(), "", None
        form = {"text": genres.to_text(rules), "max_genres": rules["max_genres"],
                "unmatched": rules["unmatched"], "other_name": rules["other_name"]}
        if request.method == "POST":
            action = request.form.get("action")
            if action == "reset":
                (cfg.genres_file).write_text(DEFAULT_GENRES.read_text())
                flash("Genre rules reset to the defaults", "success")
                return redirect(url_for("settings_genres"))
            form = {k: request.form.get(k, "") for k in ("text", "max_genres", "unmatched", "other_name")}
            tester = request.form.get("tester", "")
            parsed, errors = genres.parse_text(form["text"])
            try:
                n = int(form["max_genres"])
                if not 1 <= n <= 10:
                    raise ValueError
            except ValueError:
                errors.append("'Genres to keep' must be a number from 1 to 10")
                n = 1
            if form["unmatched"] not in ("other", "keep", "leave"):
                errors.append("Invalid 'when nothing matches' choice")
            new = {"max_genres": n, "unmatched": form["unmatched"], "other_name": form["other_name"].strip() or "Other",
                   "genres": parsed}
            for e in errors:
                flash(e, "error")
            if not errors and action == "save":
                genres.save_rules(cfg.genres_file, new)
                flash("Saved. Use 'Re-run scripts' to apply it to albums already waiting for review.", "success")
                return redirect(url_for("settings_genres"))
            if not errors and action == "test":
                cands = []
                for part in tester.replace("\n", ",").split(","):
                    name, _, w = part.strip().partition("*")
                    if name.strip():
                        cands.append((name.strip(), int(w) if w.strip().isdigit() else 1))
                result = {"cands": cands, "scores": genres.score(cands, new),
                          "final": genres.downsample(cands, new), "rules": new}
        return render_template("settings_genres.html", page="settings", tab="genres", form=form,
                               tester=tester, result=result)

    @app.route("/settings/tab/<slug>", methods=["GET", "POST"])
    def settings_script_tab(slug):
        tab = next((t for t in scripts.tabs() if t["slug"] == slug and not t["page"]), None)
        if not tab:
            abort(404)
        fields = [f for f in tab["fields"] if "key" in f]
        if request.method == "POST":
            values = {}
            for f in fields:
                raw, kind = request.form.get(f["key"], ""), f.get("type", "text")
                if kind == "bool":
                    values[f["key"]] = f["key"] in request.form
                elif kind == "number":
                    try:
                        values[f["key"]] = float(raw) if "." in raw else int(raw)
                    except ValueError:
                        values[f["key"]] = f.get("default")
                elif kind == "select":
                    values[f["key"]] = raw if raw in f.get("choices", []) else f.get("default")
                else:
                    values[f["key"]] = raw
            allv = settings.get()["script_settings"]
            allv[tab["file"]] = values
            settings.update(script_settings=allv)
            flash(f"{tab['label']} saved", "success")
            return redirect(url_for("settings_script_tab", slug=slug))
        return render_template("settings_script_tab.html", page="settings", tab=slug, spec=tab, fields=fields,
                               values=scripts.script_settings(tab["file"], fields))

    @app.route("/settings/general", methods=["GET", "POST"])
    def settings_general():
        if request.method == "POST":
            if request.form.get("action") == "lookup":
                settings.update(auto_lookup=request.form.get("auto_lookup") == "auto")
                flash("Saved", "success")
                return redirect(url_for("settings_general"))
            if request.form.get("action") == "yolo":
                try:
                    conf = max(85, min(100, int(request.form.get("yolo_confidence", 95))))
                except ValueError:
                    conf = 95
                on = request.form.get("approval") == "yolo"
                settings.update(yolo=on, yolo_confidence=conf, yolo_new_artists=request.form.get("yolo_new_artists") == "1")
                flash("YOLO mode is on: confident matches will be filed without asking." if on else "Back to user approval: nothing is filed until you approve it.", "warn" if on else "success")
                return redirect(url_for("settings_general"))
            if request.form.get("action") == "default":
                new, stored = default_room, ""
            else:
                value = request.form.get("room", "").strip()
                if not value:
                    flash("Enter a folder name or path", "error")
                    return redirect(url_for("settings_general"))
                new, stored = resolve_room(value), value
            lib, target = os.path.realpath(cfg.music_dir), os.path.realpath(new)
            if target == lib or lib.startswith(target.rstrip("/") + "/"):
                flash("The Green Room can't be the library itself or a folder that contains it", "error")
                return redirect(url_for("settings_general"))
            if not pipe.busy.acquire(blocking=False):
                flash("Albums are being processed right now - try again in a moment", "warn")
                return redirect(url_for("settings_general"))
            try:
                try:
                    Path(new).mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    flash(f"Can't use that folder: {e}", "error")
                    return redirect(url_for("settings_general"))
                if Path(new) != cfg.holding_dir:
                    cfg.holding_dir = Path(new)
                    for aid, rec in pipe.store.all().items():  # old entries point into the previous folder
                        if rec["status"] != "moved":
                            pipe.store.delete(aid)
                    pipe.last_fp = None
                    pipe.populate_only = True   # first scan of a new folder only reads tags - no MusicBrainz
                settings.update(green_room=stored)
            finally:
                pipe.busy.release()
            bg(pipe.check, True)
            flash(f"Green Room is now {cfg.holding_dir}", "success")
            return redirect(url_for("settings_general"))
        room = cfg.holding_dir
        shown = settings.get()["green_room"] or (room.name if room.parent == cfg.music_dir else str(room))
        subdirs = sorted(p.name for p in cfg.music_dir.iterdir() if p.is_dir()) if cfg.music_dir.is_dir() else []
        return render_template("settings_general.html", page="settings", tab="general", library=cfg.music_dir,
                               room=room, shown=shown, auto_lookup=settings.get()["auto_lookup"], yolo=settings.get()["yolo"], yolo_confidence=settings.get()["yolo_confidence"], yolo_new_artists=settings.get()["yolo_new_artists"], stored=settings.get()["green_room"], default_room=default_room,
                               exists=room.is_dir(),
                               count=sum(1 for _ in room.rglob("*") if _.is_file()) if room.is_dir() else 0,
                               subdirs=subdirs)

    @app.route("/settings/themes", methods=["GET", "POST"])
    def settings_themes():
        if request.method == "POST":
            choice = request.form.get("theme", themes.DEFAULT_THEME)
            settings.update(theme=choice if choice in themes.THEMES else themes.DEFAULT_THEME,
                            custom_css=request.form.get("custom_css", ""))
            flash("Theme saved", "success")
            return redirect(url_for("settings_themes"))
        return render_template("settings_themes.html", page="settings", tab="themes",
                               themes=themes.THEMES, current=settings.get())

    @app.get("/settings/scripts")
    def settings_scripts():
        return render_template("settings_scripts.html", page="settings", tab="scripts",
                               items=scripts.listing(), errors=list(scripts.errors)[::-1],
                               editor=cfg.script_editor, tmpl=scripts_mod.TEMPLATE)

    def need_editor():
        if not cfg.script_editor:
            abort(403, "Script editing is turned off (SCRIPT_EDITOR=false)")

    def valid_name(name: str) -> str:
        if not scripts_mod.NAME_RE.match(name):
            abort(400, "Script names may only use letters, numbers, - and _ and must end in .py")
        return name

    @app.post("/settings/scripts/<name>/toggle")
    def script_toggle(name):
        off = set(settings.get()["scripts_disabled"])
        off.symmetric_difference_update({valid_name(name)})
        settings.update(scripts_disabled=sorted(off))
        return redirect(url_for("settings_scripts"))

    @app.route("/settings/scripts/<name>/edit", methods=["GET", "POST"])
    def script_edit(name):
        need_editor()
        path = scripts.dir / valid_name(name)
        if request.method == "POST":
            code = request.form["code"].replace("\r\n", "\n")
            try:
                compile(code, name, "exec")
            except SyntaxError as e:
                flash(f"Not saved - syntax error on line {e.lineno}: {e.msg}", "error")
                return render_template("script_edit.html", page="settings", tab="scripts", name=name,
                                       code=code, has_default=scripts.has_default(name))
            scripts.dir.mkdir(parents=True, exist_ok=True)
            path.write_text(code)
            flash(f"Saved {name}", "success")
            return redirect(url_for("settings_scripts"))
        if not path.exists():
            abort(404)
        return render_template("script_edit.html", page="settings", tab="scripts", name=name,
                               code=path.read_text(), has_default=scripts.has_default(name))

    @app.post("/settings/scripts/new")
    def script_new():
        need_editor()
        name = request.form.get("name", "").strip()
        name = valid_name(name if name.endswith(".py") else name + ".py")
        path = scripts.dir / name
        if path.exists():
            flash(f"{name} already exists", "warn")
            return redirect(url_for("settings_scripts"))
        scripts.dir.mkdir(parents=True, exist_ok=True)
        path.write_text(scripts_mod.TEMPLATE)
        return redirect(url_for("script_edit", name=name))

    @app.post("/settings/scripts/<name>/delete")
    def script_delete(name):
        need_editor()
        (scripts.dir / valid_name(name)).unlink(missing_ok=True)
        flash(f"Deleted {name}", "success")
        return redirect(url_for("settings_scripts"))

    @app.post("/settings/scripts/<name>/reset")
    def script_reset(name):
        need_editor()
        if scripts.has_default(valid_name(name)):
            scripts.reset_default(name)
            flash(f"{name} restored to the shipped version", "success")
        return redirect(url_for("settings_scripts"))

    @app.post("/rerun-scripts")
    def rerun_scripts():
        flash(f"Re-ran scripts on {pipe.rerun_scripts()} waiting album(s)", "success")
        return redirect(request.referrer or url_for("index"))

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
