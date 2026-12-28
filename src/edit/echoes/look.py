"""宽银幕构图、实录深度拉焦、运动快门和片名。所有输入均为 BGR。"""
from __future__ import annotations

from functools import lru_cache
import math
import os
from pathlib import Path

import cv2 as cv
import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONTS = Path(os.environ.get("WINDIR", "C:/Windows"))/"Fonts"


def smooth(v):
    t = min(1., max(0., v))
    return t*t*(3-2*t)


def param(spec, u):
    if isinstance(spec, (list, tuple)):
        return float(np.interp(u, np.linspace(0, 1, len(spec)), spec))
    return float(spec)


@lru_cache(32)
def grade_lut(style, ev):
    # 暖色高光，蓝灰暗部；正午地图的白墙保留纹理。
    x = np.arange(256, dtype="f")
    side = np.array([0, 16, 38, 67, 105, 144, 183, 218, 241, 255])
    curve = [4, 9, 20, 42, 85, 143, 189, 221, 239, 249]
    if style == "shade":
        curve = [3, 11, 30, 60, 106, 157, 201, 225, 241, 249]
    elif style == "sun":
        curve = [3, 7, 16, 32, 68, 122, 172, 214, 237, 249]
    elif style == "night":
        curve = [2, 5, 14, 31, 62, 99, 148, 194, 228, 253]
    v = np.interp(x * 2**ev, side, curve)
    blue = np.interp(v, [0, 30, 95, 189, 255], [6, 8, 1, -10, -5])
    green = np.interp(v, [0, 100, 190, 255], [2, 0, 1, -1])
    red = np.interp(v, [0, 40, 150, 230, 255], [-2, -2, 6, 6, 3])
    if style == "steel":
        blue += 5
        red -= 5
    return np.clip(np.stack([v+blue, v+green, v+red], axis=1), 0, 255).round().astype("uint8")[None]


def lerp(a, b, mask):
    if mask.ndim == 2:
        mask = cv.cvtColor(mask, cv.COLOR_GRAY2BGR)
    return cv.add(cv.multiply(a, 255-mask, scale=1/255), cv.multiply(b, mask, scale=1/255))


def scaled_blur(img, sigma):
    if sigma < .45:
        return img
    h, w = img.shape[:2]
    shrink = max(1, int(sigma/1.75))
    small = cv.resize(img, (w//shrink, h//shrink), interpolation=cv.INTER_AREA) if shrink>1 else img
    small = cv.GaussianBlur(small, (0, 0), sigma/shrink)
    return cv.resize(small, (w, h)) if shrink>1 else small


def lens(img, depth, focus, fstop):
    # 深度为 4..1024 游戏单位的线性 8 位分轨；留出焦平面两侧的容差。
    if depth is None or fstop < .01:
        return img
    x = np.arange(256)*4 + 4
    blur = np.maximum(0, np.abs(focus/x - 1)-.225)
    lut = np.clip(blur*255*fstop*1.4, 0, 245).astype("uint8")
    mask = cv.GaussianBlur(cv.LUT(depth, lut), (5, 5), 1.3)
    soft = scaled_blur(img, img.shape[1]/1920 * (3+4*fstop))
    return lerp(img, soft, mask)


@lru_cache(8)
def corners(w, h, power):
    y, x = np.ogrid[-1:1:h*1j, -1:1:w*1j]
    r = (.63*x*x+.45*y*y)
    shade = 1.0 - power*np.clip(r**1.30, 0, 1)
    return cv.cvtColor((255*shade).astype("uint8"), cv.COLOR_GRAY2BGR)


def grade(img, style, ev, vignette, bloom):
    h, w = img.shape[:2]
    img = cv.LUT(img, grade_lut(style, ev))
    img = cv.multiply(img, corners(w, h, vignette), scale=1/255)
    if bloom > .001:
        prev = cv.resize(img, (w//6, h//6), interpolation=cv.INTER_LINEAR)
        # 只从实录亮部采样，高光周围保留局部明暗。
        bright = cv.subtract(prev, (184, 180, 171, 0))
        halo = cv.GaussianBlur(bright, (0, 0), 2.8)
        img = cv.addWeighted(img, 1., cv.resize(halo, (w, h)), bloom, 0)
    return img


def streak(img, direction, strength):
    if strength < .008 or direction == "cut":
        return img
    h, w = img.shape[:2]
    if direction in ("left", "right", "up", "down"):
        k = max(1, round(w*.12*strength))
        return cv.blur(img, (k, 1) if direction in ("left", "right") else (1, k))
    # 镜头光轴上的多重曝光；对焦点始终保持在画面中心。
    small = cv.resize(img, (w//2, h//2))
    total = small.astype(np.uint16)
    for i in range(1, 8):
        zoom = 1 + ((.16 if direction=="pull" else .27)*strength*i/7)
        rot = (-6.5*strength*i/7) if direction=="spin" else 0
        m = cv.getRotationMatrix2D((w/4, h/4), rot, zoom)
        total += cv.warpAffine(small, m, (w//2, h//2), borderMode=cv.BORDER_REFLECT_101).astype(np.uint16)
    blur = cv.resize(cv.convertScaleAbs(total, alpha=1/8), (w, h))
    alpha = min(.96, strength*1.4)
    return cv.addWeighted(img, 1.-alpha, blur, alpha, 0)


def crop(img, zoom, angle, dx, dy, size):
    w, h = size
    sh, sw = img.shape[:2]
    # 变焦与旋转均从真实的全幅上下余量取景。
    if abs(dx)>=.5 or abs(dy)>=.5:
        raise ValueError("构图中心超出画面")
    s, c = abs(math.sin(math.radians(angle))), abs(math.cos(math.radians(angle)))
    zoom = max(zoom, (c+s*h/w)/(1.-2*abs(dx)), (s+c*h/w)*sw/sh/(1.-2*abs(dy)))
    centre = (sw*(.5+dx), sh*(.5+dy))
    m = cv.getRotationMatrix2D(centre, angle, w/sw*zoom)
    m[:, 2] += np.array([w/2-centre[0], h/2-centre[1]])
    if abs(zoom-1)<1e-5 and abs(angle)+abs(dx)+abs(dy)<1e-5 and w==sw:
        top = (sh-h)//2
        return img[top:top+h].copy()
    return cv.warpAffine(img, m, size, flags=cv.INTER_LINEAR, borderMode=cv.BORDER_REFLECT_101)


@lru_cache(8)
def optic(w, h):
    y, x = np.ogrid[:h, :w]
    dist = np.hypot(x-w*.5, y-h*.5)/(w*.213)
    ring = np.clip((1.015-dist)*22, 0, 1)*(1-.38*dist**4).clip(.05, 1)
    return cv.cvtColor(np.round(255*ring).astype("uint8"), cv.COLOR_GRAY2BGR)


def reticle(frame, scoped, strength=1.):
    h, w = frame.shape[:2]
    s = w/1920
    x, y = w//2, h//2
    if scoped:
        frame = cv.multiply(frame, optic(w, h), scale=1/255)
        cv.line(frame, (0, y), (w, y), (3, 3, 3), 1, cv.LINE_AA)
        cv.line(frame, (x, 0), (x, h), (4, 4, 4), 1, cv.LINE_AA)
    elif strength:
        segs = [((x+i*round(4*s), y), (x+i*round(11*s), y)) for i in (-1, 1)]
        segs += [((x, y+i*round(4*s)), (x, y+i*round(11*s))) for i in (-1, 1)]
        for color, rad in [((10, 21, 12), max(1,round(3*s))), ((85, 239, 104), max(1,round(s)))]:
            for a, b in segs:
                cv.line(frame, a, b, color, rad, cv.LINE_AA)
    return frame


def tracked(text, font, tracking, height):
    face = ImageFont.truetype(str(FONTS/font), height)
    widths = [face.getlength(c) for c in text]
    image = Image.new("L", (math.ceil(sum(widths)+tracking*len(widths)+height), 2*height))
    draw = ImageDraw.Draw(image)
    x = height*.3
    for c, width in zip(text, widths):
        draw.text((round(x), height*1.25), c, font=face, fill=255, anchor="ls")
        x += width+tracking
    return np.asarray(image.crop(image.getbbox())).copy()


# 片名的几何字形，坐标为 100 单位字高。字形面与内孔分别栅格化。
GLYPHS = {
    "A": (102, [(0,100),(36,0),(66,0),(102,100),(76,100),(69,79),(34,79),(26,100)],
          [(41,59),(51,26),(62,59)]),
    "F": (84, [(0,100),(0,0),(84,0),(84,22),(25,22),(25,42),(74,42),(74,63),(25,63),(25,100)]),
    "T": (92, [(0,22),(0,0),(92,0),(92,22),(59,22),(59,100),(33,100),(33,22)]),
    "E": (85, [(0,0),(85,0),(85,21),(25,21),(25,39),(75,39),(75,60),(25,60),(25,79),(85,79),(85,100),(0,100)]),
    "R": (93, [(0,0),(78,0),(91,13),(91,52),(77,66),(93,100),(65,100),(49,67),(25,67),(25,100),(0,100)],
          [(25,21),(60,21),(66,27),(66,41),(60,47),(25,47)]),
    "I": (26, [(0,0),(26,0),(26,100),(0,100)]),
    "M": (111, [(0,0),(32,0),(55,51),(79,0),(111,0),(111,100),(87,100),(87,39),(66,85),(45,85),(24,39),(24,100),(0,100)]),
    "G": (94, [(16,0),(79,0),(94,15),(94,32),(69,32),(69,26),(64,21),(31,21),(25,27),(25,73),(31,79),(64,79),(69,74),(69,62),(48,62),(48,43),(94,43),(94,86),(80,100),(16,100),(0,84),(0,16)]),
}


def wordmark():
    x = 0
    out = np.zeros((201, 2300), np.uint8)
    for c in "AFTERIMAGE":
        width, *polys = GLYPHS[c]
        for j, poly in enumerate(polys):
            points = (np.asarray(poly, np.int32)+[x, 0])*2
            cv.fillPoly(out, [points.astype("int32")], 0 if j else 255, cv.LINE_AA)
        x += width + 22
    return out[:, :(x-22)*2+1]


@lru_cache(24)
def type_mask(text):
    if text == "AFTERIMAGE":
        return wordmark()
    cn = not text.isascii()
    return tracked(text, "msyhbd.ttc" if cn else "ariblk.ttf", 44 if cn else 19, 142)


@lru_cache(6)
def halo_mask(w, h):
    y, x = np.ogrid[-1:1:h*1j, -1:1:w*1j]
    return np.exp(-1.25*x*x-.65*y*y).astype("float32")


def backlight(img, z, near, far):
    """利用原场景纵深保留近处人物剪影，远处向暖色雾光过渡。"""
    if z is None or far <= near:
        raise ValueError("剪影镜头需要深度及近、远两个焦面")
    curve = np.clip((np.arange(256)*4.+4-near)/(far-near), 0, 1)
    distance = scaled_blur(cv.LUT(z, np.float32(curve**.79)), img.shape[1]/550)
    weight = (distance*halo_mask(*img.shape[1::-1])*.92).clip(0, 1)
    out = cv.convertScaleAbs(img, alpha=.39, beta=2)
    tint = cv.merge([weight*156, weight*187, weight*222])
    return cv.add(out, cv.convertScaleAbs(tint))


def flare(img, y, u, intensity):
    """片名字面的一次水平扫光。"""
    h,w = img.shape[:2]
    x = (.19+.62*smooth((u-.08)/.82))*w
    height = min(y,h-y,round(.14*h))
    if height < 1:
        return
    yy,xx = np.ogrid[-height:height,:w]
    line = np.exp(-((xx-x)/(.27*w))**2-((yy*1920/w)/5.8)**2)
    spot = np.exp(-((xx-x)/(.043*w))**2-((yy*1920/w)/51)**2)
    level = np.clip((line*.73+spot)*intensity,0,1).astype("float32")
    area = img[y-height:y+height]
    cv.add(area,cv.convertScaleAbs(cv.merge([level*42,level*75,level*92])),dst=area)


def title(img, line, t):
    w, h = img.shape[1], img.shape[0]
    u = (t-line["at"])/line["dur"]
    if not 0 <= u < 1:
        return img
    fade = min(smooth(u/.14), smooth((1.-u)/.13))
    scale = 1. + (u-.5)*line.get("grow", .055)
    for num, (label, scale0, offset) in enumerate(line["lines"]):
        mask = type_mask(label)
        tw = max(10, int(w*scale0*scale))
        th = max(2, round(tw*mask.shape[0]/mask.shape[1]))
        mask = cv.resize(mask, (tw, th), interpolation=cv.INTER_AREA)
        pad = round(65*w/1920)
        y0 = round(h*(.5+offset)-th*.5)
        x0 = (w-tw)//2
        field = np.zeros((th+2*pad,tw+2*pad), np.uint8)
        field[pad:pad+th,pad:pad+tw] = mask
        layer = img[y0-pad:y0+th+pad, x0-pad:x0+tw+pad]
        if layer.shape[:2] != field.shape:
            raise ValueError(f"标题越界 {label}")
        glow = scaled_blur(field, max(3, w*.009))
        halo = cv.merge([glow//8, cv.convertScaleAbs(glow, alpha=.48), cv.convertScaleAbs(glow, alpha=.78)])
        shade = np.clip(cv.Sobel(field, cv.CV_32F, 0,1,ksize=3)/25, -32, 36)
        yy, xx = np.ogrid[:field.shape[0],:field.shape[1]]
        sweep = 32*np.exp(-(((xx-pad)/tw-u*1.7+.35)/.13)**2)
        lum = np.clip((yy-pad)/th, 0.,1.)
        gold = np.stack([158-89*lum+sweep+shade, 244-62*lum+sweep+shade, 255-14*lum+sweep+shade],axis=-1)
        gold = np.clip(gold, 0, 255).astype("uint8")
        under = scaled_blur(field, max(1, w*.0038))
        shadow = cv.convertScaleAbs(under, alpha=.47*fade)
        dark = cv.multiply(layer, cv.cvtColor(255-shadow,cv.COLOR_GRAY2BGR), scale=1./255)
        soft = cv.addWeighted(dark, 1., halo, .97*fade, 0)
        layer[:] = lerp(soft, gold, cv.convertScaleAbs(field, alpha=fade))
        if not num and tw > w*.26:
            flare(img, y0+th//2, u, line.get("flare", .6)*fade)
    return img


@lru_cache(6)
def notice_font(name, height):
    file = FONTS/name
    if file.is_file():
        return ImageFont.truetype(str(file), height)


@lru_cache(640)
def fallback(c, height):
    """保留中英文和昵称中的可见符号，跳过缺失字形与不可见的控制符。"""
    if not c.isprintable() or c in ("\ufe0f","\ufe0e"):
        return None
    for name in ("msyhbd.ttc","seguisym.ttf","seguiemj.ttf"):
        font = notice_font(name, height)
        if font and (c == " " or bytes(font.getmask(c)) != bytes(font.getmask("\uffff"))):
            return font


@lru_cache(200)
def notice(player, other, hs, side, w):
    """双色原名和简洁的事件标记。仅在第一视角展示。"""
    zoom = 3
    face = notice_font("msyhbd.ttc", 19*zoom)
    def label(s):
        s = " ".join(s.split())
        runs = []
        for c in s:
            font = fallback(c, 19*zoom)
            if font is None:
                continue
            if runs and runs[-1][0] is font:
                runs[-1] = font, runs[-1][1]+c
            else:
                runs.append((font, c))
        if not runs:
            runs.append((face, "…"))
        def length():
            return sum(font.getlength(part) for font,part in runs)
        if length() > 285*zoom:
            while runs and length()+face.getlength("…") > 285*zoom:
                f,t = runs.pop()
                if len(t)>1:
                    runs.append((f,t[:-1]))
            runs.append((face, "…"))
        return length(), runs
    pw, player = label(player)
    ow, other = label(other)
    mid = 37 if hs else 28
    wide = round((pw+ow)/zoom)+mid+26
    pic = Image.new("RGBA", (wide*zoom, 32*zoom))
    p = ImageDraw.Draw(pic)
    p.rounded_rectangle((0,0,pic.width-1,pic.height-1), radius=5*zoom, fill=(7,10,14,154))
    a, b = (243,202,116,255), (165,202,239,255)
    if side==3:
        a,b=b,a
    for x, runs, color in ((12*zoom, player, a), (pic.width-12*zoom-ow, other, b)):
        for font, part in runs:
            p.text((x, 15*zoom), part, anchor="lm", font=font, fill=color)
            x += font.getlength(part)
    cx = round(pw+(13+mid/2)*zoom)
    for dx in ([-6, 2] if hs else [-2]):
        p.line([(cx+dx*zoom, 11*zoom),(cx+(dx+5)*zoom,16*zoom),(cx+dx*zoom,21*zoom)],
               (244,246,249,247), 2*zoom)
    pixels = np.asarray(pic.resize((round(wide*w/1920),max(1,round(32*w/1920))), Image.Resampling.LANCZOS))
    return pixels[:,:,:3][:,:,::-1].copy(), pixels[:,:,3].copy()


def feed(img, rows, frame):
    w = img.shape[1]
    for i, event in enumerate(rows[-5:][::-1]):
        age = frame-event["frame"]
        alpha = smooth((age+2)/4)*smooth((260-age)/20)
        rgb, mask = notice(event["player"], event["other"], event["hs"], event["side"], w)
        h, rw = mask.shape
        x = w-rw-round((18-6*math.exp(-age*.3))*w/1920)
        y = round((14+36*i)*w/1920)
        tile = img[y:y+h,x:x+rw]
        tile[:] = lerp(tile, rgb, cv.convertScaleAbs(mask, alpha=alpha))
    return img
