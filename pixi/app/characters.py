"""Character creation and sprite/pose assets.

Creates a dedicated folder per character with a manifest and pixel-art pose images.
The generation is local (Pillow) so it works offline; Grok is used when available
to enrich persona/voice/greetings from a small brief.
"""
from __future__ import annotations

import colorsys
import json
import random
import re
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from . import config, db, grok

POSES = ["idle", "walk1", "walk2", "walk3", "walk4", "run", "jump", "happy", "sad", "sleep", "surprised", "side", "back"]

PALETTES = {
    "teal":   {"accent":"#44d9f2","hair":"#31d6c8","dark":"#245a72","soft":"#b8f3ff"},
    "green":  {"accent":"#52d89a","hair":"#3d3a38","dark":"#2f6a57","soft":"#c8f7df"},
    "amber":  {"accent":"#f7c24a","hair":"#f0a32f","dark":"#8a5a1f","soft":"#ffe8a8"},
    "pink":   {"accent":"#f4a8c8","hair":"#c9879a","dark":"#7a4560","soft":"#ffd9ea"},
    "violet": {"accent":"#a78bfa","hair":"#7f6aa8","dark":"#4e3f7a","soft":"#ddd3ff"},
    "coral":  {"accent":"#fb7185","hair":"#e86b63","dark":"#8a3f4a","soft":"#ffd0d8"},
    "red":    {"accent":"#dc2626","hair":"#2b1a14","dark":"#5c1414","soft":"#ffd1d1"},
    "blue":   {"accent":"#7dd3fc","hair":"#5b7fd6","dark":"#35507a","soft":"#d7efff"},
}


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "character").lower()).strip("-")
    return s or f"character-{int(time.time())}"


def char_dir(char_id: str) -> Path:
    p = config.AVATARS / char_id
    (p / "images").mkdir(parents=True, exist_ok=True)
    return p


def _palette_from_hex(raw_hex: str) -> dict[str, str] | None:
    h = (raw_hex or "").strip().lstrip("#").lower()
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) != 6 or any(ch not in "0123456789abcdef" for ch in h):
        return None
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    hue, sat, val = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    if sat < 0.18 or val < 0.12:
        return None
    deg = hue * 360.0
    if deg < 15 or deg >= 345: return PALETTES["red"]
    if deg < 70: return PALETTES["amber"]
    if deg < 165: return PALETTES["green"]
    if deg < 200: return PALETTES["teal"]
    if deg < 255: return PALETTES["blue"]
    if deg < 300: return PALETTES["violet"]
    return PALETTES["pink"]


def _pick_palette(color: str, name: str) -> dict[str, str]:
    c = (color or "").strip().lower()
    if c.startswith("#"):
        picked = _palette_from_hex(c)
        if picked is not None:
            return picked
    if "green" in c: return PALETTES["green"]
    if "amber" in c or "yellow" in c or "orange" in c: return PALETTES["amber"]
    if "pink" in c: return PALETTES["pink"]
    if "violet" in c or "purple" in c: return PALETTES["violet"]
    if "coral" in c: return PALETTES["coral"]
    if "red" in c or "crimson" in c or "scarlet" in c: return PALETTES["red"]
    if "blue" in c: return PALETTES["blue"]
    if "teal" in c or "cyan" in c: return PALETTES["teal"]
    # stable pick by name
    keys = list(PALETTES.keys())
    return PALETTES[keys[sum(ord(x) for x in name) % len(keys)]]


def _palette_for_brief(brief: dict[str, Any], color: str, name: str) -> dict[str, str]:
    base = dict(_pick_palette(color, name))
    custom = brief.get("palette")
    if isinstance(custom, dict):
        for key in ("accent", "hair", "dark", "soft"):
            val = str(custom.get(key) or "").strip()
            if val:
                base[key] = val
    return base


def _infer_gender(brief: dict[str, Any]) -> str:
    g = (brief.get("gender") or "").lower().strip()
    if g in ("male","female","neutral"): return g
    text = " ".join(str(brief.get(k,"")) for k in ["name","type","looks","persona","role","voice_id"]).lower()
    if any(w in text for w in ["male","man","boy","he ","him","his","sir","butler","jarvis","atlas","kai"]): return "male"
    if any(w in text for w in ["female","woman","girl","she ","her","lady","pixi","nova","mira"]): return "female"
    return "female"

def _pitch_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _fallback_spec(brief: dict[str, Any]) -> dict[str, Any]:
    name = (brief.get("name") or "Nova").strip()
    ptype = (brief.get("type") or "companion").strip()
    looks = (brief.get("looks") or "cute game character, expressive eyes").strip()
    persona = (brief.get("persona") or "friendly, helpful, lively").strip()
    voice = (brief.get("voice_id") or "pixi").strip()
    from . import voice_dsp
    voice_tone, voice_pitch = voice_dsp.materialize_shaping(
        voice, brief.get("voice_tone"), brief.get("voice_pitch")
    )
    color = brief.get("color") or "#7dd3fc"
    palette = _palette_for_brief(brief, color, name)
    gender = _infer_gender(brief)
    hair = brief.get("hair_style") or ("short" if gender=="male" else random.choice(["bob","long","spiky"]))
    outfit = brief.get("outfit") or ("suit" if gender=="male" else random.choice(["hoodie","jacket","dress","robe"]))
    accessory = brief.get("accessory") or random.choice(["antenna","headset","star","visor","earring","none"])
    return {
        "name": name,
        "type": ptype,
        "role": brief.get("role") or ptype.title(),
        "tagline": brief.get("tagline") or f"{name} is here with you.",
        "persona": persona,
        "looks": looks,
        "voice_id": voice,
        "voice_tone": voice_tone,
        "voice_pitch": voice_pitch,
        "color": color,
        "palette": palette,
        "gender": gender,
        "hair_style": hair,
        "outfit": outfit,
        "accessory": accessory,
        "skin": brief.get("skin", "#f2d6c6"),
        "hair_color": brief.get("hair_color", palette.get("hair")),
        "greetings": [
            f"Hey, {name} here. Ready when you are.",
            f"I was just thinking about what we could do next.",
            f"Systems ready. Want to build something?",
            f"I'm around if you need me.",
        ],
        "thoughts": [
            "I like it when we make progress.",
            "This place feels calmer when we're working together.",
            "I wonder what you're planning next.",
        ],
        "mood_lines": {
            "happy": ["That went nicely.", "I love that energy."],
            "thinking": ["Hmm, let me think...", "Give me a second."],
            "sad": ["Oh... that didn't go as planned.", "We can fix it."],
            "surprised": ["Whoa, didn't expect that.", "Oh! that's new."]
        }
    }


PHOTO_ART_DIRECTION = """You are designing a tiny 2D chibi character for a retro pixel-art indie game, using the attached photo as reference.
Keep the person's key features: skin tone, hair colour and style, facial hair or glasses, clothing colours and silhouette, and distinctive accessories.
Style rules: authentic 16-bit pixel art, large expressive head, tiny body, short arms and legs, clean dark outline, limited harmonious palette with subtle shading, cute and charming. No realism, no 3D, no painterly textures.
The same character is drawn in 13 animation poses (idle, 4 walk frames, run, jump, happy, sad, sleep, surprised, side, back), so the palette and outfit must stay identical across poses.
Reply with ONLY JSON using these keys:
{"name":"a short cute name if the user gave none","gender":"male|female|neutral",
 "skin":"#rrggbb","hair_color":"#rrggbb","hair_style":"short|bob|long|spiky",
 "outfit":"hoodie|jacket|armor|robe|suit|dress","bottom_color":"#rrggbb","boot_color":"#rrggbb",
 "accessory":"antenna|headset|star|visor|earring|glasses|none","color":"#rrggbb",
 "looks":"one short sentence describing the character","role":"short role","tagline":"one short line","persona":"two short sentences of personality"}
Use approximate hex colours sampled from the photo."""

_HAIR_STYLES = ("short", "bob", "long", "spiky")
_OUTFITS = ("hoodie", "jacket", "armor", "robe", "suit", "dress")
_ACCESSORIES = ("antenna", "headset", "star", "visor", "earring", "glasses", "none")


def _hex_or_empty(value: Any) -> str:
    v = str(value or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", v):
        return v.lower()
    return ""


def _lighten(hex_color: str, k: float = 1.35) -> str:
    r, g, b, _ = _rgba(hex_color)
    def adj(v: int) -> int:
        return min(255, int(v + (255 - v) * (k - 1)))
    return f"#{adj(r):02x}{adj(g):02x}{adj(b):02x}"


async def spec_from_photo(image_path: str | Path, brief: dict[str, Any]) -> dict[str, Any]:
    """Extract the person's key visual features from a photo and build a sprite spec."""
    spec = _fallback_spec(brief)
    notes = []
    for k in ("name", "role", "type", "looks", "persona", "tagline", "gender", "hair_style", "outfit", "accessory", "color"):
        if (brief.get(k) or "").strip():
            label = "appearance/looks" if k == "looks" else k
            notes.append(f"{label}: {brief[k]}")
    prompt = PHOTO_ART_DIRECTION
    if notes:
        prompt += "\n\nUser-provided character details (respect these, especially appearance/looks, when designing the art):\n" + "\n".join(notes)
    features: dict[str, Any] = {}
    try:
        from . import agent as agent_mod
        features = await agent_mod.vision_json(str(image_path), prompt, timeout=150)
    except Exception:
        features = {}
    if not features:
        # Fallback: keep the user's brief only; assets still generate locally.
        return spec

    for key in ("looks", "role", "tagline", "persona"):
        if (features.get(key) or "").strip() and not (brief.get(key) or "").strip():
            spec[key] = str(features[key]).strip()
    name = (brief.get("name") or "").strip() or str(features.get("name") or "").strip()
    if name:
        spec["name"] = name

    # An explicit gender chosen by the user always wins over the AI's guess.
    explicit_gender = str(brief.get("gender") or "").strip().lower()
    explicit_gender = explicit_gender if explicit_gender in ("male", "female", "neutral") else ""
    gender = str(features.get("gender") or "").strip().lower()
    if explicit_gender:
        spec["gender"] = explicit_gender
    elif gender in ("male", "female", "neutral"):
        spec["gender"] = gender
    hair_style = str(features.get("hair_style") or "").strip().lower()
    if hair_style in _HAIR_STYLES:
        spec["hair_style"] = hair_style
        if explicit_gender == "male" and not (brief.get("hair_style") or "").strip() and hair_style == "bob":
            spec["hair_style"] = "short"
    outfit = str(features.get("outfit") or "").strip().lower()
    if outfit in _OUTFITS:
        spec["outfit"] = outfit
        if explicit_gender == "male" and not (brief.get("outfit") or "").strip() and outfit == "dress":
            spec["outfit"] = "suit"
    if explicit_gender == "male" and not (brief.get("outfit") or "").strip():
        spec["skirt"] = False
    accessory = str(features.get("accessory") or "").strip().lower()
    if accessory in _ACCESSORIES:
        spec["accessory"] = accessory

    for key in ("skin", "hair_color", "bottom_color", "boot_color", "color"):
        value = _hex_or_empty(features.get(key))
        if value:
            spec[key] = value

    palette = dict(_pick_palette(str(features.get("color") or brief.get("color") or spec.get("color", "")), spec["name"]))
    accent = _hex_or_empty(features.get("color"))
    if accent:
        palette["accent"] = accent
        palette["soft"] = _lighten(accent, 1.45)
        spec["color"] = accent
    spec["palette"] = palette
    spec["photo_based"] = True
    return spec


async def create_from_photo(image_path: str | Path, brief: dict[str, Any], char_id: str = "") -> dict[str, Any]:
    """Create the full 13-pose sprite folder (and avatar) from an uploaded photo."""
    spec = await spec_from_photo(image_path, brief)
    name = (brief.get("name") or spec.get("name") or "Pixel").strip()
    spec["name"] = name
    if not char_id:
        char_id = slug(name)
        base = char_id
        n = 2
        while (config.AVATARS / char_id / "manifest.json").exists():
            existing = load_manifest(char_id)
            if existing and str(existing.get("name", "")).lower() == name.lower():
                break
            char_id = f"{base}-{n}"
            n += 1
    d = char_dir(char_id)
    photo_url = ""
    try:
        with Image.open(image_path) as im:
            im = im.convert("RGB")
            # Reference photo: keep it clear and detailed (no pixelation, no
            # aggressive downscale) because it drives the character's features.
            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
            if max(im.size) > 2048:
                im.thumbnail((2048, 2048), resample)
            im.save(d / "images" / "photo.webp", "WEBP", quality=96, method=6)
        photo_url = f"/api/characters/{char_id}/images/photo.webp"
    except Exception:
        photo_url = ""
    from . import voice_dsp
    tone, pitch = voice_dsp.materialize_shaping(
        spec.get("voice_id") or char_id, spec.get("voice_tone"), spec.get("voice_pitch")
    )
    spec["voice_tone"], spec["voice_pitch"] = tone, pitch
    manifest = generate_assets(char_id, spec)
    if photo_url:
        manifest["photo"] = photo_url
        try:
            manifest["source_photo"] = Path(image_path).name
        except Exception:
            manifest["source_photo"] = ""
        try:
            (d / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    manifest["persona_id"] = char_id
    return manifest


def delete_photo(char_id: str) -> bool:
    """Delete a character's captured/uploaded source photo. Returns True if anything was removed."""
    d = config.AVATARS / char_id
    removed = False
    manifest_path = d / "manifest.json"
    source_name = ""
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}
        source_name = str(manifest.get("source_photo") or "")
        if manifest.get("photo") or manifest.get("source_photo"):
            manifest.pop("photo", None)
            manifest.pop("source_photo", None)
            try:
                manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                removed = True
            except Exception:
                pass
    photo_file = d / "images" / "photo.webp"
    if photo_file.exists():
        try:
            photo_file.unlink()
            removed = True
        except Exception:
            pass
    if source_name:
        upload = (config.UPLOADS / "photos" / Path(source_name).name)
        if upload.exists():
            try:
                upload.unlink()
                removed = True
            except Exception:
                pass
    return removed


async def enrich_spec(brief: dict[str, Any]) -> dict[str, Any]:
    spec = _fallback_spec(brief)
    if not grok.has_key():
        return spec
    prompt = {
        "name": spec["name"], "type": spec["type"], "role": spec.get("role",""), "tagline": spec.get("tagline",""),
        "appearance": spec.get("looks",""), "looks": spec.get("looks",""), "persona": spec.get("persona",""),
        "gender": spec.get("gender",""), "voice_id": spec.get("voice_id",""), "color": spec.get("color",""),
        "hair_style": spec.get("hair_style",""), "outfit": spec.get("outfit",""), "accessory": spec.get("accessory",""),
    }
    system = (
        "You create game character profiles. Return ONLY JSON with keys: "
        "name, role, tagline, persona, looks, voice_id, color, hair_style (bob|long|short|spiky), "
        "outfit (hoodie|jacket|armor|robe|suit|dress), accessory (antenna|headset|star|visor|earring|none), "
        "greetings (array of 4 short in-character lines), thoughts (array of 3 short idle thoughts), "
        "mood_lines (object with happy,thinking,sad,surprised arrays of 2 short lines). "
        "Keep it warm, concise, PG, and consistent with the requested type. "
        "IMPORTANT: respect the user's appearance/looks description when choosing hair_style, outfit, accessory, colors, and the looks summary. "
        "If the user explicitly provided hair_style/outfit/accessory/gender/color, keep them."
    )
    try:
        out = await grok.json_task(system, json.dumps(prompt), max_tokens=700)
        if isinstance(out, dict):
            for k in ["name","role","tagline","persona","looks","voice_id","color","hair_style","outfit","accessory","greetings","thoughts","mood_lines"]:
                if k in out and out[k]:
                    # never override explicit user choices
                    if k in ("hair_style","outfit","accessory","gender","color","voice_id") and str(brief.get(k) or "").strip():
                        continue
                    spec[k] = out[k]
            spec["palette"] = _palette_for_brief(brief, spec.get("color",""), spec["name"])
    except Exception:
        pass
    # Preserve explicit appearance text / palette overrides
    if str(brief.get("looks") or "").strip():
        spec["looks"] = str(brief.get("looks")).strip()
    if str(brief.get("skin") or "").strip():
        spec["skin"] = str(brief.get("skin")).strip()
    if isinstance(brief.get("palette"), dict):
        spec["palette"] = _palette_for_brief(brief, spec.get("color",""), spec["name"])
    return spec


def _rgba(hex_color: str, a: int = 255) -> tuple[int,int,int,int]:
    h = hex_color.lstrip('#')
    if len(h) != 6: return (120,120,120,a)
    return (int(h[0:2],16), int(h[2:4],16), int(h[4:6],16), a)


def _shade(hex_color: str, k: float) -> tuple[int,int,int,int]:
    r,g,b,_ = _rgba(hex_color)
    def adj(v):
        return min(255, int(v + (255-v)*(k-1))) if k >= 1 else max(0, int(v*k))
    return (adj(r),adj(g),adj(b),255)


def _draw_pose(spec: dict[str, Any], pose: str, size: int = 32) -> Image.Image:
    W=H=size
    img = Image.new("RGBA",(W,H),(0,0,0,0))
    px = img.putpixel
    def P(x,y,c):
        if 0<=x<W and 0<=y<H: px((x,y),c)
    def R(x0,y0,x1,y1,c):
        for y in range(y0,y1+1):
            for x in range(x0,x1+1): P(x,y,c)

    pal = spec.get("palette") or PALETTES["teal"]
    skin = _rgba(spec.get("skin","#f2d6c6")); skin2=_shade(spec.get("skin","#f2d6c6"),0.82)
    hair = _rgba(spec.get("hair_color", pal.get("hair","#31d6c8"))); hair2=_shade(spec.get("hair_color", pal.get("hair","#31d6c8")),0.72); hair3=_shade(spec.get("hair_color", pal.get("hair","#31d6c8")),1.25)
    acc = _rgba(pal.get("accent","#44d9f2")); acc2=_shade(pal.get("accent","#44d9f2"),0.72); acc3=_shade(pal.get("accent","#44d9f2"),1.25)
    line=(28,34,48,160); white=(248,251,255,255); eye=(34,42,58,255)

    # pose offsets
    ox=oy=0
    arm=0
    leg=0
    squish=0
    jump = pose=="jump"
    run = pose=="run"
    side = pose=="side"
    back = pose=="back"
    sleep = pose=="sleep"
    happy = pose=="happy"
    sad = pose=="sad"
    surprised = pose=="surprised"
    if pose=="walk1": leg=1
    if pose=="walk2": leg=-1
    if pose=="walk3": leg=1; ox=0
    if pose=="walk4": leg=-1
    if run: leg=2; ox=1
    if jump: oy=-3; leg=1
    if happy: arm=-2; oy=-1
    if sad: oy=1
    if surprised: oy=-1

    # shadow
    sy = 28 if not jump else 30
    for x in range(10,22):
        for y in range(sy,sy+2):
            dx=(x-15.5)/6; dy=(y-(sy+0.5))/1.2
            if dx*dx+dy*dy<1: P(x,y,(0,0,0,70))

    if sleep:
        # curled sleeping
        R(10,22,22,26,acc); R(11,20,20,22,hair); R(13,21,18,24,skin)
        P(14,22,eye); P(17,22,eye); P(15,24,(196,112,126,255))
        for i,(x,y) in enumerate([(23,18),(24,16),(25,14)]): P(x,y,(180,220,255,200))
        return img

    # legs/boots
    boot=_rgba(spec.get("boot_color","#394055")); boot2=_shade(spec.get("boot_color","#394055"),0.7)
    lx=leg; rx=-leg
    R(12+ox-lx,24+oy,14+ox-lx,27+oy,boot); R(17+ox+rx,24+oy,19+ox+rx,27+oy,boot)
    R(11+ox-lx,27+oy,14+ox-lx,28+oy,boot2); R(17+ox+rx,27+oy,20+ox+rx,28+oy,boot2)
    # bottom
    bot=_rgba(spec.get("bottom_color","#4a5878")); bot2=_shade(spec.get("bottom_color","#4a5878"),0.75)
    outfit = spec.get("outfit","hoodie")
    is_skirt = outfit in ("dress","skirt","robe") or (spec.get("skirt") is True)
    if is_skirt:
        for y in range(20,25):
            w=4+(y-20)
            for x in range(16-w,16+w): P(x+ox,y+oy, bot if (x+y)%3 else bot2)
        R(13+ox,20+oy,18+ox,21+oy,bot)
    else:
        R(12+ox-lx//2,20+oy,14+ox-lx//2,26+oy,bot); R(17+ox+rx//2,20+oy,19+ox+rx//2,26+oy,bot); R(15+ox,20+oy,16+ox,23+oy,bot2)
    # top
    male = spec.get('gender') == 'male'
    R(11+ox,14+oy,20+ox,20+oy,acc); R(11+ox,14+oy,20+ox,15+oy,acc3); R(11+ox,19+oy,20+ox,20+oy,acc2)
    if male:
        R(10+ox,15+oy,11+ox,21+oy,acc2); R(20+ox,15+oy,21+ox,21+oy,acc2)  # broader shoulders
    R(10+ox,15+oy+arm,11+ox,20+oy+arm//2,acc2); R(20+ox,15+oy-arm,21+ox,20+oy-arm//2,acc2)
    R(9+ox,20+oy+arm//2,10+ox,21+oy+arm//2,skin); R(21+ox,20+oy-arm//2,22+ox,21+oy-arm//2,skin)
    R(11+ox,19+oy,20+ox,19+oy,_rgba(pal.get("soft","#b8f3ff"),200))
    P(15+ox,19+oy,(255,245,180,255)); P(16+ox,19+oy,(255,245,180,255))
    R(15+ox,13+oy,16+ox,14+oy,skin2)
    # hair back
    hs = spec.get("hair_style","bob")
    for y in range(4,18):
        for x in range(9,23):
            draw=False
            if hs=='long': draw = ((x-15.5)**2/36 + (y-9)**2/45 <= 1.0) or (x in (10,11,20,21) and 8<=y<=17)
            elif hs=='bob': draw = ((x-15.5)**2/32 + (y-8.5)**2/24 <= 1.0) and y<=15 and not (12<=x<=19 and y>=13)
            elif hs=='short': draw = ((x-15.5)**2/24 + (y-7.5)**2/11 <= 1.0) and y<=11
            elif hs=='spiky': draw = ((x-15.5)**2/26 + (y-8)**2/12 <= 1.0) and y<=11
            if draw: P(x+ox,y+oy,hair)
    if hs=='spiky':
        for (x,y) in [(11,4),(13,3),(15,2),(17,3),(19,4)]:
            P(x+ox,y+oy,hair); P(x+ox,y+1+oy,hair)
    # face
    R(12+ox,8+oy,19+ox,13+oy,skin); R(12+ox,13+oy,19+ox,14+oy,skin2)
    R(13+ox,8+oy,18+ox,8+oy,skin)
    P(11+ox,10+oy,skin2); P(20+ox,10+oy,skin2)
    # bangs
    R(12+ox,6+oy,19+ox,7+oy,hair)
    for (x,y) in [(12,8),(13,9),(14,8),(15,9),(16,8),(17,9),(18,8),(19,9)]:
        P(x+ox,y+oy,hair)
    for (x,y) in [(13,6),(14,6),(18,6)]: P(x+ox,y+oy,hair3)
    # eyes
    if back:
        R(12+ox,6+oy,19+ox,13+oy,hair); R(12+ox,9+oy,19+ox,14+oy,hair2)
    elif side:
        ex=16+ox
        P(ex,10+oy,white); P(ex+1,10+oy,eye); P(ex,11+oy,white); P(ex+1,11+oy,eye)
        P(14+ox,9+oy,hair2); P(15+ox,9+oy,hair2)
        P(17+ox,12+oy,skin2); P(16+ox,13+oy,(196,112,126,255))
    else:
        for ex in (13+ox,17+ox):
            ey=10+oy
            if happy:
                P(ex,ey+1,(60,60,70,255)); P(ex+1,ey+1,(60,60,70,255)); P(ex,ey,(0,0,0,0))
            elif sad:
                P(ex,ey+1,white); P(ex+1,ey+1,eye); P(ex,ey,white); P(ex+1,ey,white)
            elif surprised:
                R(ex,ey,ex+1,ey+2,white); P(ex+1,ey+1,eye); P(ex,ey,white)
            else:
                P(ex,ey,white); P(ex+1,ey,white); P(ex,ey+1,white); P(ex+1,ey+1,eye)
        # brows
        brow_y = 9+oy + (-1 if surprised else (1 if sad else 0))
        P(13+ox,brow_y,hair2); P(14+ox,brow_y,hair2); P(17+ox,brow_y,hair2); P(18+ox,brow_y,hair2)
        # mouth
        my=13+oy
        if happy:
            P(15+ox,my,(196,112,126,255)); P(16+ox,my,(196,112,126,255)); P(14+ox,my-1,(196,112,126,180)); P(17+ox,my-1,(196,112,126,180))
        elif sad:
            P(15+ox,my+1,(196,112,126,255)); P(16+ox,my+1,(196,112,126,255))
        elif surprised:
            R(15+ox,my,16+ox,my+1,(196,112,126,255))
        else:
            P(15+ox,my,(196,112,126,255)); P(16+ox,my,(196,112,126,255))
        # blush
        P(12+ox,12+oy,(242,163,179,140)); P(19+ox,12+oy,(242,163,179,140))

    # accessory
    acs = spec.get("accessory","antenna")
    if acs=="antenna":
        P(16+ox,3+oy,acc); P(16+ox,4+oy,acc2); P(16+ox,5+oy,acc2); P(15+ox,2+oy,acc3); P(16+ox,2+oy,(255,255,255,220)); P(17+ox,2+oy,acc3)
    elif acs=="headset":
        for y in range(6,13): P(10+ox,y+oy,(90,100,120,255)); P(21+ox,y+oy,(90,100,120,255))
        for x in range(11,21): P(x+ox,5+oy,(90,100,120,255))
        R(9+ox,10+oy,10+ox,12+oy,acc)
    elif acs=="visor":
        R(12+ox,9+oy,19+ox,9+oy,(120,235,255,110)); P(11+ox,9+oy,acc); P(20+ox,9+oy,acc)
    elif acs=="star":
        for (x,y) in [(20,4),(19,5),(20,5),(21,5),(20,6)]: P(x+ox,y+oy,(255,230,120,255))
    elif acs=="earring":
        P(11+ox,11+oy,acc3); P(20+ox,11+oy,acc3)
    elif acs=="glasses":
        gf=(52,58,74,235)
        R(11+ox,9+oy,20+ox,9+oy,gf)
        R(11+ox,12+oy,20+ox,12+oy,gf)
        P(11+ox,10+oy,gf); P(11+ox,11+oy,gf)
        P(20+ox,10+oy,gf); P(20+ox,11+oy,gf)
        P(15+ox,10+oy,gf); P(16+ox,10+oy,gf)

    # outline
    out=Image.new('RGBA',(W,H),(0,0,0,0))
    src=img.load()
    for y in range(H):
        for x in range(W):
            if src[x,y][3]==0:
                for nx,ny in ((x-1,y),(x+1,y),(x,y-1),(x,y+1)):
                    if 0<=nx<W and 0<=ny<H and src[nx,ny][3]>80:
                        out.putpixel((x,y),line); break
    return Image.alpha_composite(out,img)


def _up(img: Image.Image, scale: int = 8) -> Image.Image:
    return img.resize((img.size[0]*scale, img.size[1]*scale), Image.Resampling.NEAREST)


def generate_assets(char_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    d = char_dir(char_id)
    # poses
    pose_files = {}
    sheet_images = []
    for pose in POSES:
        frame = _draw_pose(spec, pose, 32)
        up = _up(frame, 8)
        out_path = d / "images" / f"{pose}.webp"
        up.save(out_path, "WEBP", quality=92, method=6)
        pose_files[pose] = f"/api/characters/{char_id}/images/{pose}.webp"
        sheet_images.append(up)

    # sheet
    cols = len(sheet_images)
    cw, ch = sheet_images[0].size
    sheet = Image.new("RGBA", (cols*cw, ch), (255,255,255,255))
    for i, im in enumerate(sheet_images):
        sheet.paste(im, (i*cw, 0), im)
    sheet.save(d / "images" / "sheet.webp", "WEBP", quality=92, method=6)

    # profile/face
    face = _draw_pose(spec, "idle", 32)
    face_up = _up(face, 8)
    face_crop = face_up.crop((56, 20, 200, 172)).resize((256,256), Image.Resampling.NEAREST)
    face_crop.save(d / "images" / "profile.webp", "WEBP", quality=92, method=6)
    face_crop.save(d / "images" / "face.webp", "WEBP", quality=92, method=6)
    face_up.save(d / "images" / "avatar.webp", "WEBP", quality=92, method=6)

    manifest = {
        "id": char_id,
        "name": spec.get("name"),
        "type": spec.get("type"),
        "role": spec.get("role"),
        "tagline": spec.get("tagline"),
        "persona": spec.get("persona"),
        "looks": spec.get("looks"),
        "voice_id": spec.get("voice_id","pixi"),
        "voice_tone": spec.get("voice_tone", ""),
        "voice_pitch": spec.get("voice_pitch"),
        "color": spec.get("color","#7dd3fc"),
        "palette": spec.get("palette"),
        "gender": spec.get("gender",""),
        "hair_style": spec.get("hair_style"),
        "outfit": spec.get("outfit"),
        "accessory": spec.get("accessory"),
        "greetings": spec.get("greetings",[]),
        "thoughts": spec.get("thoughts",[]),
        "mood_lines": spec.get("mood_lines",{}),
        "spec": spec,
        "poses": pose_files,
        "sheet": f"/api/characters/{char_id}/images/sheet.webp",
        "profile": f"/api/characters/{char_id}/images/profile.webp",
        "avatar_img": f"/api/characters/{char_id}/images/avatar.webp",
        "avatar_face": f"/api/characters/{char_id}/images/face.webp",
        "created_at": int(time.time()),
    }
    (d / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def load_manifest(char_id: str) -> dict[str, Any] | None:
    for base in (config.AVATARS, config.CHARACTERS):
        p = base / char_id / "manifest.json"
        if p.exists():
            try: return json.loads(p.read_text(encoding="utf-8"))
            except Exception: return None
    return None


def mood_pose(text: str) -> str:
    t = (text or "").lower()
    if any(w in t for w in ["error","failed","sorry","can't","cannot","sad","unfortunately"]): return "sad"
    if any(w in t for w in ["done","great","ready","success","nice","love","happy","awesome","perfect"]): return "happy"
    if any(w in t for w in ["wow","whoa","surprise","unexpected","oh!"]): return "surprised"
    if any(w in t for w in ["thinking","let me","checking","looking","hmm","working on"]): return "side"
    return "idle"


def _upsert_persona(char_id: str, spec: dict[str, Any], manifest: dict[str, Any], skillset: str) -> None:
    with db.connect() as conn:
        existing = conn.execute(
            "select id, voice_id, voice_tone, voice_pitch from personas where id=?", (char_id,)
        ).fetchone()
        ts = db.now()
        gender = str(spec.get("gender") or "").strip().lower()
        mon_enabled = 1 if spec.get("monitor_enabled") else 0
        mon_interval = max(1, min(24 * 60, int(spec.get("monitor_interval_min") or 30)))
        mon_prompt = str(spec.get("monitor_prompt") or "").strip()
        name = "System Monitor" if mon_enabled else spec["name"]
        role = (spec.get("role") or "Companion")
        tagline = (spec.get("tagline") or "")
        if mon_enabled:
            role = role or "System monitor"
            tagline = tagline or "Watches for critical issues and alerts the manager."
        existing_tone = ""
        existing_pitch = None
        existing_voice_id = ""
        if existing is not None:
            try:
                existing_voice_id = existing["voice_id"] or ""
                existing_tone = existing["voice_tone"] or ""
                existing_pitch = existing["voice_pitch"]
            except (KeyError, IndexError):
                pass
        if "voice_tone" in spec:
            voice_tone = str(spec.get("voice_tone") or "").strip()
        else:
            voice_tone = existing_tone
        if "voice_pitch" in spec:
            voice_pitch = _pitch_or_none(spec.get("voice_pitch"))
        else:
            voice_pitch = existing_pitch
        from . import voice_dsp
        voice_tone, voice_pitch = voice_dsp.materialize_shaping(
            spec.get("voice_id") or existing_voice_id or char_id,
            voice_tone, voice_pitch,
        )
        if existing:
            conn.execute("""update personas set name=?, role=?, tagline=?, system_prompt=?, voice_id=?, gender=?, language=?,
                avatar=?, avatar_img=?, color=?, skillset=?, voice_tone=?, voice_pitch=?, monitor_enabled=?, monitor_interval_min=?, monitor_prompt=?, updated_at=? where id=?""",
                (name, role, tagline, spec.get("persona",""),
                 spec.get("voice_id","pixi"), gender, "auto", (name[:1] or "C").upper(),
                 manifest["avatar_img"], spec.get("color","#7dd3fc"), skillset, voice_tone, voice_pitch,
                 mon_enabled, mon_interval, mon_prompt, ts, char_id))
        else:
            conn.execute("""insert into personas(id,name,role,tagline,system_prompt,voice,voice_id,voice_tone,voice_pitch,gender,language,avatar,avatar_img,color,skillset,monitor_enabled,monitor_interval_min,monitor_prompt,monitor_last_run,is_active,created_at,updated_at)
                values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (char_id, name, role, tagline, spec.get("persona",""),
                 "", spec.get("voice_id","pixi"), voice_tone, voice_pitch, gender, "auto", (name[:1] or "C").upper(),
                 manifest["avatar_img"], spec.get("color","#7dd3fc"), skillset, mon_enabled, mon_interval, mon_prompt, 0, 0, ts, ts))


async def create_from_brief(brief: dict[str, Any]) -> dict[str, Any]:
    asset_id = str(brief.get("asset_id") or "").strip()
    skillset = (brief.get("skillset") or "").strip()
    if asset_id and load_manifest(asset_id):
        # Reuse the sprite folder already generated from a photo; fill in details and re-render.
        old = load_manifest(asset_id) or {}
        spec = dict(old.get("spec") or {})
        if not spec:
            spec = await enrich_spec(brief)
        for key in ("name", "role", "tagline", "persona", "looks", "type", "color", "voice_id",
                    "gender", "hair_style", "outfit", "accessory", "voice_tone",
                    "skin", "hair_color", "bottom_color", "boot_color", "skirt",
                    "greetings", "thoughts", "mood_lines", "palette",
                    "monitor_enabled", "monitor_interval_min", "monitor_prompt"):
            value = brief.get(key)
            if isinstance(value, str):
                value = value.strip()
            if value:
                spec[key] = value
        if isinstance(brief.get("palette"), dict):
            spec["palette"] = _palette_for_brief(brief, spec.get("color", ""), spec.get("name", ""))
        if "voice_pitch" in brief and brief.get("voice_pitch") is not None and str(brief.get("voice_pitch")).strip() != "":
            parsed_pitch = _pitch_or_none(brief.get("voice_pitch"))
            if parsed_pitch is not None:
                spec["voice_pitch"] = parsed_pitch
        from . import voice_dsp
        tone, pitch = voice_dsp.materialize_shaping(
            spec.get("voice_id") or asset_id, spec.get("voice_tone"), spec.get("voice_pitch")
        )
        spec["voice_tone"], spec["voice_pitch"] = tone, pitch
        if not (spec.get("name") or "").strip():
            spec["name"] = "Pixel"
        chosen_gender = str(brief.get("gender") or "").strip().lower()
        if chosen_gender in ("male", "female", "neutral"):
            spec["gender"] = chosen_gender
            if chosen_gender == "male":
                spec["skirt"] = False
                if str(spec.get("outfit") or "").lower() == "dress":
                    spec["outfit"] = "suit"
        if not (brief.get("skillset") or "").strip():
            skillset = (old.get("skillset") or spec.get("skillset") or "").strip()
        manifest = generate_assets(asset_id, spec)
        if old.get("photo"):
            manifest["photo"] = old["photo"]
            try:
                (char_dir(asset_id) / "manifest.json").write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
        _upsert_persona(asset_id, spec, manifest, skillset)
        manifest["persona_id"] = asset_id
        manifest["skillset"] = skillset
        return manifest

    spec = await enrich_spec(brief)
    from . import voice_dsp
    tone, pitch = voice_dsp.materialize_shaping(
        spec.get("voice_id") or "pixi", brief.get("voice_tone"), brief.get("voice_pitch")
    )
    spec["voice_tone"], spec["voice_pitch"] = tone, pitch
    char_id = slug(spec.get("name") or "character")
    # avoid collisions
    base = char_id
    n = 2
    while (config.AVATARS / char_id / "manifest.json").exists():
        # if same name exists but creating a different one, suffix
        existing = load_manifest(char_id)
        if not existing or existing.get("name","").lower() != spec.get("name","").lower():
            char_id = f"{base}-{n}"; n += 1
        else:
            break
    manifest = generate_assets(char_id, spec)

    # create persona in DB
    skillset = (spec.get("skillset") or brief.get("skillset") or skillset or "").strip()
    _upsert_persona(char_id, spec, manifest, skillset)
    manifest["persona_id"] = char_id
    manifest["skillset"] = skillset
    return manifest
