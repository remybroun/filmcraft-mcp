"""FilmCraft project (.fcproj JSON) reading and editing.

Times in the public API are seconds (floats). FilmCraft stores ticks:
254016000000 per second. Clip keyframe times are relative to the clip start.
"""

import copy
import json
import os
import re

T = 254016000000
HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = json.load(open(os.path.join(HERE, "templates.json")))
CATALOG = json.load(open(os.path.join(HERE, "effects_catalog.json")))
LOOKS_DIR = os.path.expanduser("~/Movies/FilmCraft/Looks")
BUILTIN = {"motion", "opacity", "time_remap", "volume", "channel_volume", "panner"}


class EditError(Exception):
    pass


def sec(ticks):
    return round(ticks / T, 3)


# ---------------------------------------------------------------- new project

def new_project(name):
    t = TEMPLATES
    return {
        "format": t["format"], "schema_version": t["schema_version"], "generator": t["generator"],
        "project": {
            "name": name, "settings": copy.deepcopy(t["project_settings"]),
            "root": {"id": 0, "name": name, "children": []},
            "items": {}, "next_id": 1,
        },
    }


# ---------------------------------------------------------------- the editor

class Project:
    def __init__(self, data):
        self.d = data
        self.p = data["project"]

    # ids ---------------------------------------------------------------
    def nid(self):
        n = self.p["next_id"]
        self.p["next_id"] = n + 1
        return n

    # lookups -----------------------------------------------------------
    def items(self):
        return {int(k): v for k, v in self.p["items"].items()}

    def sequences(self):
        return {i: v for i, v in self.items().items() if "Sequence" in v["kind"]}

    def seq(self, seq_id=None):
        seqs = self.sequences()
        if not seqs:
            raise EditError("the project has no sequence: use create_sequence (or append, which creates one)")
        if seq_id is None:
            seq_id = max(seqs)  # newest
        if int(seq_id) not in seqs:
            raise EditError(f"no sequence {seq_id}; sequences: {sorted(seqs)}")
        return int(seq_id), seqs[int(seq_id)]["kind"]["Sequence"]

    def frame_ticks(self, s):
        fr = s["settings"]["frame_rate"]
        return T * fr["den"] / fr["num"]

    def snap(self, s, seconds):
        f = self.frame_ticks(s)
        return int(round(round(seconds * T / f) * f))

    def resolve_item(self, ref):
        """Media item by id, exact name, path, or unique name substring."""
        items = {i: v for i, v in self.items().items() if "Media" in v["kind"]}
        if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
            i = int(ref)
            if i in items:
                return i, items[i]
            raise EditError(f"no media item {ref}")
        ref_l = str(ref).lower()
        exact = [i for i, v in items.items() if v["name"].lower() == ref_l or self.media_path(v).lower() == ref_l]
        if exact:
            return exact[0], items[exact[0]]
        sub = [i for i, v in items.items() if ref_l in v["name"].lower()]
        if len(sub) == 1:
            return sub[0], items[sub[0]]
        if not sub:
            raise EditError(f"no media item matches {ref!r}. Import it with filmcraft_import first.")
        raise EditError(f"{ref!r} matches several items: {[(i, items[i]['name']) for i in sub]}")

    @staticmethod
    def media_path(item):
        m = item["kind"]["Media"]["media"]
        return m.get("File", {}).get("path", "") if isinstance(m, dict) else ""

    @staticmethod
    def media_info(item):
        return item["kind"]["Media"]["info"]

    def track(self, s, name, create=True):
        name = name.upper()
        kind = {"V": "video_tracks", "A": "audio_tracks"}.get(name[:1])
        if not kind or not name[1:].isdigit():
            raise EditError(f"track must look like V1, V2, A1 (got {name})")
        idx = int(name[1:]) - 1
        tracks = s[kind]
        while create and len(tracks) <= idx:
            t = copy.deepcopy(TEMPLATES["video_track" if kind == "video_tracks" else "audio_track"])
            t["id"] = self.nid()
            t["name"] = ("Video " if kind == "video_tracks" else "Audio ") + str(len(tracks) + 1)
            tracks.append(t)
        if idx >= len(tracks):
            raise EditError(f"no track {name}")
        return tracks[idx]

    def all_tracks(self, s):
        return [("V%d" % (i + 1), t) for i, t in enumerate(s["video_tracks"])] + \
               [("A%d" % (i + 1), t) for i, t in enumerate(s["audio_tracks"])]

    def find_clip(self, s, clip_id):
        for tname, t in self.all_tracks(s):
            for c in t["items"]:
                if c["id"] == int(clip_id):
                    return tname, t, c
        raise EditError(f"no clip {clip_id} in this sequence")

    def linked(self, s, clip):
        """Clips sharing clip's link id (not including clip)."""
        if clip.get("link") is None:
            return []
        out = []
        for tname, t in self.all_tracks(s):
            for c in t["items"]:
                if c is not clip and c.get("link") == clip["link"]:
                    out.append((tname, t, c))
        return out

    @staticmethod
    def sort(t):
        t["items"].sort(key=lambda c: c["start"])

    @staticmethod
    def end(t):
        return max((c["start"] + c["duration"] for c in t["items"]), default=0)

    # building blocks -----------------------------------------------------
    def make_clip(self, s, item_id, item, start, src_in, dur, audio):
        c = copy.deepcopy(TEMPLATES["clip"])
        c.update({"id": self.nid(), "item": item_id, "name": item["name"], "label": item.get("label", "Violet"),
                  "start": start, "duration": dur, "source_in": src_in, "link": None})
        if audio:
            c["effects"] = copy.deepcopy(TEMPLATES["audio_effects"])
        else:
            c["effects"] = copy.deepcopy(TEMPLATES["video_effects"])
            st = s["settings"]
            v = (self.media_info(item).get("video") or {}) if "Media" in item["kind"] else {}
            mw, mh = v.get("width", st["width"]), v.get("height", st["height"])
            for e in c["effects"]:
                if e["effect"] == "motion":
                    e["params"]["anchor"] = {"value": {"Vec2": {"x": mw / 2, "y": mh / 2}}}
                    e["params"]["position"] = {"value": {"Vec2": {"x": st["width"] / 2, "y": st["height"] / 2}}}
            c["scale_to_frame"] = (mw, mh) != (st["width"], st["height"])
        return c

    def add_media_clip(self, s, ref, track, start, src_in_s=0.0, out_s=None, with_audio=True):
        """Place media at start (ticks). Video media also gets linked audio on the matching A track."""
        item_id, item = self.resolve_item(ref)
        info = self.media_info(item)
        total = info["duration"]
        src_in = self.snap(s, src_in_s or 0)
        src_out = self.snap(s, out_s) if out_s is not None else total
        src_out = min(src_out, total)
        if src_out <= src_in:
            raise EditError(f"empty range for {item['name']}: in {src_in_s}s out {out_s}s (media is {sec(total)}s)")
        dur = src_out - src_in
        has_v, has_a = bool(info.get("video")), bool(info.get("audio_streams"))
        made = []
        if track.upper().startswith("V"):
            if not has_v:
                raise EditError(f"{item['name']} has no video; put it on an A track")
            vc = self.make_clip(s, item_id, item, start, src_in, dur, audio=False)
            self.overwrite(self.track(s, track), start, start + dur)
            self.track(s, track)["items"].append(vc)
            made.append(vc)
            if has_a and with_audio:
                atn = "A" + track[1:]
                ac = self.make_clip(s, item_id, item, start, src_in, dur, audio=True)
                link = self.nid()
                vc["link"] = ac["link"] = link
                self.overwrite(self.track(s, atn), start, start + dur)
                self.track(s, atn)["items"].append(ac)
                made.append(ac)
        else:
            if not has_a:
                raise EditError(f"{item['name']} has no audio")
            ac = self.make_clip(s, item_id, item, start, src_in, dur, audio=True)
            self.overwrite(self.track(s, track), start, start + dur)
            self.track(s, track)["items"].append(ac)
            made.append(ac)
        for _, t in self.all_tracks(s):
            self.sort(t)
        return made

    def overwrite(self, t, a, b):
        """Clear [a,b) on a track, trimming or splitting clips that overlap."""
        keep = []
        for c in t["items"]:
            cs, ce = c["start"], c["start"] + c["duration"]
            if ce <= a or cs >= b:
                keep.append(c)
                continue
            sp = c.get("speed", 1.0) or 1.0
            if cs < a:
                left = copy.deepcopy(c)
                left["duration"] = a - cs
                keep.append(left)
            if ce > b:
                right = copy.deepcopy(c)
                if cs < a:
                    right["id"] = self.nid()
                right["source_in"] = c["source_in"] + int((b - cs) * sp)
                right["start"] = b
                right["duration"] = ce - b
                keep.append(right)
        t["items"] = keep

    def ripple_after(self, tracks, at, delta):
        """Shift every clip (and its transitions) starting at or after `at` by delta ticks."""
        for t in tracks:
            moved = set()
            for c in t["items"]:
                if c["start"] >= at:
                    c["start"] += delta
                    moved.add(c["id"])
            for tr in t.get("transitions", []):
                if (tr.get("to") in moved) or (tr.get("from") in moved and tr.get("to") is None):
                    tr["start"] += delta

    def drop_transitions(self, s, clip_ids):
        for _, t in self.all_tracks(s):
            t["transitions"] = [tr for tr in t.get("transitions", [])
                                if tr.get("from") not in clip_ids and tr.get("to") not in clip_ids]

    # effect parameters ---------------------------------------------------
    @staticmethod
    def coerce(kind, v, name):
        if kind == "Float":
            return {"Float": float(v)}
        if kind == "Bool":
            return {"Bool": bool(v)}
        if kind == "Choice":
            return {"Choice": int(v)}
        if kind == "Text":
            return {"Text": str(v)}
        if kind == "Vec2":
            if isinstance(v, dict):
                return {"Vec2": {"x": float(v["x"]), "y": float(v["y"])}}
            return {"Vec2": {"x": float(v[0]), "y": float(v[1])}}
        if kind == "Color":
            if isinstance(v, str) and v.startswith("#"):
                h = v.lstrip("#")
                rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
                a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
                return {"Color": rgb + [a]}
            v = [float(x) for x in v]
            return {"Color": v + [1.0] * (4 - len(v))}
        if kind == "Curve":
            return {"Curve": [[float(a), float(b)] for a, b in v]}
        raise EditError(f"don't know how to set {name} ({kind})")

    def set_params(self, s, clip, effect, params):
        e = next((x for x in clip["effects"] if x["effect"] == effect), None)
        if e is None:
            raise EditError(f"clip {clip['id']} has no {effect} effect (has {[x['effect'] for x in clip['effects']]})")
        for name, val in (params or {}).items():
            cur = e["params"].get(name)
            if cur is None:
                raise EditError(f"{effect} has no parameter {name!r}; it has {sorted(e['params'])}")
            kind = next(iter(cur["value"]))
            if isinstance(val, dict) and "keyframes" in val:
                kfs = val["keyframes"]
                if not kfs:
                    cur.pop("keyframes", None)
                    continue
                interp = val.get("interp", "Linear")
                cur["value"] = self.coerce(kind, kfs[0][1], name)
                cur["keyframes"] = [{"time": self.snap(s, k[0]), "value": self.coerce(kind, k[1], name),
                                     "interp": interp, "out_influence": 1 / 3, "in_influence": 1 / 3} for k in kfs]
            else:
                cur["value"] = self.coerce(kind, val, name)
                cur.pop("keyframes", None)

    def add_effect(self, s, clip, effect, params):
        if effect not in CATALOG:
            close = [k for k in CATALOG if effect.lower() in k or effect.lower() in CATALOG[k]["name"].lower()][:10]
            raise EditError(f"unknown effect {effect!r}. Did you mean: {close}? (use filmcraft_effects)")
        info = CATALOG[effect]
        if info["kind"] == "Transition":
            raise EditError(f"{effect} is a transition: use the transition op")
        is_audio = any(e["effect"] == "volume" for e in clip["effects"])
        if (info["kind"] == "Audio") != is_audio:
            raise EditError(f"{effect} is a {info['kind'].lower()} effect but clip {clip['id']} is {'audio' if is_audio else 'video'}")
        clip["effects"].append({"effect": effect, "enabled": True,
                                "params": {k: {"value": copy.deepcopy(v)} for k, v in info["params"].items()}})
        self.set_params(s, clip, effect, params)

    # ---------------------------------------------------------------- ops
    def apply(self, ops, seq_id=None):
        log = []
        for i, op in enumerate(ops):
            name = op.get("op")
            fn = getattr(self, "op_" + str(name), None)
            if fn is None:
                raise EditError(f"op #{i}: unknown op {name!r}. Ops: {OPS}")
            try:
                res = fn(op, op.get("sequence", seq_id))
            except EditError as e:
                raise EditError(f"op #{i} ({name}): {e}")
            except (KeyError, ValueError, TypeError, IndexError) as e:
                raise EditError(f"op #{i} ({name}): bad arguments: {e!r}")
            if isinstance(res, int):  # a created sequence becomes the default for later ops
                seq_id = res
                res = f"created sequence {res}"
            log.append(f"{name}: {res}")
        return log, seq_id

    def op_create_sequence(self, op, _):
        st = copy.deepcopy(TEMPLATES["sequence"]["settings"])
        if op.get("like"):
            _, it = self.resolve_item(op["like"])
            v = self.media_info(it).get("video") or {}
            st["width"], st["height"] = v.get("width", st["width"]), v.get("height", st["height"])
            if v.get("frame_rate"):
                st["frame_rate"] = v["frame_rate"]
        st["width"] = int(op.get("width", st["width"]))
        st["height"] = int(op.get("height", st["height"]))
        if op.get("fps"):
            f = float(op["fps"])
            st["frame_rate"] = {"num": int(round(f * 1000)), "den": 1000} if f != int(f) else {"num": int(f), "den": 1}
        fr = st["frame_rate"]
        st["preset"] = f"{st['width']}x{st['height']} {round(fr['num'] / fr['den'], 3):g}"
        sid = self.nid()
        s = copy.deepcopy(TEMPLATES["sequence"])
        s["settings"] = st
        item = {"id": sid, "name": op.get("name", f"Sequence {len(self.sequences()) + 1:02d}"), "label": "Forest",
                "kind": {"Sequence": s}, "metadata": {}, "created": sid}
        self.p["items"][str(sid)] = item
        self.p["root"]["children"].append({"Item": sid})
        for n in ("V1", "V2", "V3", "A1", "A2", "A3"):
            self.track(s, n)
        return sid

    def op_append(self, op, seq_id):
        """Append media items back to back at the end of a track."""
        if not self.sequences():
            first = op["items"][0] if isinstance(op["items"][0], (str, int)) else op["items"][0]["item"]
            seq_id = self.op_create_sequence({"like": first}, None)
        sid, s = self.seq(seq_id)
        track = op.get("track", "V1")
        out = []
        for entry in op["items"]:
            e = entry if isinstance(entry, dict) else {"item": entry}
            start = self.end(self.track(s, track))
            made = self.add_media_clip(s, e["item"], track, start, e.get("in", 0), e.get("out"), op.get("with_audio", True))
            out.append(f"{made[0]['name']} -> clip {made[0]['id']}" + (f" (+audio {made[1]['id']})" if len(made) > 1 else "")
                       + f" at {sec(made[0]['start'])}s, {sec(made[0]['duration'])}s")
        return f"sequence {sid}: " + "; ".join(out)

    def op_place(self, op, seq_id):
        """Put media at an exact time (overwrites whatever is there)."""
        sid, s = self.seq(seq_id)
        made = self.add_media_clip(s, op["item"], op.get("track", "V1"), self.snap(s, op["start"]),
                                   op.get("in", 0), op.get("out"), op.get("with_audio", True))
        return ", ".join(f"clip {c['id']} at {sec(c['start'])}s ({sec(c['duration'])}s)" for c in made)

    def op_delete(self, op, seq_id):
        sid, s = self.seq(seq_id)
        _, t, c = self.find_clip(s, op["clip"])
        group = [(t, c)] + [(lt, lc) for _, lt, lc in self.linked(s, c)]
        ids = {x["id"] for _, x in group}
        for gt, gc in group:
            gt["items"] = [x for x in gt["items"] if x["id"] != gc["id"]]
        self.drop_transitions(s, ids)
        if op.get("ripple", True):
            self.ripple_after([gt for gt, _ in group], c["start"] + c["duration"], -c["duration"])
        return f"deleted {sorted(ids)}" + (" and closed the gap" if op.get("ripple", True) else "")

    def op_move(self, op, seq_id):
        sid, s = self.seq(seq_id)
        tname, t, c = self.find_clip(s, op["clip"])
        delta = self.snap(s, op["start"]) - c["start"]
        group = [(tname, t, c)] + self.linked(s, c)
        for gn, gt, gc in group:
            dest = gt
            if op.get("track") and gc is c:
                dest = self.track(s, op["track"])
                gt["items"].remove(gc)
                dest["items"].append(gc)
            gc["start"] += delta
            self.overwrite_except(dest, gc)
        self.drop_transitions(s, {g[2]["id"] for g in group})
        for _, tt in self.all_tracks(s):
            self.sort(tt)
        return f"clip {c['id']} now at {sec(c['start'])}s"

    def overwrite_except(self, t, keep):
        others = [x for x in t["items"] if x is not keep]
        t["items"] = others
        self.overwrite(t, keep["start"], keep["start"] + keep["duration"])
        t["items"].append(keep)

    def op_trim(self, op, seq_id):
        """Set a clip's source in/out (seconds into the media). ripple=true keeps later clips butted up."""
        sid, s = self.seq(seq_id)
        tname, t, c = self.find_clip(s, op["clip"])
        group = [(tname, t, c)] + self.linked(s, c)
        sp = c.get("speed", 1.0) or 1.0
        old_end = c["start"] + c["duration"]
        new_in = self.snap(s, op["in"]) if "in" in op else c["source_in"]
        new_out = self.snap(s, op["out"]) if "out" in op else c["source_in"] + int(c["duration"] * sp)
        if new_out <= new_in:
            raise EditError("out must be after in")
        dur = int((new_out - new_in) / sp)
        for _, _, gc in group:
            gc["source_in"], gc["duration"] = new_in, dur
        if op.get("ripple", True):
            self.ripple_after([g[1] for g in group], old_end, c["start"] + dur - old_end)
        return f"clip {c['id']}: source {sec(new_in)}-{sec(new_out)}s, now {sec(dur)}s long"

    def op_split(self, op, seq_id):
        sid, s = self.seq(seq_id)
        tname, t, c = self.find_clip(s, op["clip"])
        at = self.snap(s, op["at"])
        if not c["start"] < at < c["start"] + c["duration"]:
            raise EditError(f"{op['at']}s is not inside clip {c['id']} ({sec(c['start'])}-{sec(c['start'] + c['duration'])}s)")
        group = [(tname, t, c)] + self.linked(s, c)
        new_link = self.nid() if c.get("link") is not None else None
        rights = []
        for _, gt, gc in group:
            off = at - gc["start"]
            r = copy.deepcopy(gc)
            r["id"] = self.nid()
            r["start"] = at
            r["duration"] = gc["duration"] - off
            r["source_in"] = gc["source_in"] + int(off * (gc.get("speed", 1.0) or 1.0))
            r["link"] = new_link
            for e in r["effects"]:
                for p in e["params"].values():
                    if "keyframes" in p:
                        p["keyframes"] = [dict(k, time=k["time"] - off) for k in p["keyframes"]]
            gc["duration"] = off
            for tr in gt.get("transitions", []):
                if tr.get("from") == gc["id"]:
                    tr["from"] = r["id"]
            gt["items"].append(r)
            self.sort(gt)
            rights.append(r["id"])
        return f"split at {sec(at)}s; right part is clip {rights[0]}" + (f" (+{rights[1:]})" if len(rights) > 1 else "")

    def op_speed(self, op, seq_id):
        sid, s = self.seq(seq_id)
        tname, t, c = self.find_clip(s, op["clip"])
        sp = float(op["speed"])
        group = [(tname, t, c)] + self.linked(s, c)
        old_end = c["start"] + c["duration"]
        src_len = c["duration"] * (c.get("speed", 1.0) or 1.0)
        for _, _, gc in group:
            gc["speed"] = sp
            gc["duration"] = int(src_len / sp)
            for e in gc["effects"]:
                if e["effect"] == "time_remap":
                    e["params"]["speed"] = {"value": {"Float": sp * 100}}
        if op.get("ripple", True):
            self.ripple_after([g[1] for g in group], old_end, c["start"] + c["duration"] - old_end)
        return f"clip {c['id']} at {sp}x, now {sec(c['duration'])}s"

    def op_add_effect(self, op, seq_id):
        sid, s = self.seq(seq_id)
        _, _, c = self.find_clip(s, op["clip"])
        self.add_effect(s, c, op["effect"], op.get("params"))
        return f"{op['effect']} on clip {c['id']}"

    def op_set_params(self, op, seq_id):
        sid, s = self.seq(seq_id)
        _, _, c = self.find_clip(s, op["clip"])
        self.set_params(s, c, op["effect"], op["params"])
        return f"clip {c['id']} {op['effect']}: {sorted(op['params'])}"

    def video_clips(self, s):
        for t in s["video_tracks"]:
            for c in t["items"]:
                kind = self.p["items"].get(str(c["item"]), {}).get("kind", {})
                if "Graphic" not in kind:
                    yield c

    def op_look(self, op, seq_id):
        """Embed a .cube (path, or a looks.py recipe dict) in the project and set it as the
        Creative look of Color Grading on the clips ("clips": [ids] | "all")."""
        sid, s = self.seq(seq_id)
        lut = op.get("lut", "")
        name = op.get("name")
        if isinstance(lut, dict):
            import looks
            name = name or "look"
            lut = looks.write_cube(lut, os.path.join(LOOKS_DIR, name + ".cube"))
        if lut:
            path = os.path.expanduser(lut)
            if not os.path.isfile(path):
                raise EditError(f"no such LUT file {path}")
            text = open(path).read()
            if "LUT_3D_SIZE" not in text and "LUT_1D_SIZE" not in text:
                raise EditError(f"{path} is not a .cube file")
            name = name or os.path.splitext(os.path.basename(path))[0]
            lid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "look"
            luts = self.p.setdefault("luts", [])
            luts[:] = [x for x in luts if x.get("id") != lid]
            luts.append({"id": lid, "name": name, "format": "cube", "text": text})
            ref = "lib:" + lid
        else:
            ref = ""
        targets = op.get("clips", op.get("clip", "all"))
        if targets == "all":
            clips = list(self.video_clips(s))
        else:
            clips = [self.find_clip(s, c)[2] for c in (targets if isinstance(targets, list) else [targets])]
        params = {"look_lut": ref, "look_intensity": float(op.get("intensity", 100))}
        for c in clips:
            if any(e["effect"] == "lumetri" for e in c["effects"]):
                self.set_params(s, c, "lumetri", params)
            else:
                self.add_effect(s, c, "lumetri", params)
        msg = f"{ref or 'no look'} on clips {[c['id'] for c in clips]}"
        if op.get("prune"):  # drop library LUTs no clip uses any more
            used = json.dumps(self.p["items"])
            luts = self.p.get("luts", [])
            gone = [x["id"] for x in luts if f'"lib:{x["id"]}"' not in used]
            luts[:] = [x for x in luts if x["id"] not in gone]
            msg += f"; pruned {gone}"
        return msg

    def op_frame(self, op, seq_id):
        """Scale clips to "fill" the sequence frame (crop the overflow) or "fit" it (letterbox)."""
        sid, s = self.seq(seq_id)
        mode = op.get("mode", "fill")
        if mode not in ("fill", "fit"):
            raise EditError('mode must be "fill" or "fit"')
        W, H = s["settings"]["width"], s["settings"]["height"]
        targets = op.get("clips", op.get("clip", "all"))
        clips = list(self.video_clips(s)) if targets == "all" else \
            [self.find_clip(s, c)[2] for c in (targets if isinstance(targets, list) else [targets])]
        done = []
        for c in clips:
            v = self.p["items"][str(c["item"])]["kind"].get("Media", {}).get("info", {}).get("video")
            if not v:
                continue
            w, h = v["width"], v["height"]
            fit, fill = min(W / w, H / h), max(W / w, H / h)
            want = fill if mode == "fill" else fit
            base = fit if c.get("scale_to_frame") else 1.0
            scale = round(want / base * 100 * float(op.get("zoom", 1)), 3)
            params = {"scale": scale, "position": [W / 2 + float(op.get("x", 0)), H / 2 + float(op.get("y", 0))]}
            self.set_params(s, c, "motion", params)
            done.append(f"{c['id']}:{scale}%")
        return f"{mode} {done}"

    def op_remove_effect(self, op, seq_id):
        sid, s = self.seq(seq_id)
        _, _, c = self.find_clip(s, op["clip"])
        if op["effect"] in BUILTIN:
            raise EditError("built-in effects can't be removed; set their params instead")
        before = len(c["effects"])
        c["effects"] = [e for e in c["effects"] if e["effect"] != op["effect"]]
        return f"removed {before - len(c['effects'])}"

    def op_transition(self, op, seq_id):
        """Transition between two adjacent clips (between=[a,b]) or at one clip's start/end (clip, at)."""
        sid, s = self.seq(seq_id)
        eff = op.get("effect")
        dur = self.snap(s, op.get("duration", 1.0))
        if "between" in op:
            ta, t, a = self.find_clip(s, op["between"][0])
            _, t2, b = self.find_clip(s, op["between"][1])
            if t2 is not t:
                raise EditError("the two clips are on different tracks")
            cut = a["start"] + a["duration"]
            if abs(cut - b["start"]) > self.frame_ticks(s):
                raise EditError(f"clips {a['id']} and {b['id']} don't touch (cut at {sec(cut)}s, next starts {sec(b['start'])}s)")
            spec = {"from": a["id"], "to": b["id"], "align": "CenterAtCut", "start": cut - dur // 2}
        else:
            ta, t, c = self.find_clip(s, op["clip"])
            if op.get("at", "start") == "start":
                spec = {"from": None, "to": c["id"], "align": "StartAtCut", "start": c["start"]}
            else:
                spec = {"from": c["id"], "to": None, "align": "EndAtCut", "start": c["start"] + c["duration"] - dur}
        audio = ta.startswith("A")
        eff = eff or ("constant_power" if audio else "cross_dissolve")
        if eff not in CATALOG or CATALOG[eff]["kind"] != "Transition":
            close = [k for k, v in CATALOG.items() if v["kind"] == "Transition" and eff.lower() in k][:10]
            raise EditError(f"unknown transition {eff!r}; similar: {close}")
        t["transitions"] = [x for x in t.get("transitions", []) if not (x.get("from") == spec["from"] and x.get("to") == spec["to"])]
        tr = {"id": self.nid(), "effect": {"effect": eff, "enabled": True, "params": {}}, "duration": dur, "reverse": False}
        tr.update(spec)
        t["transitions"].append(tr)
        return f"{eff} ({sec(dur)}s) id {tr['id']}"

    def op_remove_transition(self, op, seq_id):
        sid, s = self.seq(seq_id)
        n = 0
        for _, t in self.all_tracks(s):
            before = len(t.get("transitions", []))
            t["transitions"] = [x for x in t.get("transitions", []) if x["id"] != int(op["id"])]
            n += before - len(t["transitions"])
        return f"removed {n}"

    def op_fade(self, op, seq_id):
        """Fade a clip in and/or out (video: dissolve from/to black; audio: constant power)."""
        res = []
        for at, key in (("start", "in"), ("end", "out")):
            if op.get(key):
                res.append(self.op_transition({"clip": op["clip"], "at": at, "duration": op[key],
                                               "effect": op.get("effect")}, seq_id))
        return "; ".join(res) or "nothing to do (give in and/or out seconds)"

    def op_title(self, op, seq_id):
        """Add a text title as a Graphic clip."""
        sid, s = self.seq(seq_id)
        st = s["settings"]
        gid = self.nid()
        self.p["items"][str(gid)] = {"id": gid, "name": op.get("name", op["text"][:40]), "label": "Rose",
                                     "kind": {"Graphic": {"width": st["width"], "height": st["height"], "rate": st["frame_rate"]}},
                                     "metadata": {}, "created": gid}
        self.p["root"]["children"].append({"Item": gid})
        start = self.snap(s, op.get("start", 0))
        dur = self.snap(s, op.get("duration", 3))
        c = copy.deepcopy(TEMPLATES["clip"])
        c.update({"id": self.nid(), "item": gid, "name": self.p["items"][str(gid)]["name"], "label": "Rose",
                  "start": start, "duration": dur, "source_in": 0, "link": None,
                  "effects": copy.deepcopy(TEMPLATES["video_effects"])})
        for e in c["effects"]:
            if e["effect"] == "motion":
                e["params"]["anchor"] = e["params"]["position"] = {"value": {"Vec2": {"x": st["width"] / 2, "y": st["height"] / 2}}}
        gt = copy.deepcopy(TEMPLATES["graphic_text"])
        gt["layer"] = {"uid": 1}
        c["effects"].append(gt)
        W, H = st["width"], st["height"]
        size = op.get("size", round(H * 0.09))
        pos = op.get("position", "center")
        if isinstance(pos, str):
            y = {"center": H / 2, "top": H * 0.15, "lower_third": H * 0.78, "bottom": H * 0.88}.get(pos)
            if y is None:
                raise EditError("position must be [x,y] or one of center, top, lower_third, bottom")
            pos = [W / 2, y + size * 0.35]  # text position is the baseline
        params = {"text": op["text"], "size": size, "position": pos,
                  "align": {"left": 0, "center": 1, "right": 2}[op.get("align", "center")]}
        if op.get("color"):
            params["fill_color"] = op["color"]
        if op.get("font"):
            params["font"] = op["font"]
        if op.get("style"):
            params["font_style"] = op["style"]
        if op.get("shadow"):
            params["shadow"] = True
        if op.get("background"):
            params["background"] = True
            if isinstance(op["background"], str):
                params["background_color"] = op["background"]
        if op.get("stroke"):
            params["stroke"] = True
        params.update(op.get("params", {}))
        self.set_params(s, c, "graphic_text", params)
        t = self.track(s, op.get("track", "V2"))
        self.overwrite(t, start, start + dur)
        t["items"].append(c)
        self.sort(t)
        return f"title clip {c['id']} on {op.get('track', 'V2')} {sec(start)}-{sec(start + dur)}s"

    def op_volume(self, op, seq_id):
        """Set an audio clip's level in dB (or a video clip's linked audio)."""
        sid, s = self.seq(seq_id)
        tname, t, c = self.find_clip(s, op["clip"])
        targets = [c] if tname.startswith("A") else [lc for ln, _, lc in self.linked(s, c) if ln.startswith("A")]
        if not targets:
            raise EditError(f"clip {c['id']} has no audio")
        for a in targets:
            self.set_params(s, a, "volume", {"level": op["db"]})
        return f"{[a['id'] for a in targets]} at {op['db']} dB"

    def op_track(self, op, seq_id):
        """Mute/solo/lock/hide a track or set its volume."""
        sid, s = self.seq(seq_id)
        t = self.track(s, op["track"])
        for k in ("muted", "solo", "locked", "enabled"):
            if k in op:
                t[k] = bool(op[k])
        if "db" in op:
            t["volume_db"] = float(op["db"])
        return f"{op['track']} updated"

    def op_rename(self, op, seq_id):
        sid, s = self.seq(seq_id)
        self.p["items"][str(sid)]["name"] = op["name"]
        return f"sequence {sid} renamed"

    # ---------------------------------------------------------------- summary
    def summary(self, seq_id=None, verbose=False):
        lines = [f"Project: {self.p['name']}"]
        media = [(i, v) for i, v in sorted(self.items().items()) if "Media" in v["kind"]]
        lines.append("Media:")
        for i, v in media:
            inf = self.media_info(v)
            vid = inf.get("video")
            fr = vid and vid.get("frame_rate")
            desc = f"{vid['width']}x{vid['height']} {round(fr['num'] / fr['den'], 2):g}fps" if vid else "audio only"
            if vid and inf.get("audio_streams"):
                desc += " +audio"
            lines.append(f"  item {i}: {v['name']} ({sec(inf['duration'])}s, {desc})")
        seqs = self.sequences()
        if not seqs:
            lines.append("No sequences yet.")
            return "\n".join(lines)
        lines.append("Sequences: " + ", ".join(f"{i} {v['name']}" for i, v in seqs.items()))
        sid, s = self.seq(seq_id)
        st = s["settings"]
        fr = st["frame_rate"]
        total = max((self.end(t) for _, t in self.all_tracks(s)), default=0)
        lines.append(f"Sequence {sid} '{seqs[sid]['name']}': {st['width']}x{st['height']} {round(fr['num'] / fr['den'], 3):g}fps, {sec(total)}s")
        for tname, t in self.all_tracks(s):
            flags = [k for k in ("muted", "solo", "locked") if t.get(k)] + ([] if t.get("enabled", True) else ["hidden"])
            if not t["items"] and not flags:
                continue
            lines.append(f"  {tname}{' [' + ','.join(flags) + ']' if flags else ''}{' vol ' + str(t['volume_db']) + 'dB' if t.get('volume_db') else ''}:")
            for c in t["items"]:
                item = self.p["items"].get(str(c["item"]), {})
                extra = []
                if c.get("speed", 1.0) != 1.0:
                    extra.append(f"speed {c['speed']}x")
                if c.get("link") is not None:
                    extra.append(f"link {c['link']}")
                if "Graphic" in item.get("kind", {}):
                    txt = next((e["params"]["text"]["value"]["Text"] for e in c["effects"] if e["effect"] == "graphic_text"), "")
                    extra.append(f'title "{txt}"')
                fx = []
                for e in c["effects"]:
                    if e["effect"] in BUILTIN or e["effect"] == "graphic_text":
                        changed = self.changed_params(e)
                        if changed:
                            fx.append(f"{e['effect']}({changed})")
                    else:
                        shown = self.changed_params(e) if not verbose else ", ".join(
                            f"{k}={json.dumps(next(iter(v['value'].values())))}" for k, v in e["params"].items())
                        fx.append(f"{e['effect']}{'' if e.get('enabled', True) else ' [off]'}({shown})")
                if fx:
                    extra.append("fx: " + ", ".join(fx))
                lines.append(f"    clip {c['id']}: {sec(c['start'])}-{sec(c['start'] + c['duration'])}s "
                             f"src {sec(c['source_in'])}s  {c['name'][:60]}" + (f"  [{'; '.join(extra)}]" if extra else ""))
            for tr in t.get("transitions", []):
                lines.append(f"    transition {tr['id']}: {tr['effect']['effect']} {sec(tr['start'])}s +{sec(tr['duration'])}s "
                             f"({tr.get('from')} -> {tr.get('to')})")
        return "\n".join(lines)

    def changed_params(self, e):
        defaults = {}
        if e["effect"] in CATALOG:
            defaults = CATALOG[e["effect"]]["params"]
        elif e["effect"] == "graphic_text":
            defaults = {k: v["value"] for k, v in TEMPLATES["graphic_text"]["params"].items()}
        out = []
        for k, v in e["params"].items():
            if e["effect"] == "motion" and k in ("anchor", "position") and "keyframes" not in v:
                continue
            val = v["value"]
            if "keyframes" in v:
                out.append(f"{k}: {len(v['keyframes'])} keyframes")
            elif defaults.get(k) != val:
                inner = next(iter(val.values()))
                out.append(f"{k}={json.dumps(inner)}")
        return ", ".join(out)


OPS = sorted(n[3:] for n in dir(Project) if n.startswith("op_"))
