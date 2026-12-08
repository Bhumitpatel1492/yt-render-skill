---
name: yt-render
description: Render a finished faceless YouTube video or Short (MP4) from a script - neural voiceover, animated cinematic background, word-synced kinetic captions, title cards and a music bed. No API keys or stock footage needed. Use after /yt-script when the user wants the actual video file, "make the video", "render", "generate the short", or a daily production run.
---

# yt-render

Turns a script into an upload-ready MP4 with `render.py` (in this folder). Needs `ffmpeg`, Python with
Pillow + numpy, and `pip install edge-tts`. The voice service needs network access to
`speech.platform.bing.com`; the script uses `$HTTPS_PROXY` automatically.

## Steps

1. Take the finished script (from `/yt-script`) and split it into **scenes**: one idea per scene,
   1-3 sentences each. Shorts: 6-9 scenes, 25-50 s total. Long videos: one scene per beat, 60-120
   scenes for 8-12 minutes.
2. For each scene pick:
   - `palette`: ember, ocean, forest, violet, steel, gold or blood. Change it when the mood changes
     (problem = blood/ember, insight = gold/violet, calm/stoic = ocean/steel, growth = forest). Do not
     change it every scene; let a section hold one colour.
   - `emphasis`: 1-2 words that carry the line. They are coloured, punch-zoomed when spoken, and the
     first one becomes the giant faded backdrop word (override with `backdrop`).
   - `kicker`: optional title card before the scene ("RULE #1", "THE 2-MINUTE RULE"). Use for list
     items and section starts, not more than once every ~20 s.
   - `icons`: 1-3 emoji that match the line (📱 ⏱️ 🧠 📚 🚪 ✅ 🔥 💤 🏃 🎯 ...). They are drawn as
     Twemoji graphics (CC-BY 4.0) that pop in, float and glow above the captions. Give most scenes an icon
     or a graphic, and change it every scene so the screen keeps moving.
   - `graphic`: an animated motion graphic instead of icons: `{"type":"timer","seconds":10}` (countdown
     ring), `{"type":"counter","from":0,"to":50,"suffix":"x"}` (count-up with progress bar), or
     `{"type":"steps","items":["...","..."]}` (a list that builds line by line).
   - `image`: optional local background image path (AI-generated or licensed). Blended and slowly zoomed.
   - `image_prompt`: optional prompt for a free AI illustration from image.pollinations.ai (no key). It is
     often overloaded; when it fails the scene simply keeps the animated background.
3. Write the spec JSON (schema at the top of `render.py`) and render:

       python3 -I render.py spec.json -o video.mp4 --preview   # 15 s, half-res check
       python3 -I render.py spec.json -o video.mp4

   Render speed is roughly 3x real time on 4 CPUs (a 40 s Short takes about 2 minutes, a 10 minute
   video about 30 minutes). Text-to-speech adds about 10 s per scene.
4. Check it: grab 4-5 frames with `ffmpeg -ss <t> -i video.mp4 -frames:v 1 f.png`, look at them,
   and fix any caption that overflows or a colour that hides the text before calling it done.

## Hindi

Set `"lang": "hi"` and write `text` in Devanagari. Use `"voice": "hi-IN-MadhurNeural"` with
`"voice_fallbacks": ["hi-IN-SwaraNeural"]` (Madhur sometimes drops a request; the renderer retries).
Hindi needs the Noto Devanagari font: `apt-get install -y fonts-noto-core`. Captions are not
upper-cased. Hindi runs about 30% longer than English for the same script, so write Shorts at
80-100 words.

Icons need `pip install cairosvg`; the Twemoji set is fetched once with `npm pack @twemoji/svg`.
Credit Twemoji in the video description: "Icons: Twemoji by Twitter, CC-BY 4.0".

## Voices

Default `en-US-AndrewMultilingualNeural` (calm, deep). Alternatives: `en-US-BrianMultilingualNeural`,
`en-GB-RyanNeural`, `en-US-ChristopherNeural`; `hi-IN-MadhurNeural` for Hindi. Set `rate` like `-4%`.

## Rules

- Spoken text only in `text`: no stage directions, no [B-roll] notes.
- Faceless content must still be original: never paste another channel's script.
- YouTube: mark the video as containing synthetic voice if asked in Studio ("Altered or synthetic
  content" applies only to realistic depictions; a narrated motivational video normally does not need it).
