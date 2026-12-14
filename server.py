#!/usr/bin/env python3
"""FilmCraft MCP server.

Two ways in:
  * UI control: FilmCraft's localhost JSON-lines control server (`FilmCraft --control PORT`):
    screenshots, element list, click, keys, typing.
  * Project engine: the project is a JSON .fcproj file. Edits save it (Cmd+S), change the
    JSON (clips, effects, titles, transitions, audio) and reopen FilmCraft on it.

Standard library only (ffmpeg/ffprobe/sips used for frames and review).

Env:
  FILMCRAFT_CONTROL_PORT  control port (default 47321)
  FILMCRAFT_APP           path to the FilmCraft binary
  FILMCRAFT_PROJECTS      folder for new projects (default ~/Movies/FilmCraft)
"""

import base64
import glob
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import project as P  # noqa: E402
import looks  # noqa: E402

PORT = int(os.environ.get("FILMCRAFT_CONTROL_PORT", "47321"))
APP = os.environ.get("FILMCRAFT_APP", "/Applications/FilmCraft.app/Contents/MacOS/FilmCraft")
PROJECTS_DIR = os.path.expanduser(os.environ.get("FILMCRAFT_PROJECTS", "~/Movies/FilmCraft"))
STATE_DIR = os.path.expanduser("~/Library/Application Support/filmcraft-mcp")
TOKEN_FILE = os.path.join(STATE_DIR, "token")
CURRENT_FILE = os.path.join(STATE_DIR, "current.json")
LOG_FILE = os.path.join(STATE_DIR, "filmcraft.log")
WORK = os.path.join(tempfile.gettempdir(), "filmcraft-mcp")
TICKS_PER_SECOND = P.T
PROTOCOL_VERSION = "2025-06-18"
FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
FFPROBE = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"


class FCError(Exception):
    pass


# ---------------------------------------------------------------- control channel

def token():
    os.makedirs(STATE_DIR, exist_ok=True)
    if not os.path.exists(TOKEN_FILE):
        fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    with open(TOKEN_FILE) as f:
        return f.read().strip()


_req_id = 0


TRANSIENT = ("no UI pass ran", "focus changed while the capture", "geometry changed while the capture")


def call(method, params=None, timeout=30):
    """One control request; retried a few times on errors FilmCraft reports while it is busy redrawing."""
    for attempt in range(4):
        try:
            return _call(method, params, timeout)
        except FCError as e:
            if attempt == 3 or not any(t in str(e) for t in TRANSIENT):
                raise
            time.sleep(0.5 + attempt)


def _call(method, params=None, timeout=30):
    global _req_id
    _req_id += 1
    msg = {"id": _req_id, "token": token(), "method": method, "params": params or {}}
    try:
        sock = socket.create_connection(("127.0.0.1", PORT), timeout=timeout)
    except OSError:
        raise FCError(f"FilmCraft is not listening on port {PORT}. Call filmcraft_launch first.")
    with sock:
        f = sock.makefile("rw", encoding="utf-8")
        f.write(json.dumps(msg) + "\n")
        f.flush()
        line = f.readline()
    if not line:
        raise FCError("FilmCraft closed the connection (wrong token? It may have been started by someone else).")
    resp = json.loads(line)
    if not resp.get("ok"):
        raise FCError(resp.get("error") or json.dumps(resp))
    return resp.get("result")


def is_up():
    try:
        call("ui.inspect", timeout=3)
        return True
    except Exception:
        return False


def app_pids():
    out = subprocess.run(["pgrep", "-f", APP], capture_output=True, text=True).stdout.split()
    return [int(p) for p in out if p != str(os.getpid())]


def elements():
    seen, out = set(), []
    for e in call("ui.elements"):  # FilmCraft can report one element once per draw pass
        key = (e.get("id"), tuple(e.get("rect") or ()))
        if key not in seen:
            seen.add(key)
            out.append(e)
    return out


def element(el_id):
    for e in elements():
        if e["id"] == el_id:
            return e
    return None


def target(args, prefix=""):
    el = args.get(prefix + "id")
    if el:
        return {"id": el}
    x, y = args.get(prefix + "x"), args.get(prefix + "y")
    if x is None or y is None:
        raise FCError(f"give `{prefix}id` or both `{prefix}x` and `{prefix}y`")
    return {"x": float(x), "y": float(y)}


def pause(s):
    time.sleep(s)


# ---------------------------------------------------------------- project file plumbing

def current_project():
    try:
        with open(CURRENT_FILE) as f:
            return json.load(f).get("project")
    except (OSError, ValueError):
        return None


def set_current(path):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(CURRENT_FILE, "w") as f:
        json.dump({"project": path}, f)


def write_project(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def new_project_file(path=None, name=None):
    if not path:
        os.makedirs(PROJECTS_DIR, exist_ok=True)
        path = os.path.join(PROJECTS_DIR, (name or time.strftime("Project %Y-%m-%d %H.%M.%S")) + ".fcproj")
    path = os.path.abspath(os.path.expanduser(path))
    if not path.endswith(".fcproj"):
        path += ".fcproj"
    if not os.path.exists(path):
        write_project(path, P.new_project(os.path.splitext(os.path.basename(path))[0]))
    return path


def sync():
    """Save the open project (Cmd+S) and return it parsed."""
    path = current_project()
    if not path:
        raise FCError("No project file is tracked. Call filmcraft_launch (it creates or opens a .fcproj).")
    if not is_up():
        raise FCError("FilmCraft is not running under control. Call filmcraft_launch.")
    before = os.path.getmtime(path) if os.path.exists(path) else 0
    call("ui.key", {"key": "Escape"})
    call("ui.key", {"key": "Cmd+S"})
    for _ in range(20):
        pause(0.15)
        if os.path.exists(path) and os.path.getmtime(path) != before:
            break
    with open(path) as f:
        return P.Project(json.load(f))


def stop_app():
    pids = app_pids()
    for p in pids:
        try:
            os.kill(p, signal.SIGTERM)
        except ProcessLookupError:
            pass
    for _ in range(50):
        if not app_pids():
            return
        pause(0.1)
    for p in app_pids():
        os.kill(p, signal.SIGKILL)
    pause(0.5)


def start_app(args):
    if app_pids():
        raise FCError("FilmCraft is open but not controllable (opened normally, or with another token). "
                      "Ask the user to quit it, then call filmcraft_launch again.")
    cmd = [APP, "--control", str(PORT), "--no-recover"] + args
    env = dict(os.environ, FILMCRAFT_CONTROL_TOKEN=token())
    os.makedirs(STATE_DIR, exist_ok=True)
    log = open(LOG_FILE, "ab")
    subprocess.Popen(cmd, env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    for _ in range(80):
        pause(0.5)
        if is_up():
            pause(0.8)  # let the first frame lay out
            return
    raise FCError(f"FilmCraft did not start its control server within 40s. See {LOG_FILE}.")


def reopen(path, extra_files=(), seq_id=None, playhead=None):
    """Restart FilmCraft on the project file (after the JSON was changed)."""
    if is_up():
        stop_app()
    elif app_pids():
        raise FCError("FilmCraft is open but not controllable. Ask the user to quit it.")
    start_app([path] + list(extra_files))
    if seq_id is not None:
        open_sequence(seq_id)
    if playhead:
        try:
            goto(playhead)
        except FCError:
            pass


def open_sequence(seq_id):
    insp = call("ui.inspect")
    if insp.get("activeSequence") == seq_id:
        return
    el = element(f"project.item.{seq_id}")
    if el:
        call("ui.click", {"id": el["id"]})
        call("ui.click", {"id": el["id"]})


def read_project_file():
    path = current_project()
    if not path or not os.path.exists(path):
        raise FCError("No project file. Call filmcraft_launch.")
    with open(path) as f:
        return P.Project(json.load(f))


def timecode(seconds, fps):
    frames = int(round(seconds * fps))
    f = frames % int(round(fps))
    total = frames // int(round(fps))
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}:{f:02d}"


def seq_fps():
    try:
        pr = read_project_file()
        insp = call("ui.inspect")
        _, s = pr.seq(insp.get("activeSequence"))
        fr = s["settings"]["frame_rate"]
        return fr["num"] / fr["den"]
    except Exception:
        return 24.0


def goto(t):
    if isinstance(t, (int, float)) or (isinstance(t, str) and ":" not in t):
        tc = timecode(float(t), seq_fps())
    else:
        tc = t
    call("ui.click", {"id": "program.timecode"})
    call("ui.key", {"key": "Cmd+A"})
    call("ui.type", {"text": tc})
    call("ui.key", {"key": "Enter"})
    pause(0.2)
    return tc


def playhead_seconds():
    try:
        return round(call("ui.inspect")["playhead"] / TICKS_PER_SECOND, 3)
    except Exception:
        return None


def screenshot_png():
    res = call("ui.screenshot")
    scale = float(call("ui.inspect").get("pixelsPerPoint") or 2.0)
    return res["path"], scale, res


def image_content(path, note):
    with open(path, "rb") as f:
        data = base64.b64encode(f.read()).decode()
    mime = "image/png" if path.endswith(".png") else "image/jpeg"
    return [{"type": "text", "text": note}, {"type": "image", "data": data, "mimeType": mime}]


def run(cmd, timeout=600):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise FCError(f"{os.path.basename(cmd[0])} failed: {r.stderr.strip()[-600:]}")
    return r


# ---------------------------------------------------------------- tools: session

def t_launch(a):
    files = [os.path.abspath(os.path.expanduser(p)) for p in a.get("files") or []]
    missing = [p for p in files if not os.path.exists(p)]
    if missing:
        raise FCError("these files do not exist: " + ", ".join(missing))
    projects = [f for f in files if f.endswith(".fcproj")]
    media = [f for f in files if not f.endswith(".fcproj")]
    if a.get("demo"):
        if is_up():
            stop_app()
        start_app(["--demo"])
        set_current(None)
        return "Opened the demo project. It has no file, so the project tools (timeline, edit) won't work on it."
    proj = a.get("project") or (projects[0] if projects else None)
    if proj:
        proj = new_project_file(proj)
    elif is_up() and current_project() and not media:
        return "FilmCraft is already running on " + current_project()
    else:
        proj = new_project_file(name=a.get("name"))
    if is_up():
        if current_project() and os.path.exists(current_project()):
            sync()
        stop_app()
    start_app([proj] + media)
    set_current(proj)
    pr = sync()
    seqs = pr.sequences()
    if seqs:
        open_sequence(max(seqs))
    return f"FilmCraft is open on {proj}\n\n" + pr.summary()


def t_import(a):
    files = [os.path.abspath(os.path.expanduser(p)) for p in a["files"]]
    missing = [p for p in files if not os.path.exists(p)]
    if missing:
        raise FCError("these files do not exist: " + ", ".join(missing))
    pr = sync()
    before = set(pr.items())
    insp = call("ui.inspect")
    reopen(current_project(), files, seq_id=insp.get("activeSequence"))
    pr = sync()
    new = [(i, v["name"]) for i, v in sorted(pr.items().items()) if i not in before]
    return "Imported:\n" + "\n".join(f"  item {i}: {n}" for i, n in new)


def t_save_as(a):
    pr = sync()
    dest = os.path.abspath(os.path.expanduser(a["path"]))
    if not dest.endswith(".fcproj"):
        dest += ".fcproj"
    if os.path.exists(dest) and not a.get("overwrite"):
        raise FCError(f"{dest} exists; pass overwrite=true to replace it")
    pr.p["name"] = os.path.splitext(os.path.basename(dest))[0]
    write_project(dest, pr.d)
    insp = call("ui.inspect")
    set_current(dest)
    reopen(dest, seq_id=insp.get("activeSequence"), playhead=playhead_seconds())
    return f"Saved as {dest}; FilmCraft now edits that file."


def t_quit(a):
    if not app_pids():
        return "FilmCraft is not running."
    if is_up() and current_project():
        sync()
    stop_app()
    return "Saved and closed FilmCraft."


# ---------------------------------------------------------------- tools: project engine

def t_timeline(a):
    pr = sync()
    insp = call("ui.inspect")
    seq = a.get("sequence") or insp.get("activeSequence")
    out = pr.summary(seq, verbose=bool(a.get("verbose")))
    ph = playhead_seconds()
    return out + (f"\nPlayhead: {ph}s" if ph is not None else "")


def t_edit(a):
    ops = a["ops"]
    if isinstance(ops, dict):
        ops = [ops]
    pr = sync()
    insp = call("ui.inspect")
    seq = a.get("sequence") or insp.get("activeSequence")
    if seq is not None and seq not in pr.sequences():
        seq = None
    ph = playhead_seconds()
    try:
        log, seq = pr.apply(ops, seq)
    except P.EditError as e:
        raise FCError(f"{e}\nNothing was changed.")
    if seq is None and pr.sequences():
        seq = max(pr.sequences())
    write_project(current_project(), pr.d)
    reopen(current_project(), seq_id=seq, playhead=ph)
    return "\n".join(log) + "\n\n" + pr.summary(seq)


def t_effects(a):
    q = (a.get("query") or "").lower()
    kind = (a.get("kind") or "").lower()
    out = []
    for k, v in P.CATALOG.items():
        if kind and v["kind"].lower() != kind:
            continue
        if q and q not in k and q not in v["name"].lower() and q not in (v["folder"] or "").lower():
            continue
        params = ", ".join(f"{p}={json.dumps(next(iter(d.values())))}" + f" ({next(iter(d))})"
                           for p, d in v["params"].items())
        out.append(f"{k} | {v['name']} | {v['kind']} | {v['folder']}" + (f"\n    {params}" if a.get("params", True) and params else ""))
    limit = int(a.get("limit") or 40)
    more = f"\n... {len(out) - limit} more; narrow the query" if len(out) > limit else ""
    return f"{len(out)} matches\n" + "\n".join(out[:limit]) + more


def t_goto(a):
    tc = goto(a["time"])
    return f"playhead at {tc} ({playhead_seconds()}s)"


def region_hash(src, crop):
    x, y, w, h = crop
    r = run([FFMPEG, "-v", "error", "-i", src, "-vf", f"crop={w}:{h}:{x}:{y}", "-f", "md5", "-"])
    return r.stdout.strip()


def settled_screenshot(timeout=4.0, crop=None, changed_from=None, change_wait=1.5):
    """Screenshot once the monitor stops changing (decoding a new spot can take a moment).
    With `crop`, only that region counts; with `changed_from` (a region hash), first wait up to
    `change_wait` seconds for the picture to differ from it, so a stale frame is not taken as settled."""
    import hashlib
    prev, start = None, time.time()
    while True:
        pause(0.25)
        src, scale, _ = screenshot_png()
        if crop:
            h = region_hash(src, crop)
        else:
            with open(src, "rb") as f:
                h = hashlib.md5(f.read()).hexdigest()
        waiting = changed_from and h == changed_from and time.time() - start < change_wait
        if not waiting and (h == prev or time.time() - start > timeout):
            return src, scale, h
        prev = h


def fit_rect(area, aspect):
    """The picture inside a monitor area shown in Fit mode."""
    x, y, w, h = area
    if w / h > aspect:
        pw = int(h * aspect)
        return [x + (w - pw) // 2, y, pw, h]
    ph = int(w / aspect)
    return [x, y + (h - ph) // 2, w, ph]


def program_crop(scale):
    panel = element("panel.Program")
    tcel = element("program.timecode")
    if not panel:
        raise FCError("Program monitor is not visible")
    x, y, w, h = panel["rect"]
    top = y + 28  # skip the panel's header strip
    bottom = (tcel["rect"][1] - 8) if tcel else y + h * 0.75
    return [int(v * scale) for v in (x, top, w, bottom - top)]


def t_frames(a):
    os.makedirs(WORK, exist_ok=True)
    times = a.get("times")
    if not times:
        pr = read_project_file()
        _, s = pr.seq(call("ui.inspect").get("activeSequence"))
        total = max((pr.end(t) for _, t in pr.all_tracks(s)), default=0) / TICKS_PER_SECOND
        n = int(a.get("count") or 8)
        times = [round(total * (i + 0.5) / n, 2) for i in range(n)]
    for f in glob.glob(os.path.join(WORK, "frame_*.png")):
        os.remove(f)
    labels = []
    try:
        pr = read_project_file()
        _, s = pr.seq(call("ui.inspect").get("activeSequence"))
        aspect = s["settings"]["width"] / s["settings"]["height"]
    except Exception:
        aspect = None
    src, scale, _ = screenshot_png()
    crop = program_crop(scale)
    if aspect:
        crop = fit_rect(crop, aspect)
    last = None
    for i, t in enumerate(times):
        goto(t)
        src, scale, last = settled_screenshot(crop=crop, changed_from=last)
        x, y, w, h = crop
        run([FFMPEG, "-v", "error", "-y", "-i", src, "-vf", f"crop={w}:{h}:{x}:{y},scale=" + ("480:-2" if w >= h else "-2:480"),
             os.path.join(WORK, f"frame_{i:03d}.png")])
        labels.append(f"{i + 1}: {t}s")
    cols = min(4, len(times))
    rows = (len(times) + cols - 1) // cols
    out = os.path.join(WORK, "frames.jpg")
    run([FFMPEG, "-v", "error", "-y", "-start_number", "0", "-i", os.path.join(WORK, "frame_%03d.png"),
         "-vf", f"tile={cols}x{rows}:padding=4", "-frames:v", "1", "-q:v", "4", out])
    return image_content(out, "Program monitor frames, left to right, top to bottom: " + ", ".join(labels))


def set_field(el_id, text):
    call("ui.click", {"id": el_id})
    call("ui.key", {"key": "Cmd+A"})
    call("ui.type", {"text": text})
    call("ui.key", {"key": "Enter"})


def t_export(a):
    dest = os.path.abspath(os.path.expanduser(a["path"]))
    folder, base = os.path.split(dest)
    name, ext = os.path.splitext(base)
    if ext.lower() not in ("", ".mp4"):
        raise FCError("only .mp4 (H.264) export is wired up")
    out = os.path.join(folder, name + ".mp4")
    if os.path.exists(out):
        if not a.get("overwrite"):
            raise FCError(f"{out} exists; pass overwrite=true to replace it")
        os.remove(out)
    os.makedirs(folder, exist_ok=True)
    sync()
    call("ui.click", {"id": "header.mode.export"})
    pause(0.8)
    set_field("export.fileName", name)
    set_field("export.location", folder)
    call("ui.click", {"id": "export.button"})
    deadline = time.time() + float(a.get("timeout", 1800))
    last, stable = -1, 0
    while time.time() < deadline:
        pause(1)
        if os.path.exists(out):
            size = os.path.getsize(out)
            stable = stable + 1 if size == last and size > 0 else 0
            last = size
            if stable >= 3:
                probe = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out],
                                       capture_output=True, text=True)
                if probe.returncode == 0 and probe.stdout.strip():
                    break
    else:
        call("ui.click", {"id": "header.mode.edit"})
        raise FCError(f"export did not finish within the timeout; check the Export screen ({out})")
    call("ui.click", {"id": "header.mode.edit"})
    info = run([FFPROBE, "-v", "error", "-show_entries", "format=duration,size:stream=codec_type,codec_name,width,height",
                "-of", "compact", out]).stdout
    return f"Exported {out}\n{info}"


def t_review(a):
    path = os.path.abspath(os.path.expanduser(a["path"]))
    if not os.path.exists(path):
        raise FCError(f"{path} does not exist")
    os.makedirs(WORK, exist_ok=True)
    dur = float(run([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]).stdout.strip())
    n = int(a.get("count") or 12)
    cols = min(4, n)
    rows = (n + cols - 1) // cols
    sheet = os.path.join(WORK, "review.jpg")
    run([FFMPEG, "-v", "error", "-y", "-i", path, "-vf",
         f"fps={n}/{dur},scale=400:-2,tile={cols}x{rows}:padding=4", "-frames:v", "1", "-q:v", "4", sheet])
    times = [round(dur * (i + 0.5) / n, 1) for i in range(n)]
    notes = [f"{os.path.basename(path)}: {round(dur, 2)}s. Frames at about " + ", ".join(f"{t}s" for t in times)]
    has_audio = "audio" in run([FFPROBE, "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", path]).stdout
    if has_audio:
        r = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-i", path, "-af", "ebur128=peak=true,silencedetect=n=-45dB:d=1",
                            "-f", "null", "-"], capture_output=True, text=True, timeout=900)
        err = r.stderr
        summ = err[err.rfind("Summary:"):] if "Summary:" in err else ""
        integ = next((l.strip() for l in summ.splitlines() if l.strip().startswith("I:")), "")
        peak = next((l.strip() for l in summ.splitlines() if l.strip().startswith("Peak:")), "")
        silences = [l.split("silence_start:")[1].strip() for l in err.splitlines() if "silence_start" in l]
        notes.append(f"Loudness {integ} (aim for about -14 LUFS for web), true peak {peak}.")
        notes.append(f"Silences over 1s: {len(silences)}" + (f" starting at {', '.join(s[:7] for s in silences[:15])}s" if silences else ""))
    else:
        notes.append("No audio stream.")
    return image_content(sheet, "\n".join(notes))


def look_sources(a):
    """Test frames for looks: given image/video files, else a frame from each clip of the sequence."""
    files = [os.path.abspath(os.path.expanduser(f)) for f in (a.get("frames") or [])]
    if not files:
        path = current_project()
        if not path:
            raise FCError("give `frames` (images or videos), or open a project first")
        p = P.Project(json.load(open(path)))
        _, s = p.seq(a.get("sequence"))
        seen = set()
        for c in p.video_clips(s):
            it = p.p["items"].get(str(c["item"]), {})
            mp = P.Project.media_path(it) if "Media" in it.get("kind", {}) else None
            if mp and mp not in seen and os.path.exists(mp):
                seen.add(mp)
                files.append((mp, P.sec(c["source_in"]) + P.sec(c["duration"]) * c.get("speed", 1) / 2))
        if not files:
            raise FCError("the sequence has no video clips with media on disk; pass `frames`")
    out = []
    for i, f in enumerate(files[:8]):
        src, t = f if isinstance(f, tuple) else (f, a.get("time", 1.0))
        if src.lower().endswith((".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp")):
            out.append(src)
        else:
            img = os.path.join(WORK, "looks", f"src_{i}.png")
            looks.grab_frame(src, t, img, width=480)
            out.append(img)
    return out


def t_look(a):
    base = os.path.abspath(os.path.expanduser(a.get("dir") or P.LOOKS_DIR))
    os.makedirs(os.path.join(WORK, "looks"), exist_ok=True)
    os.makedirs(base, exist_ok=True)
    recipes = a.get("looks") or {}
    cubes, names = [None], ["original"]
    for name, r in recipes.items():
        if isinstance(r, str):  # an existing .cube path, or the name of a saved look
            path = os.path.expanduser(r) if r.endswith(".cube") else os.path.join(base, r + ".cube")
            if not os.path.exists(path):
                raise FCError(f"no LUT {path}")
        else:
            path = looks.write_cube(r, os.path.join(base, name + ".cube"), size=int(a.get("size") or 33))
            with open(os.path.join(base, name + ".json"), "w") as fh:
                json.dump(r, fh, indent=1)
        cubes.append(path)
        names.append(name)
    if len(cubes) == 1:
        saved = sorted(f[:-5] for f in os.listdir(base) if f.endswith(".cube"))
        raise FCError(f"give `looks`. Saved looks in {base}: {saved}")
    imgs = look_sources(a)
    grid = os.path.join(WORK, "looks", "grid.jpg")
    table = looks.grid(imgs, cubes, grid, workdir=os.path.join(WORK, "looks", "cells"))
    lines = [f"Rows: {', '.join(names)}. Columns: {len(imgs)} test frames. LUTs in {base}.",
             "Per cell: mean luma, low-high luma range (10th-90th percentile, 0-255), mean saturation."]
    for n, row in zip(names, table):
        lines.append(f"{n:14} " + " | ".join(f"{c['luma']:.0f} {c['black']:.0f}-{c['white']:.0f} s{c['sat']:.1f}" for c in row))
    lines.append('Apply to the edit with filmcraft_edit {"op":"look","lut":"<name>.cube path"}.')
    return image_content(grid, "\n".join(lines))


# ---------------------------------------------------------------- tools: UI

def t_screenshot(a):
    src, scale, res = screenshot_png()
    os.makedirs(WORK, exist_ok=True)
    out = os.path.join(WORK, "shot.jpg")
    width = int(round(res["width"] / scale))
    run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "80", "--resampleWidth", str(width), src, "--out", out])
    return image_content(out, f"Screenshot at {width}x{int(round(res['height'] / scale))} points: "
                              "pixel coordinates here equal click coordinates.")


def t_elements(a):
    els = elements()
    q = (a.get("filter") or "").lower()
    if q:
        els = [e for e in els if q in e.get("id", "").lower() or q in (e.get("label") or "").lower()]
    limit = int(a.get("limit") or 300)
    lines = []
    for e in els[:limit]:
        x, y, w, h = e["rect"]
        flag = "" if e.get("enabled", True) else " [disabled]"
        lines.append(f"{e['id']} | {e.get('label', '')} | center {x + w / 2:.0f},{y + h / 2:.0f} | rect {x:.0f},{y:.0f},{w:.0f},{h:.0f}{flag}")
    more = f"\n... {len(els) - limit} more (use filter)" if len(els) > limit else ""
    return f"{len(els)} elements\n" + "\n".join(lines) + more


def t_click(a):
    p = target(a)
    if a.get("button"):
        p["button"] = a["button"]
    for _ in range(2 if a.get("double") else 1):
        call("ui.click", p)
    return "clicked " + json.dumps(p)


def t_drag(a):
    p = {"from": target(a, "from_"), "to": target(a, "to_")}
    call("ui.drag", p)
    return "dragged " + json.dumps(p)


def t_hover(a):
    call("ui.move", target(a))
    return "ok"


def t_scroll(a):
    p = target(a)
    p["dx"] = float(a.get("dx") or 0)
    p["dy"] = float(a.get("dy") or 0)
    call("ui.scroll", p)
    return "ok"


def t_key(a):
    keys = a.get("keys") or []
    if isinstance(keys, str):
        keys = [keys]
    if not keys:
        raise FCError("give `keys`, e.g. [\"Space\"] or [\"Cmd+K\"]")
    for k in keys:
        call("ui.key", {"key": k})
    return "pressed " + ", ".join(keys)


def t_type(a):
    call("ui.type", {"text": a["text"]})
    return "typed"


def t_state(a):
    s = call("ui.inspect")
    if a.get("full"):
        return json.dumps(s, indent=1)
    pb = s.get("playback") or {}
    src = s.get("sourcePlayback") or {}
    ph = s.get("playhead")
    return json.dumps({
        "project": current_project(),
        "activeSequence": s.get("activeSequence"),
        "playhead_seconds": round(ph / TICKS_PER_SECOND, 3) if isinstance(ph, (int, float)) else ph,
        "playing": pb.get("playing"),
        "selection": s.get("selection"),
        "dialog": s.get("dialog"),
        "keyboardFocus": s.get("keyboardFocus"),
        "source_playhead_seconds": round((src.get("playhead") or 0) / TICKS_PER_SECOND, 3),
    }, indent=1)


def t_call(a):
    return json.dumps(call(a["method"], a.get("params") or {}), indent=1)


# ---------------------------------------------------------------- tool table

POINT = {"type": "number"}
SEQ = {"type": "integer", "description": "sequence item id (default: the one open in the timeline)"}
EDIT_DOC = """Change the edit by operations on the project file, then FilmCraft reopens on it (takes ~3s).
All times are seconds. Clips, items and transitions are referred to by the ids filmcraft_timeline prints.
A media `item` can be an item id, a file name or a unique part of it. Ops run in order; if one fails nothing changes.

Ops:
- {"op":"append","items":[item, {"item":item,"in":2,"out":7}],"track":"V1"}  back to back at the end of a track. Video with sound also gets linked audio on the matching A track. Creates a sequence if there is none.
- {"op":"place","item":item,"track":"V2","start":12.5,"in":0,"out":4}  at an exact time; overwrites what is there. Audio files go on A tracks (e.g. music on "A2").
- {"op":"delete","clip":id,"ripple":true}  ripple closes the gap (default true). Linked audio goes too.
- {"op":"move","clip":id,"start":8.0,"track":"V2"}
- {"op":"trim","clip":id,"in":1.5,"out":4.0,"ripple":true}  in/out are seconds into the source media.
- {"op":"split","clip":id,"at":12.0}  at a sequence time.
- {"op":"speed","clip":id,"speed":0.5}
- {"op":"add_effect","clip":id,"effect":"gaussian_blur","params":{"blurriness":20}}  see filmcraft_effects for ids and params.
- {"op":"set_params","clip":id,"effect":"opacity","params":{"opacity":{"keyframes":[[0,0],[1,100]]}}}  keyframe times are seconds from the clip start. Built-in effects: motion (position [x,y], scale, rotation, anchor), opacity (opacity, blend), time_remap; audio clips: volume (level dB), panner (balance).
- {"op":"remove_effect","clip":id,"effect":"gaussian_blur"}
- {"op":"frame","mode":"fill"|"fit","clips":"all"|[ids],"zoom":1.0,"x":0,"y":0}  scale clips to fill the sequence frame (e.g. landscape footage in a 9:16 story) or fit inside it; x/y shift the framing in pixels.
- {"op":"look","lut":"~/Movies/FilmCraft/Looks/golden-35.cube","clips":"all"|[ids],"intensity":100}  grade with a .cube: it is embedded in the project and set as the Creative look of Color Grading (lumetri), which is added if missing. "lut" can also be a look recipe (see filmcraft_look) with a "name"; "lut":"" clears it; "prune":true drops library LUTs no clip uses. Titles are skipped. A plain path in lumetri look_lut/input_lut does nothing: FilmCraft only reads "lib:<id>" LUTs.
- {"op":"transition","between":[clipA,clipB],"effect":"cross_dissolve","duration":1}  or {"op":"transition","clip":id,"at":"start"|"end",...}
- {"op":"fade","clip":id,"in":1,"out":1.5}  video fades through black, audio fades with constant power.
- {"op":"remove_transition","id":id}
- {"op":"title","text":"GOLDEN HOUR","start":2,"duration":3,"track":"V2","position":"center"|"top"|"lower_third"|"bottom"|[x,y],"size":48,"color":"#ffffff","font":"Inter","style":"Bold","shadow":true,"background":"#000000"}
- {"op":"volume","clip":id,"db":-12}  audio level (a video clip id adjusts its linked audio).
- {"op":"track","track":"A2","muted":true,"db":-6}  also solo, locked, enabled.
- {"op":"create_sequence","name":"Cut 2","like":item}  or width/height/fps.
- {"op":"rename","name":"Final"}"""

LOOK_DOC = """Design color looks (filters): each look recipe becomes a 3D LUT (.cube, 33 points) saved in
~/Movies/FilmCraft/Looks with its recipe .json, then a before/after grid is returned: one row per look,
one column per test frame (default: a frame from each clip in the open sequence), with luma and saturation
stats. Iterate on the recipe until it holds up on every frame, especially skin, night and bright sky.
The .cube files also load in DaVinci Resolve, Premiere Pro and Final Cut Pro.
Apply to the edit with filmcraft_edit {"op":"look","lut":".../name.cube","clips":"all"}.

Recipe keys (all optional; 0..1 display RGB). Order: exposure, white balance, mixer, CDL, contrast, hue ranges,
saturation, split toning, skin protection, fade, mix.
  exposure (stops), temperature/tint (-100..100), mixer (3x3 rows), slope/offset/power (ASC CDL, number or [r,g,b]),
  contrast (-1..1 S-curve) with pivot (default 0.45), hues [{"hue":deg,"width":deg,"shift":deg,"sat":x,"lum":+-}],
  saturation (x), vibrance (0..1), shadows/highlights {"color":"#hex","amount":0..1}, balance (-1..1),
  protect_skin (0..1 keeps skin hues natural), fade (0..0.3 lifted blacks), white (max white e.g. 0.95), mix (0..1).
Example warm film: {"temperature":32,"contrast":0.45,"shadows":{"color":"#2c3f47","amount":0.28},
  "highlights":{"color":"#ffbe6e","amount":0.38},"hues":[{"hue":120,"width":55,"shift":-22,"sat":0.75}],"fade":0.05,"protect_skin":0.3}
A value that names a saved look or a .cube path reuses it instead of a recipe.
HDR footage (iPhone HLG): FilmCraft tone maps it a little brighter than the default frame grab, so export the
edit with no look first and pass that export as `frames` (with `time`) to design on exactly what FilmCraft grades."""

TOOLS = {
    "filmcraft_launch": (t_launch, "Open FilmCraft under control on a project file. Give `project` (a .fcproj path; created if missing) and/or media `files` to import. With no project a new one is made in ~/Movies/FilmCraft. Returns the project summary.", {
        "project": {"type": "string", "description": ".fcproj path to open or create"},
        "files": {"type": "array", "items": {"type": "string"}, "description": "media files to import (a .fcproj here is treated as the project)"},
        "name": {"type": "string", "description": "name for a new project"},
        "demo": {"type": "boolean", "description": "open the built-in demo instead (no project file)"},
    }, []),
    "filmcraft_timeline": (t_timeline, "Save and read the project: media items, sequences, every clip on every track with times, source in-points, links, titles, effects with changed params, and transitions. Call this before editing and after.", {
        "sequence": SEQ, "verbose": {"type": "boolean", "description": "show all params of added effects"},
    }, []),
    "filmcraft_edit": (t_edit, EDIT_DOC, {
        "ops": {"type": "array", "items": {"type": "object"}}, "sequence": SEQ,
    }, ["ops"]),
    "filmcraft_import": (t_import, "Import media files into the open project (FilmCraft reopens). Returns the new item ids.", {
        "files": {"type": "array", "items": {"type": "string"}},
    }, ["files"]),
    "filmcraft_effects": (t_effects, "Search the catalog of FilmCraft effects and transitions: ids, names, kind (Video/Audio/Transition) and every parameter with its default and type.", {
        "query": {"type": "string", "description": "part of an id, name or folder, e.g. blur, color, echo, wipe"},
        "kind": {"type": "string", "enum": ["Video", "Audio", "Transition"]},
        "params": {"type": "boolean", "description": "include parameters (default true)"},
        "limit": {"type": "integer"},
    }, []),
    "filmcraft_goto": (t_goto, "Move the playhead to a time: seconds (12.5) or timecode (00:00:12:12).", {
        "time": {"type": ["number", "string"]},
    }, ["time"]),
    "filmcraft_frames": (t_frames, "Look at the edit: grab Program monitor frames at given times (or `count` evenly spaced) into one contact sheet.", {
        "times": {"type": "array", "items": {"type": "number"}}, "count": {"type": "integer"},
    }, []),
    "filmcraft_export": (t_export, "Export the open sequence to an H.264 .mp4 (FilmCraft's own exporter) and wait for it to finish.", {
        "path": {"type": "string"}, "overwrite": {"type": "boolean"}, "timeout": {"type": "number"},
    }, ["path"]),
    "filmcraft_review": (t_review, "Review a rendered video file: contact sheet of frames, loudness (LUFS, true peak) and silences. Use after filmcraft_export to check the result.", {
        "path": {"type": "string"}, "count": {"type": "integer", "description": "frames in the sheet (default 12)"},
    }, ["path"]),
    "filmcraft_look": (t_look, LOOK_DOC, {
        "looks": {"type": "object", "description": "{name: recipe object | saved look name | .cube path}"},
        "frames": {"type": "array", "items": {"type": "string"}, "description": "test images or videos (default: one frame per clip of the open sequence)"},
        "time": {"type": "number", "description": "seconds into video `frames` to grab (default 1)"},
        "size": {"type": "integer", "description": "LUT grid size (default 33)"},
        "dir": {"type": "string", "description": "folder for the .cube and recipe files (default ~/Movies/FilmCraft/Looks)"},
        "sequence": SEQ,
    }, ["looks"]),
    "filmcraft_save_as": (t_save_as, "Save the project to a new .fcproj path and keep editing that file.", {
        "path": {"type": "string"}, "overwrite": {"type": "boolean"},
    }, ["path"]),
    "filmcraft_screenshot": (t_screenshot, "Screenshot the FilmCraft window. Image pixels are UI points, so they can be used directly as click x,y.", {}, []),
    "filmcraft_elements": (t_elements, "List visible UI elements (buttons, panels, clips, tabs) with id, label and center point. Prefer clicking by id.", {
        "filter": {"type": "string"}, "limit": {"type": "integer"},
    }, []),
    "filmcraft_click": (t_click, "Click an element by id or at x,y points. Clicks can't hold Shift/Cmd.", {
        "id": {"type": "string"}, "x": POINT, "y": POINT,
        "button": {"type": "string", "enum": ["left", "right", "middle"]}, "double": {"type": "boolean"},
    }, []),
    "filmcraft_drag": (t_drag, "Drag between two elements/points. Drops from the bin or the Effects panel onto the timeline do NOT work: use filmcraft_edit for placing media and effects.", {
        "from_id": {"type": "string"}, "from_x": POINT, "from_y": POINT,
        "to_id": {"type": "string"}, "to_x": POINT, "to_y": POINT,
    }, []),
    "filmcraft_hover": (t_hover, "Move the pointer over an element or point.", {"id": {"type": "string"}, "x": POINT, "y": POINT}, []),
    "filmcraft_scroll": (t_scroll, "Scroll over an element or point.", {"id": {"type": "string"}, "x": POINT, "y": POINT, "dx": POINT, "dy": POINT}, []),
    "filmcraft_key": (t_key, "Press keys in order, e.g. [\"Space\"], [\"Cmd+K\"], [\"I\"], [\"O\"]. Premiere-style shortcuts.", {
        "keys": {"type": "array", "items": {"type": "string"}},
    }, ["keys"]),
    "filmcraft_type": (t_type, "Type text into the focused field.", {"text": {"type": "string"}}, ["text"]),
    "filmcraft_state": (t_state, "Playhead, playing, selection, open dialog, keyboard focus, project path. full=true for the raw dump.", {
        "full": {"type": "boolean"},
    }, []),
    "filmcraft_call": (t_call, "Raw control call: ui.elements, ui.click, ui.drag, ui.move, ui.scroll, ui.key, ui.type, ui.focus, ui.set, ui.inspect, ui.screenshot.", {
        "method": {"type": "string"}, "params": {"type": "object"},
    }, ["method"]),
    "filmcraft_quit": (t_quit, "Save the project and close FilmCraft.", {}, []),
}

INSTRUCTIONS = """Controls the FilmCraft video editor.
Workflow: filmcraft_launch (project + media files) -> filmcraft_timeline -> filmcraft_edit (batch several ops per call: each call reopens FilmCraft) -> filmcraft_frames to look -> filmcraft_export -> filmcraft_review.
Use filmcraft_effects to find effect ids and parameter names before add_effect.
The UI tools (screenshot, elements, click, key, type) are for things the project engine does not cover; FilmCraft's own shortcuts work (Space play, Cmd+K cut at playhead, Cmd+Z undo).
Never open a .fcproj in FilmCraft outside these tools while editing, and avoid Cmd+S on an untitled project (macOS save window freezes control)."""


# ---------------------------------------------------------------- MCP stdio

def tool_list():
    return [{"name": n, "description": d, "inputSchema": {"type": "object", "properties": props, "required": req}}
            for n, (_, d, props, req) in TOOLS.items()]


def handle(msg):
    method = msg.get("method")
    if method == "initialize":
        return {
            "protocolVersion": (msg.get("params") or {}).get("protocolVersion", PROTOCOL_VERSION),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "filmcraft", "version": "0.2.0"},
            "instructions": INSTRUCTIONS,
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": tool_list()}
    if method == "tools/call":
        p = msg.get("params") or {}
        name = p.get("name")
        if name not in TOOLS:
            return {"content": [{"type": "text", "text": f"unknown tool {name}"}], "isError": True}
        try:
            out = TOOLS[name][0](p.get("arguments") or {})
            content = out if isinstance(out, list) else [{"type": "text", "text": str(out)}]
            return {"content": content}
        except Exception as e:  # report every failure to the model, keep serving
            return {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True}
    raise KeyError(method)


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" not in msg:
            continue
        try:
            resp = {"jsonrpc": "2.0", "id": msg["id"], "result": handle(msg)}
        except KeyError as e:
            resp = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": f"method not found: {e}"}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
