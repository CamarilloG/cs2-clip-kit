"""用 ASS 绘制回合、人数和短字幕。输出与视频采用同一帧时钟。"""
from __future__ import annotations

import math
import re

from highlight_timeline import FPS


def _validate_cues(tl, cues):
    last = -1
    for cue in cues:
        start, end = cue["start"], cue["end"]
        if not (0 <= start < end <= tl["frames"]) or start < last or not str(cue.get("text", "")).strip():
            raise ValueError(f"字幕条目时间或内容无效 {cue}")
        last = end

WHITE, DIM = "FFFFFF", "DCD3C6"
ACCENT, GOLD, DARK = "C8F56B", "6CD6FF", "18120F"  # ASS 使用 BGR


def _stamp(frame):
    cs = math.ceil(frame * 100 / FPS)
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def _label(text):
    return re.sub(r"[\\{}\r\n]", "", str(text)).strip()


class Track:
    def __init__(self, vertical):
        self.width, self.height = (1080, 1920) if vertical else (1920, 1080)
        self.lines = [f"""[Script Info]
ScriptType: v4.00+
PlayResX: {self.width}
PlayResY: {self.height}
ScaledBorderAndShadow: yes
WrapStyle: 2
YCbCr Matrix: TV.709
[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: HUD,Microsoft YaHei,32,&H00FFFFFF,&H00FFFFFF,&H00120F0D,&H70120F0D,-1,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"""]

    def _line(self, a, b, z, text):
        if b > a:
            self.lines.append(f"Dialogue: {z},{_stamp(a)},{_stamp(b)},HUD,,0,0,0,,{text}")

    def box(self, a, b, x, y, w, h, color=DARK, opacity="30"):
        self._line(a, b, 0, rf"{{\an7\pos({x},{y})\p1\c&H{color}&\alpha&H{opacity}&}}"
                            f"m 0 0 l {w} 0 {w} {h} 0 {h} 0 0")

    def text(self, a, b, x, y, size, text, color=WHITE, align=4, extra=""):
        self._line(a, b, 1, rf"{{\an{align}\pos({x},{y})\fs{size}\c&H{color}&{extra}}}" + _label(text))


def overlay(tl, path, *, vertical=False, cues=()):
    _validate_cues(tl, cues)
    track = Track(vertical)
    w = track.width
    margin, y, h = (54, 144, 80) if vertical else (48, 44, 62)
    top = y + h // 2
    side = 186 if vertical else 154
    font = 43 if vertical else 34
    for chapter in tl["chapters"]:
        a, b = chapter["start"], chapter["end"]
        key = chapter["key"].split("r")[0].upper()
        badge = f'{key}   R{chapter["round"]:02}'
        player = _label(chapter["player"])
        if len(player) > 16:
            player = player[:15] + "…"
        name_size = 31 if vertical else 26
        name_w = int(sum(.65 if ord(s) < 128 else .85 for s in player) * name_size) + 22
        track.box(a, b, margin, y, side + name_w, h)
        track.box(a, b, margin, y, 5, h, ACCENT, "00")
        track.text(a, b, margin+side//2+2, top, font, badge, ACCENT, 5, r"\fnArial")
        track.text(a, b, margin+side, top, name_size, player)
        track.box(a, b, w-margin-side, y, side, h)

    for clip in tl["clips"]:
        a, b = clip["start"], clip["end"]
        states = {a: clip["initial"]}
        for e in clip["events"]:
            if e["show"] >= b:
                continue
            if "after" in e:
                states[e["show"]] = e["after"]
            if e["kind"] == "result":
                states[e["show"]] = "回合胜利" if e["won"] else "回合失利"
        changes = sorted(states)
        for start, end in zip(changes, changes[1:] + [b]):
            value = states[start]
            result = isinstance(value, str)
            label = value if result else (f"{value[0]}  v  {value[1]}" if value else clip["side"])
            track.text(start, end, w-margin-side//2, top, font-7 if result else font,
                       label, ACCENT if result else WHITE, 5, "" if result else r"\fnArial")
        kills = [e for e in clip["events"] if e["kind"] == "kill"]
        for i, e in enumerate(kills):
            start = e["show"]
            stop = min(start + 73, b, kills[i+1]["show"] if i+1 < len(kills) else b)
            suffix = " · ".join(e["flags"][:2])
            label = f'{e["count"]} 杀' + ("   " + suffix if suffix else "")
            badge_size = 37 if vertical else 29
            width = (len(suffix) + 4) * badge_size
            by = 1696 if vertical else y + h + 10
            track.box(start, stop, w-margin-width, by, width, h-6, DARK, "24")
            track.text(start, stop, w-margin-width//2, by+(h-6)//2, badge_size, label, GOLD, 5)
        if clip["gap"] >= 5:
            t = f'+{round(clip["gap"])} 秒'
            stop = min(a + 54, b)
            track.text(a, stop, margin+2, 1733 if vertical else y+h+32, 33 if vertical else 27,
                       t, extra=r"\bord2\shad1\fad(60,150)")
    for cue in cues:
        track.text(cue["start"], cue["end"], w//2, 1670 if vertical else 943, 61 if vertical else 55,
                   cue["text"], align=5, extra=r"\bord3\shad2\fad(45,75)")
    path.write_text("\n".join(track.lines) + "\n", encoding="utf-8-sig")
