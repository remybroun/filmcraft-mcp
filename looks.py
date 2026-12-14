"""Look recipes -> 3D LUT (.cube), plus helpers to preview and measure looks with ffmpeg.

A recipe is a dict. Every key is optional; values are display-referred (0..1 RGB, Rec.709 luma).
Processing order:
  exposure -> white balance -> channel mixer -> ASC CDL (slope/offset/power) -> contrast (S-curve)
  -> hue/sat by hue range -> saturation/vibrance -> split toning -> fade/roll-off -> mix

  exposure        stops, e.g. 0.3
  temperature     -100..100 (warm +), tint -100..100 (magenta +)
  mixer           3x3 matrix rows for R,G,B output, e.g. [[1,0,0],[0,1,0],[0,0.1,0.9]]
  slope/offset/power  ASC CDL, number or [r,g,b]
  contrast        -1..1 S-curve strength around `pivot` (default 0.45)
  hues            list of {"hue":deg,"width":deg,"shift":deg,"sat":x,"lum":+-} e.g. pull greens to teal
  saturation      multiplier (1 = unchanged); vibrance 0..1 boosts muted colors more
  shadows / highlights   {"color":"#hex" or [r,g,b], "amount":0..1} split toning
  balance         -1..1 moves the split between shadow and highlight toning
  fade            0..0.3 lifts blacks (matte look); white  max output white, e.g. 0.95
  protect_skin    0..1 keep skin-tone hues close to their original colour
  mix             0..1 blend with the original (default 1)
"""

import colorsys
import math
import os
import shutil
import subprocess

FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
LUMA = (0.2126, 0.7152, 0.0722)


def _rgb3(v):
    if isinstance(v, (int, float)):
        return [float(v)] * 3
    if isinstance(v, str):
        h = v.lstrip("#")
        return [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    return [float(x) for x in v]


def _clamp(x):
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def _luma(r, g, b):
    return LUMA[0] * r + LUMA[1] * g + LUMA[2] * b


def _smooth(x):
    return x * x * (3 - 2 * x)


class Look:
    def __init__(self, recipe):
        r = dict(recipe or {})
        self.r = r
        self.exposure = 2 ** float(r.get("exposure", 0))
        t = float(r.get("temperature", 0)) / 100
        ti = float(r.get("tint", 0)) / 100
        self.wb = (1 + 0.18 * t + 0.04 * ti, 1 - 0.08 * ti, 1 - 0.18 * t + 0.04 * ti)
        self.mixer = r.get("mixer")
        self.slope = _rgb3(r.get("slope", 1))
        self.offset = _rgb3(r.get("offset", 0))
        self.power = _rgb3(r.get("power", 1))
        self.contrast = float(r.get("contrast", 0))
        self.pivot = float(r.get("pivot", 0.45))
        self.hues = r.get("hues") or []
        self.sat = float(r.get("saturation", 1))
        self.vib = float(r.get("vibrance", 0))
        self.sh = r.get("shadows")
        self.hi = r.get("highlights")
        self.balance = float(r.get("balance", 0))
        self.fade = float(r.get("fade", 0))
        self.white = float(r.get("white", 1))
        self.mix = float(r.get("mix", 1))
        self.protect = float(r.get("protect_skin", 0))

    def curve(self, x):
        c = self.contrast
        if not c:
            return x
        p = self.pivot
        # two-sided S-curve through the pivot
        if x <= p:
            t = x / p if p else 0
            s = _smooth(t) * p
        else:
            t = (x - p) / (1 - p)
            s = p + _smooth(t) * (1 - p)
        return x + (s - x) * c  # c<0 flattens

    def __call__(self, r0, g0, b0):
        r, g, b = r0 * self.exposure, g0 * self.exposure, b0 * self.exposure
        r, g, b = r * self.wb[0], g * self.wb[1], b * self.wb[2]
        if self.mixer:
            m = self.mixer
            r, g, b = (m[0][0] * r + m[0][1] * g + m[0][2] * b,
                       m[1][0] * r + m[1][1] * g + m[1][2] * b,
                       m[2][0] * r + m[2][1] * g + m[2][2] * b)
        out = []
        for i, v in enumerate((r, g, b)):
            v = v * self.slope[i] + self.offset[i]
            v = max(v, 0.0) ** self.power[i]
            out.append(self.curve(_clamp(v)))
        r, g, b = out
        pre = (r0, g0, b0)  # skin protection compares against the untouched input
        if self.hues:
            h, l, s = colorsys.rgb_to_hls(r, g, b)
            hd = h * 360
            for hz in self.hues:
                d = (hd - float(hz["hue"]) + 180) % 360 - 180
                w = float(hz.get("width", 40))
                k = max(0.0, 1 - abs(d) / w) if w else 0
                k = _smooth(k) * min(1.0, s * 4)  # leave greys alone
                if k:
                    hd += float(hz.get("shift", 0)) * k
                    s *= 1 + (float(hz.get("sat", 1)) - 1) * k
                    l += float(hz.get("lum", 0)) * k
            r, g, b = colorsys.hls_to_rgb((hd / 360) % 1, _clamp(l), _clamp(s))
        y = _luma(r, g, b)
        if self.sat != 1 or self.vib:
            mx, mn = max(r, g, b), min(r, g, b)
            cur = (mx - mn) / (mx + 1e-6)
            f = self.sat * (1 + self.vib * (1 - cur))
            r, g, b = y + (r - y) * f, y + (g - y) * f, y + (b - y) * f
        if self.sh or self.hi:
            y = _clamp(_luma(r, g, b))
            split = 0.5 + 0.25 * self.balance
            for tone, weight in ((self.sh, _smooth(_clamp(1 - y / split))),
                                 (self.hi, _smooth(_clamp((y - split) / (1 - split))))):
                if not tone or not weight:
                    continue
                col = _rgb3(tone.get("color", "#808080"))
                cy = _luma(*col)
                a = float(tone.get("amount", 0.3)) * weight
                # shift chroma toward the tone colour, keep luminance
                r, g, b = r + (col[0] - cy) * a, g + (col[1] - cy) * a, b + (col[2] - cy) * a
        if self.protect:
            # skin tones (orange hues, some saturation) keep their original colour, take the new brightness
            h, l, s = colorsys.rgb_to_hls(*pre)
            d = abs((h * 360 - 25 + 180) % 360 - 180)
            k = self.protect * _smooth(_clamp(1 - d / 22)) * _clamp((s - 0.08) / 0.15) * _clamp(l / 0.15)
            if k:
                yn, yp = _luma(r, g, b), _luma(*pre)
                r, g, b = (v + ((p + yn - yp) - v) * k for v, p in zip((r, g, b), pre))
        lo, hi = self.fade, self.white
        r, g, b = (lo + _clamp(v) * (hi - lo) for v in (r, g, b))
        m = self.mix
        return (_clamp(r0 + (r - r0) * m), _clamp(g0 + (g - g0) * m), _clamp(b0 + (b - b0) * m))


def write_cube(recipe, path, size=33, title=None):
    look = Look(recipe)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    n = size - 1
    lines = [f'TITLE "{title or os.path.splitext(os.path.basename(path))[0]}"', f"LUT_3D_SIZE {size}",
             "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0"]
    for bi in range(size):          # .cube order: red changes fastest
        for gi in range(size):
            for ri in range(size):
                r, g, b = look(ri / n, gi / n, bi / n)
                lines.append(f"{r:.6f} {g:.6f} {b:.6f}")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path


# ---------------------------------------------------------------- previews with ffmpeg

def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-500:])
    return r


FFPROBE = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"
# HDR (iPhone HLG, PQ) -> SDR Rec.709, so looks are designed on what a normal display shows
TONEMAP = ("zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,"
           "tonemap=tonemap=mobius:param=0.3:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p,")


def is_hdr(src):
    r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=color_transfer", "-of", "csv=p=0", src], capture_output=True, text=True)
    return r.stdout.strip().strip(",").split(",")[0] in ("arib-std-b67", "smpte2084")


def grab_frame(src, t, out, width=480):
    """One frame as an SDR Rec.709 still (HDR sources are tone mapped; rotation is applied)."""
    vf = (TONEMAP if is_hdr(src) else "") + f"scale={width}:-2"
    _run([FFMPEG, "-v", "error", "-y", "-ss", str(t), "-i", src, "-frames:v", "1", "-vf", vf, "-pix_fmt", "rgb24", out])
    return out


def apply_cube(img, cube, out):
    _run([FFMPEG, "-v", "error", "-y", "-i", img, "-vf", f"lut3d=file='{cube}'", out])
    return out


def stats(img):
    """Mean luma, low and high luma percentiles (YLOW/YHIGH, 0-255), mean saturation."""
    r = subprocess.run([FFMPEG, "-v", "info", "-i", img, "-vf",
                        "signalstats=stat=brng,metadata=mode=print", "-f", "null", "-"],
                       capture_output=True, text=True)
    vals = {}
    for line in r.stderr.splitlines():
        if "lavfi.signalstats." in line and "=" in line:
            k, v = line.split("lavfi.signalstats.")[1].split("=", 1)
            try:
                vals[k.strip()] = float(v)
            except ValueError:
                pass
    return {"luma": round(vals.get("YAVG", 0), 1), "black": round(vals.get("YLOW", 0), 1),
            "white": round(vals.get("YHIGH", 0), 1), "sat": round(vals.get("SATAVG", 0), 1)}


def grid(images, cubes, out, w=360, h=203, workdir=None):
    """Rows: original (None) or each .cube; columns: images. Returns per-cell stats."""
    import tempfile
    wd = workdir or tempfile.mkdtemp(prefix="looks-")
    os.makedirs(wd, exist_ok=True)
    frames, table = [], []
    for ri, cube in enumerate(cubes):
        row = []
        for ci, img in enumerate(images):
            norm = os.path.join(wd, f"n_{ci}.png")
            if ri == 0 or not os.path.exists(norm):
                _run([FFMPEG, "-v", "error", "-y", "-i", img, "-vf",
                      f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}", norm])
            cell = os.path.join(wd, f"cell_{ri * len(images) + ci:03d}.png")
            if cube:
                apply_cube(norm, cube, cell)
            else:
                shutil.copy(norm, cell)
            row.append(stats(cell))
            frames.append(cell)
        table.append(row)
    _run([FFMPEG, "-v", "error", "-y", "-start_number", "0", "-i", os.path.join(wd, "cell_%03d.png"),
          "-vf", f"tile={len(images)}x{len(cubes)}:padding=3:color=black", "-frames:v", "1", "-q:v", "3", out])
    return table
