#!/usr/bin/env python3
"""render.py - turn a scene script (JSON) into a finished faceless video (MP4).

    python3 render.py spec.json -o out.mp4            # full render
    python3 render.py spec.json -o out.mp4 --preview  # 15 s, half resolution, for a quick look

What it makes, with no API keys and no stock footage:
  - neural voiceover (edge-tts) with word-level timing
  - animated cinematic background per scene (moving light, drifting particles, vignette)
  - kinetic captions: phrase pops in, the spoken word lights up, emphasis words in accent colour
  - optional "kicker" title card at the start of a scene (e.g. "RULE #1")
  - optional background image per scene (local path), slowly zoomed (Ken Burns), darkened under captions
  - generated ambient music bed, ducked under the voice
  - Shorts: 1080x1920 with a progress bar. Long: 1920x1080 with lower-third captions.

Spec (JSON):
{
  "format": "short" | "long",
  "voice": "en-US-AndrewMultilingualNeural",   # any edge-tts voice
  "rate": "-4%",                               # speaking speed
  "music": true,
  "music_key": "A",                            # A, C, D, E, F, G (minor-ish pad)
  "title": "used for the end card on long videos",
  "end_card": "Subscribe for one hard truth a day",
  "scenes": [
    {"text": "spoken words for this scene",
     "kicker": "optional big card text",
     "emphasis": ["words", "to", "colour"],
     "palette": "ember" | "ocean" | "forest" | "violet" | "steel" | "gold" | "blood",
     "image": "optional/local/background.jpg",
     "pause": 0.35}
  ]
}
"""
import argparse, asyncio, hashlib, json, math, os, random, shutil, subprocess, sys, tempfile, time, unicodedata, urllib.parse, urllib.request, wave

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FPS = 30
PALETTES = {  # (base dark, light A, light B, accent)
    "ember":  ((10, 6, 6),   (230, 90, 30),  (120, 20, 40),  (255, 196, 60)),
    "ocean":  ((4, 8, 16),   (30, 110, 200), (10, 40, 90),   (90, 220, 255)),
    "forest": ((4, 10, 6),   (40, 150, 90),  (10, 60, 50),   (150, 255, 160)),
    "violet": ((8, 4, 14),   (130, 60, 220), (50, 20, 110),  (220, 160, 255)),
    "steel":  ((8, 9, 11),   (110, 120, 140),(40, 45, 60),   (255, 255, 255)),
    "gold":   ((10, 8, 4),   (210, 160, 50), (90, 60, 10),   (255, 220, 110)),
    "blood":  ((10, 3, 4),   (190, 20, 30),  (70, 5, 15),    (255, 90, 90)),
}
ACTIVE = (255, 216, 77)
PUNCT = ".!?,;:\u0964\u0965"


def font_path(style):
    cands = {
        "black": ["/usr/share/fonts/opentype/inter/InterDisplay-Black.otf",
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
        "bold": ["/usr/share/fonts/opentype/inter/InterDisplay-ExtraBold.otf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
        "deva": ["/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
                 "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"],
    }[style]
    for c in cands:
        if os.path.exists(c):
            return c
    out = subprocess.run(["fc-match", "-f", "%{file}", "sans:bold"], capture_output=True, text=True).stdout
    return out.strip()


# ---------------------------------------------------------------- voice
async def _tts(text, voice, rate, mp3):
    import edge_tts
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    c = edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary", proxy=proxy)
    words = []
    with open(mp3, "wb") as f:
        async for ch in c.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                words.append({"w": ch["text"], "t0": ch["offset"] / 1e7,
                              "t1": (ch["offset"] + ch["duration"]) / 1e7})
    return words


def tts(text, voice, rate, mp3, fallbacks=()):
    last = None
    for v in (voice,) + tuple(fallbacks):
        for attempt in range(4):
            try:
                words = asyncio.run(_tts(text, v, rate, mp3))
                if os.path.getsize(mp3) > 0:
                    return words
            except Exception as e:  # network hiccup or voice unavailable
                last = e
            print(f"  tts retry ({v}, attempt {attempt + 1}): {last}", file=sys.stderr)
            time.sleep(2 + attempt * 3)
    raise RuntimeError(f"text-to-speech failed: {last}")


def attach_punct(words, text):
    """edge-tts word boundaries drop punctuation; copy it back from the script text."""
    toks = text.split()
    j = 0
    for w in words:
        nw = norm(w["w"])
        for k in range(j, min(j + 4, len(toks))):
            if nw and nw in norm(toks[k]):
                tail = toks[k].rstrip("\"'”’)")
                if tail[-1:] in PUNCT and not w["w"].endswith(tail[-1:]):
                    w["w"] += tail[-1]
                j = k + 1
                break


def wav_dur(path):
    with wave.open(path) as w:
        return w.getnframes() / w.getframerate()


def build_audio(spec, tmp):
    voice = spec.get("voice", "en-US-AndrewMultilingualNeural")
    rate = spec.get("rate", "-4%")
    t = 0.4  # lead-in
    timeline, parts = [], []
    sil = os.path.join(tmp, "lead.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
                    "-t", str(t), sil], check=True)
    parts.append(sil)
    for i, sc in enumerate(spec["scenes"]):
        mp3 = os.path.join(tmp, f"s{i}.mp3"); wav = os.path.join(tmp, f"s{i}.wav")
        words = tts(sc["text"], voice, rate, mp3, tuple(spec.get("voice_fallbacks", [])))
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", mp3, "-ar", "48000", "-ac", "1", wav], check=True)
        d = wav_dur(wav)
        attach_punct(words, sc["text"])
        kick = 0.0
        if sc.get("kicker"):  # silent beat for the title card before the voice
            kick = float(sc.get("kicker_hold", 1.1))
            kw = os.path.join(tmp, f"k{i}.wav")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
                            "-t", str(kick), kw], check=True)
            parts.append(kw)
        parts.append(wav)
        pause = float(sc.get("pause", 0.35))
        pw = os.path.join(tmp, f"p{i}.wav")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
                        "-t", str(pause), pw], check=True)
        parts.append(pw)
        start = t
        for w in words:
            w["t0"] += t + kick; w["t1"] += t + kick
        timeline.append({"i": i, "start": start, "voice_start": t + kick, "end": t + kick + d + pause,
                         "words": words, "sc": sc})
        t += kick + d + pause
        print(f"  voice scene {i+1}/{len(spec['scenes'])}: {d:.1f}s", file=sys.stderr)
    lst = os.path.join(tmp, "list.txt")
    with open(lst, "w") as f:
        for p in parts:
            f.write(f"file '{p}'\n")
    voice_wav = os.path.join(tmp, "voice.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst,
                    "-c", "copy", voice_wav], check=True)
    return voice_wav, timeline, t + 0.6


def make_music(dur, key, path):
    """Slow ambient pad: four-chord progression, soft attack, gentle movement."""
    sr = 48000
    roots = {"A": 57, "C": 48, "D": 50, "E": 52, "F": 53, "G": 55}
    r = roots.get(key, 57)
    prog = [[0, 3, 7, 10], [-4, 0, 3, 7], [-9, -5, 0, 3], [-2, 2, 5, 9]]  # i - VI - III - VII-ish
    bar = 6.0
    n = int(dur * sr)
    t = np.arange(n) / sr
    out = np.zeros(n, dtype=np.float32)
    nb = int(math.ceil(dur / bar)) + 1
    for b in range(nb):
        s0 = int(b * bar * sr); s1 = min(n, int((b + 1) * bar * sr + sr * 1.5))
        if s0 >= n:
            break
        seg_t = t[s0:s1] - b * bar
        env = np.minimum(1, seg_t / 1.8) * np.clip((bar + 1.5 - seg_t) / 1.5, 0, 1)
        for semi in prog[b % 4]:
            f = 440 * 2 ** ((r + semi - 69) / 12)
            for det, amp in ((0, 1), (0.4, .5), (-0.4, .5)):
                out[s0:s1] += amp * env * np.sin(2 * np.pi * (f + det) * seg_t + det)
            out[s0:s1] += 0.25 * env * np.sin(2 * np.pi * f / 2 * seg_t)
    # soft low-pass via moving average, fade in/out
    k = 24
    out = np.convolve(out, np.ones(k) / k, mode="same")
    fade = np.minimum(1, np.minimum(t / 3, (dur - t) / 3)).clip(0, 1)
    out *= fade
    out /= (np.abs(out).max() + 1e-9)
    pcm = (out * 0.6 * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(pcm.tobytes())


# ---------------------------------------------------------------- captions
def chunk_words(words, max_words, max_chars):
    chunks, cur = [], []
    for w in words:
        cur.append(w)
        txt = " ".join(x["w"] for x in cur)
        end_punct = w["w"][-1:] in PUNCT
        if len(cur) >= max_words or len(txt) >= max_chars or end_punct:
            chunks.append(cur); cur = []
    if cur:
        chunks.append(cur)
    return chunks


def norm(s):
    return "".join(ch for ch in s.lower() if unicodedata.category(ch)[0] in "LMN")


def is_deva(text):
    return any("\u0900" <= ch <= "\u097f" for ch in text)


class Layout:
    def __init__(self, W, H, fmt, hindi=False):
        self.W, self.H, self.fmt, self.hindi = W, H, fmt, hindi
        s = W / 1080 if fmt == "short" else H / 1080
        self.size = int((92 if fmt == "short" else 74) * s * (1.12 if hindi else 1))
        self.face = font_path("deva" if hindi else "black")
        self.font = ImageFont.truetype(self.face, self.size)
        self.kfont = ImageFont.truetype(self.face, int(self.size * 1.5))
        self.sfont = ImageFont.truetype(font_path("bold"), int(self.size * 0.5))
        self.maxw = int(W * (0.84 if fmt == "short" else 0.8))
        self.stroke = max(3, self.size // 14)
        self.cache = {}

    def render_chunk(self, key, words, active, emph, accent, upper=None):
        if upper is None:
            upper = not self.hindi
        ck = (key, active)
        if ck in self.cache:
            return self.cache[ck]
        f = self.font
        sp = f.getlength(" ")
        toks = [(w["w"].upper() if upper else w["w"]) for w in words]
        widths = [f.getlength(t) for t in toks]
        lines, cur, cw = [], [], 0
        for i, (t, w) in enumerate(zip(toks, widths)):
            add = w + (sp if cur else 0)
            if cur and cw + add > self.maxw:
                lines.append(cur); cur, cw = [], 0; add = w
            cur.append(i); cw += add
        if cur:
            lines.append(cur)
        lh = int(self.size * (1.45 if self.hindi else 1.18))
        h = lh * len(lines) + self.stroke * 4
        img = Image.new("RGBA", (self.W, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        y = self.stroke * 2
        for ln in lines:
            tw = sum(widths[i] for i in ln) + sp * (len(ln) - 1)
            x = (self.W - tw) / 2
            for i in ln:
                col = (255, 255, 255)
                if norm(words[i]["w"]) in emph:
                    col = accent
                if i == active:
                    col = ACTIVE
                d.text((x, y), toks[i], font=f, fill=col + (255,), stroke_width=self.stroke,
                       stroke_fill=(0, 0, 0, 235))
                x += widths[i] + sp
            y += lh
        # soft shadow
        sh = img.split()[3].filter(ImageFilter.GaussianBlur(self.stroke * 2))
        shadow = Image.new("RGBA", img.size, (0, 0, 0, 0)); shadow.putalpha(sh.point(lambda a: int(a * .55)))
        out = Image.alpha_composite(shadow, img)
        self.cache[ck] = out
        if len(self.cache) > 400:
            self.cache.clear()
        return out


# ---------------------------------------------------------------- background
class Background:
    def __init__(self, W, H, seed=7):
        self.W, self.H = W, H
        self.lw, self.lh = W // 8, H // 8
        yy, xx = np.mgrid[0:self.lh, 0:self.lw].astype(np.float32)
        self.xx, self.yy = xx / self.lw, yy / self.lh
        rng = random.Random(seed)
        self.parts = [[rng.random(), rng.random(), rng.uniform(.6, 2.2), rng.uniform(.01, .04),
                       rng.random() * 6.28] for _ in range(70)]
        vy, vx = np.mgrid[0:H, 0:W].astype(np.float32)
        r = np.sqrt(((vx / W) - .5) ** 2 * 1.2 + ((vy / H) - .5) ** 2)
        self.vig = np.clip(1.15 - r * 1.25, 0.25, 1)[..., None].astype(np.float32)
        self.images = {}

    def field(self, t, pal):
        base, a, b, _ = [np.array(c, np.float32) for c in PALETTES[pal]]
        img = np.tile(base, (self.lh, self.lw, 1))
        for k, (col, sx, sy, ph, rad) in enumerate(((a, .23, .17, 0, .38), (b, .17, .29, 2, .45),
                                                     (a * .7 + b * .3, .31, .13, 4, .3))):
            cx = .5 + .32 * math.sin(t * sx + ph)
            cy = .5 + .30 * math.cos(t * sy + ph * 1.3)
            d2 = (self.xx - cx) ** 2 * (self.lw / self.lh) ** 2 + (self.yy - cy) ** 2
            g = np.exp(-d2 / (2 * rad * rad))[..., None] * (0.55 + 0.1 * math.sin(t * .7 + k))
            img = img + (col - base) * g
        return img

    def frame(self, t, pal, pal2=None, mix=0.0, image=None, img_t=0.0):
        f = self.field(t, pal)
        if pal2 is not None and mix > 0:
            f = f * (1 - mix) + self.field(t, pal2) * mix
        lo = Image.fromarray(np.clip(f, 0, 255).astype(np.uint8))
        big = lo.resize((self.W, self.H), Image.BICUBIC)
        if image:
            im = self.load(image)
            z = 1.0 + 0.08 * min(1, img_t / 8)
            w, h = int(self.W * z), int(self.H * z)
            imz = im.resize((w, h), Image.BILINEAR)
            ox, oy = (w - self.W) // 2, (h - self.H) // 2
            imz = imz.crop((ox, oy, ox + self.W, oy + self.H))
            big = Image.blend(big, imz, 0.55)
        arr = np.asarray(big, dtype=np.float32) * self.vig
        im = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
        d = ImageDraw.Draw(im, "RGBA")
        acc = PALETTES[pal][3]
        for p in self.parts:
            x = (p[0] + .02 * math.sin(t * .5 + p[4])) % 1 * self.W
            y = (p[1] - t * p[3]) % 1 * self.H
            r = p[2] * self.W / 1080 * 2
            al = int(90 + 80 * math.sin(t * 2 + p[4]))
            d.ellipse((x - r, y - r, x + r, y + r), fill=acc + (max(0, al),))
        return im

    def load(self, path):
        if path not in self.images:
            im = Image.open(path).convert("RGB")
            sc = max(self.W / im.width, self.H / im.height)
            im = im.resize((int(im.width * sc) + 1, int(im.height * sc) + 1), Image.LANCZOS)
            ox, oy = (im.width - self.W) // 2, (im.height - self.H) // 2
            self.images[path] = im.crop((ox, oy, ox + self.W, oy + self.H))
        return self.images[path]


# ---------------------------------------------------------------- graphics
ICON_DIR = os.path.expanduser("~/.cache/yt-render/twemoji")


def ensure_icons():
    if os.path.isdir(ICON_DIR) and len(os.listdir(ICON_DIR)) > 100:
        return True
    try:
        tmp = tempfile.mkdtemp()
        subprocess.run(["npm", "pack", "@twemoji/svg@15.0.0", "-q"], cwd=tmp, check=True,
                       capture_output=True, timeout=180)
        subprocess.run(["tar", "xzf", "twemoji-svg-15.0.0.tgz"], cwd=tmp, check=True)
        os.makedirs(os.path.dirname(ICON_DIR), exist_ok=True)
        shutil.move(os.path.join(tmp, "package"), ICON_DIR)
        return True
    except Exception as e:
        print("  icons unavailable:", e, file=sys.stderr)
        return False


def icon_file(emoji):
    cps = [f"{ord(c):x}" for c in emoji if ord(c) != 0xFE0F]
    for name in ("-".join(cps), cps[0] if cps else ""):
        p = os.path.join(ICON_DIR, name + ".svg")
        if name and os.path.exists(p):
            return p
    return None


def fetch_ai_image(prompt, W, H, tmp, seed):
    """Optional free AI illustration (pollinations.ai). Returns a local path or None."""
    w, h = (768, 1344) if H > W else (1344, 768)
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt) +
           f"?width={w}&height={h}&nologo=true&seed={seed}")
    out = os.path.join(tmp, "img_" + hashlib.md5(prompt.encode()).hexdigest()[:10] + ".jpg")
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                data = r.read()
            if data[:3] == b"\xff\xd8\xff" or data[:4] == b"\x89PNG":
                open(out, "wb").write(data)
                return out
        except Exception as e:
            print("  ai image retry:", str(e)[:80], file=sys.stderr)
        time.sleep(10 + attempt * 10)
    print("  ai image skipped:", prompt[:50], file=sys.stderr)
    return None


def overshoot(x):
    x = max(0.0, min(1.0, x))
    c1, c3 = 1.9, 2.9
    return 1 + c3 * (x - 1) ** 3 + c1 * (x - 1) ** 2


class Graphics:
    """Animated icons (Twemoji, CC-BY 4.0) and motion graphics drawn above the captions."""

    def __init__(self, W, H, fmt):
        self.W, self.H, self.fmt = W, H, fmt
        self.ok = ensure_icons()
        self.cache = {}
        self.base = int(min(W, H) * (0.30 if fmt == "short" else 0.24))
        self.cy = H * (0.30 if fmt == "short" else 0.36)

    def icon(self, emoji, size):
        key = (emoji, size)
        if key not in self.cache:
            path = icon_file(emoji) if self.ok else None
            if not path:
                self.cache[key] = None
            else:
                import cairosvg, io
                png = cairosvg.svg2png(url=path, output_width=size, output_height=size)
                im = Image.open(io.BytesIO(png)).convert("RGBA")
                sh = im.split()[3].filter(ImageFilter.GaussianBlur(size // 18))
                shadow = Image.new("RGBA", im.size, (0, 0, 0, 0))
                shadow.putalpha(sh.point(lambda a: int(a * .6)))
                pad = Image.new("RGBA", (size + size // 6, size + size // 6), (0, 0, 0, 0))
                pad.alpha_composite(shadow, (size // 10, size // 8))
                pad.alpha_composite(im, (size // 12, size // 12))
                self.cache[key] = pad
        return self.cache[key]

    def glow(self, d, cx, cy, r, acc, st):
        for k in range(3):
            ph = (st * 0.8 + k / 3) % 1
            rr = r * (0.9 + ph * 0.9)
            a = int(120 * (1 - ph))
            w = max(2, int(r * 0.04))
            d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=acc + (a,), width=w)

    def rays(self, layer, cx, cy, r, acc, st):
        d = ImageDraw.Draw(layer)
        n = 12
        for i in range(n):
            a0 = st * 0.25 + i * 2 * math.pi / n
            pts = [(cx, cy),
                   (cx + math.cos(a0 - 0.08) * r * 3, cy + math.sin(a0 - 0.08) * r * 3),
                   (cx + math.cos(a0 + 0.08) * r * 3, cy + math.sin(a0 + 0.08) * r * 3)]
            d.polygon(pts, fill=acc + (16,))

    def timer(self, d, cx, cy, r, acc, st, dur, seconds, lay):
        p = min(1.0, st / max(0.5, dur - 0.3))
        left = max(0, math.ceil(seconds * (1 - p)))
        w = max(6, int(r * 0.12))
        d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(255, 255, 255, 60), width=w)
        d.arc((cx - r, cy - r, cx + r, cy + r), -90, -90 + 360 * (1 - p), fill=acc + (255,), width=w)
        f = ImageFont.truetype(font_path("black"), int(r * 0.9))
        txt = str(left)
        tw = f.getlength(txt)
        d.text((cx - tw / 2, cy - r * 0.55), txt, font=f, fill=(255, 255, 255, 255),
               stroke_width=max(2, w // 3), stroke_fill=(0, 0, 0, 200))

    def counter(self, d, cx, cy, r, acc, st, dur, g):
        p = ease(st / max(0.5, dur * 0.7))
        v = g.get("from", 0) + (g.get("to", 100) - g.get("from", 0)) * p
        txt = f"{g.get('prefix', '')}{int(round(v))}{g.get('suffix', '')}"
        f = ImageFont.truetype(font_path("black"), int(r * 1.0))
        tw = f.getlength(txt)
        d.text((cx - tw / 2, cy - r * 0.6), txt, font=f, fill=acc + (255,),
               stroke_width=max(3, int(r * 0.05)), stroke_fill=(0, 0, 0, 220))
        bw = r * 2.4
        d.rounded_rectangle((cx - bw / 2, cy + r * 0.65, cx + bw / 2, cy + r * 0.8), radius=int(r * .07),
                            fill=(255, 255, 255, 50))
        d.rounded_rectangle((cx - bw / 2, cy + r * 0.65, cx - bw / 2 + bw * p, cy + r * 0.8),
                            radius=int(r * .07), fill=acc + (255,))

    def steps(self, d, cx, cy, r, acc, st, dur, g, lay):
        items = g.get("items", [])
        n = len(items)
        if not n:
            return
        f = ImageFont.truetype(lay.face, int(r * 0.32))
        y0 = cy - (n * r * 0.5) / 2
        for i, it in enumerate(items):
            p = ease((st - i * min(0.6, dur / (n + 1))) / 0.35)
            if p <= 0:
                continue
            y = y0 + i * r * 0.5
            x = cx - r * 1.5 + (1 - p) * -60
            a = int(255 * p)
            d.ellipse((x, y, x + r * 0.32, y + r * 0.32), fill=acc + (a,))
            d.text((x + r * 0.45, y - r * 0.04), it, font=f, fill=(255, 255, 255, a),
                   stroke_width=2, stroke_fill=(0, 0, 0, a))

    def draw(self, frame, sc, st, dur, acc, lay):
        icons = sc.get("icons") or []
        g = sc.get("graphic")
        if not icons and not g:
            return frame
        layer = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        cx, cy, r = self.W / 2, self.cy, self.base / 2
        fade_out = 1 - ease((st - (dur - 0.25)) / 0.25)
        if sc.get("rays", True):
            self.rays(layer, cx, cy, r, acc, st)
        d = ImageDraw.Draw(layer)
        if g:
            typ = g.get("type")
            if typ == "timer":
                self.glow(d, cx, cy, r * 1.05, acc, st)
                self.timer(d, cx, cy, r, acc, st, dur, g.get("seconds", 10), lay)
            elif typ == "counter":
                self.counter(d, cx, cy, r, acc, st, dur, g)
            elif typ == "steps":
                self.steps(d, cx, cy, r, acc, st, dur, g, lay)
        if icons and not (g and g.get("type") in ("timer", "counter", "steps")):
            n = len(icons[:3])
            size = int(self.base * (1.0 if n == 1 else 0.72 if n == 2 else 0.58))
            gap = size * 1.15
            self.glow(d, cx, cy, size * 0.62, acc, st)
            for i, em in enumerate(icons[:3]):
                im = self.icon(em, size)
                if im is None:
                    continue
                p = overshoot((st - i * 0.18) / 0.45)
                if p <= 0.01:
                    continue
                z = max(0.05, p)
                bob = math.sin(st * 2.2 + i) * size * 0.04
                rot = math.sin(st * 1.3 + i * 2) * 6
                w = max(4, int(im.width * z))
                tile = im.resize((w, w), Image.BICUBIC).rotate(rot, resample=Image.BICUBIC, expand=True)
                x = int(cx + (i - (n - 1) / 2) * gap - tile.width / 2)
                y = int(cy + bob - tile.height / 2)
                layer.alpha_composite(tile, (max(0, x), max(0, y)))
        if fade_out < 1:
            layer.putalpha(layer.split()[3].point(lambda v: int(v * max(0, fade_out))))
        fr = frame.convert("RGBA")
        fr.alpha_composite(layer)
        return fr.convert("RGB")


_BD = {}


def backdrop_word(frame, txt, st, W, H, acc, lay):
    key = (txt, W)
    if key not in _BD:
        size = int(H * 0.22) if W < H else int(H * 0.38)
        face = lay.face
        f = ImageFont.truetype(face, size)
        tw = f.getlength(txt)
        if tw > W * 1.6:
            f = ImageFont.truetype(face, int(size * W * 1.6 / tw)); tw = f.getlength(txt)
        im = Image.new("RGBA", (int(tw) + 20, int(f.size * 1.3)), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((10, 0), txt, font=f, fill=acc + (34,))
        _BD.clear(); _BD[key] = im
    im = _BD[key]
    z = 1.0 + 0.06 * min(1.0, st / 6)
    a = ease(st / 0.6)
    w, h = int(im.width * z), int(im.height * z)
    l = im.resize((w, h), Image.BILINEAR)
    if a < 1:
        l.putalpha(l.split()[3].point(lambda v: int(v * a)))
    fr = frame.convert("RGBA")
    x = (W - w) // 2
    y = int(H * (0.30 if W < H else 0.28)) - h // 2
    fr.alpha_composite(l, (max(-w, x), y)) if x >= 0 else fr.alpha_composite(l.crop((-x, 0, -x + W, h)), (0, y))
    return fr.convert("RGB")


def ease(x):
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


# ---------------------------------------------------------------- main render
def render(spec, out, preview=False):
    fmt = spec.get("format", "short")
    W, H = (1080, 1920) if fmt == "short" else (1920, 1080)
    if preview:
        W, H = W // 2, H // 2
    tmp = tempfile.mkdtemp(prefix="ytr_")
    try:
        if preview:
            spec = dict(spec); spec["scenes"] = spec["scenes"][:3]
        voice_wav, tl, dur = build_audio(spec, tmp)
        if preview:
            dur = min(dur, 15)
        hindi = spec.get("lang") == "hi" or any(is_deva(sc["text"]) for sc in spec["scenes"])
        lay = Layout(W, H, fmt, hindi)
        gfx = Graphics(W, H, fmt)
        for sc in spec["scenes"]:
            if sc.get("image_prompt") and not sc.get("image"):
                sc["image"] = fetch_ai_image(sc["image_prompt"], W, H, tmp, spec.get("seed", 7))
        bg = Background(W, H)
        maxw, maxc = (3, 18) if fmt == "short" else (6, 38)
        caps = []  # (t0, t1, words, scene)
        for s in tl:
            ch = chunk_words(s["words"], maxw, maxc)
            for j, c in enumerate(ch):
                t0 = c[0]["t0"] - 0.05
                t1 = ch[j + 1][0]["t0"] - 0.05 if j + 1 < len(ch) else c[-1]["t1"] + 0.25
                caps.append((t0, t1, c, s))
        end_card = spec.get("end_card")
        music = None
        if spec.get("music", True):
            music = os.path.join(tmp, "music.wav")
            make_music(dur, spec.get("music_key", "A"), music)
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
               "-r", str(FPS), "-i", "-", "-i", voice_wav]
        if music:
            cmd += ["-i", music, "-filter_complex",
                    "[2:a]volume=0.13[m];[m][1:a]sidechaincompress=threshold=0.03:ratio=6:attack=20:release=400[md];"
                    "[1:a]loudnorm=I=-15:TP=-1.5:LRA=11[v];[v][md]amix=inputs=2:duration=first:normalize=0[a]",
                    "-map", "0:v", "-map", "[a]"]
        else:
            cmd += ["-map", "0:v", "-map", "1:a", "-af", "loudnorm=I=-15:TP=-1.5:LRA=11"]
        cmd += ["-c:v", "libx264", "-preset", "veryfast" if not preview else "ultrafast", "-crf", "20",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-movflags", "+faststart", "-t", f"{dur:.2f}", out]
        ff = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        nf = int(dur * FPS)
        ci = 0
        for fi in range(nf):
            t = fi / FPS
            si = 0
            for k, s in enumerate(tl):
                if t >= s["start"]:
                    si = k
            s = tl[si]
            sc = s["sc"]
            pal = sc.get("palette", "ember")
            prev_pal = tl[si - 1]["sc"].get("palette", "ember") if si > 0 else pal
            mix = ease((t - s["start"]) / 0.6) if si > 0 else 1.0
            img = sc.get("image")
            frame = bg.frame(t, prev_pal if mix < 1 else pal, pal if mix < 1 else None,
                             mix if mix < 1 else 0, img, t - s["start"])
            # giant faded backdrop word, slow zoom
            bw_txt = (sc.get("backdrop") or (sc.get("emphasis") or [""])[0])
            bw_txt = bw_txt if lay.hindi else bw_txt.upper()
            if bw_txt:
                frame = backdrop_word(frame, bw_txt, t - s["start"], W, H, PALETTES[pal][3], lay)
            # icons + motion graphics
            frame = gfx.draw(frame, sc, t - s["start"], s["end"] - s["start"], PALETTES[pal][3], lay)
            # kicker card
            if sc.get("kicker") and s["start"] <= t < s["voice_start"] + 0.15:
                p = ease((t - s["start"]) / 0.35)
                out_a = 1 - ease((t - s["voice_start"] + 0.15) / 0.3) if t > s["voice_start"] - 0.15 else 1
                txt = sc["kicker"] if lay.hindi else sc["kicker"].upper()
                f = lay.kfont
                tw = f.getlength(txt)
                if tw > W * 0.9:
                    f = ImageFont.truetype(lay.face, int(lay.kfont.size * W * 0.9 / tw))
                    tw = f.getlength(txt)
                layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                d = ImageDraw.Draw(layer)
                acc = PALETTES[pal][3]
                y = H / 2 - f.size / 2 + (1 - p) * 40
                d.text(((W - tw) / 2, y), txt, font=f, fill=(255, 255, 255, 255), stroke_width=lay.stroke,
                       stroke_fill=(0, 0, 0, 255))
                bw = int(tw * p)
                d.rectangle(((W - bw) / 2, y + f.size * 1.25, (W + bw) / 2, y + f.size * 1.25 + lay.stroke * 2),
                            fill=acc + (255,))
                a = layer.split()[3].point(lambda v: int(v * p * out_a))
                layer.putalpha(a)
                frame = Image.alpha_composite(frame.convert("RGBA"), layer).convert("RGB")
            # captions
            while ci < len(caps) - 1 and t >= caps[ci + 1][0]:
                ci += 1
            if caps and caps[ci][0] <= t < caps[ci][1]:
                t0, t1, words, cs = caps[ci]
                act = -1
                for k, w in enumerate(words):
                    if w["t0"] - 0.03 <= t:
                        act = k
                emph = {norm(e) for e in cs["sc"].get("emphasis", [])}
                acc = PALETTES[cs["sc"].get("palette", "ember")][3]
                layer = lay.render_chunk((ci,), words, act, emph, acc)
                p = ease((t - t0) / 0.14)
                if 0 <= act < len(words) and norm(words[act]["w"]) in emph:
                    q = (t - words[act]["t0"]) / 0.25
                    if 0 <= q < 1:
                        z = 1 + 0.08 * math.sin(math.pi * q)
                        lw2, lh2 = int(layer.width * z), int(layer.height * z)
                        layer = layer.resize((lw2, lh2), Image.BILINEAR).crop(
                            ((lw2 - W) // 2, 0, (lw2 - W) // 2 + W, lh2))
                if fmt == "short":
                    cy = int(H * 0.60 - layer.height / 2)
                else:
                    cy = int(H * 0.80 - layer.height / 2)
                cy += int((1 - p) * lay.size * 0.35)
                fr = frame.convert("RGBA")
                if p < 1:
                    l2 = layer.copy(); l2.putalpha(layer.split()[3].point(lambda v: int(v * p)))
                    fr.alpha_composite(l2, (0, cy))
                else:
                    fr.alpha_composite(layer, (0, cy))
                frame = fr.convert("RGB")
            # end card
            if end_card and t > dur - 3.2:
                p = ease((t - (dur - 3.2)) / 0.5)
                d = ImageDraw.Draw(frame, "RGBA")
                f = lay.sfont
                tw = f.getlength(end_card)
                y = H * (0.72 if fmt == "short" else 0.5)
                d.text(((W - tw) / 2, y), end_card, font=f, fill=(255, 255, 255, int(255 * p)),
                       stroke_width=lay.stroke // 2, stroke_fill=(0, 0, 0, int(230 * p)))
            # progress bar (shorts)
            if fmt == "short":
                d = ImageDraw.Draw(frame)
                bh = max(4, H // 240)
                d.rectangle((0, 0, int(W * t / dur), bh), fill=ACTIVE)
            ff.stdin.write(frame.tobytes())
            if fi % (FPS * 5) == 0:
                print(f"  frame {fi}/{nf}", file=sys.stderr)
        ff.stdin.close()
        if ff.wait() != 0:
            sys.exit("ffmpeg failed")
        shrink(out, float(spec.get("max_mb", 95)), dur, tmp)
        print(json.dumps({"out": out, "duration_s": round(dur, 2), "size": f"{W}x{H}",
                          "mb": round(os.path.getsize(out) / 1e6, 1),
                          "scenes": len(tl)}))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def shrink(out, max_mb, dur, tmp):
    """Two-pass re-encode when the file is over max_mb (YouTube upload via URL caps at 100 MB)."""
    if os.path.getsize(out) <= max_mb * 1e6:
        return
    kbps = int(max_mb * 8e3 * 0.96 / dur) - 160
    print(f"  shrinking to ~{max_mb} MB ({kbps} kbps video)", file=sys.stderr)
    tmpv = os.path.join(tmp, "shrunk.mp4")
    log = os.path.join(tmp, "x264pass")
    base = ["ffmpeg", "-v", "error", "-y", "-i", out, "-c:v", "libx264", "-preset", "medium",
            "-b:v", f"{kbps}k", "-pix_fmt", "yuv420p", "-passlogfile", log]
    subprocess.run(base + ["-pass", "1", "-an", "-f", "null", "/dev/null"], check=True)
    subprocess.run(base + ["-pass", "2", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", tmpv],
                   check=True)
    shutil.move(tmpv, out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("spec")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--preview", action="store_true")
    a = ap.parse_args()
    with open(a.spec) as f:
        spec = json.load(f)
    render(spec, a.out, a.preview)


if __name__ == "__main__":
    main()
