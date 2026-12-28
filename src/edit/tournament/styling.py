"""内容安全区内的片名、赛段和选手信息。转播源保留完整画幅与原有记分界面。"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import math
import os

import cv2 as cv
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(os.environ.get("WINDIR", "C:/Windows"))/"Fonts"
WHITE = (237, 236, 233)
RED = (36, 42, 246)
SILVER = (180, 184, 191)


def smooth(x):
    x = min(1.,max(0.,x))
    return x*x*(3-2*x)


@lru_cache(168)
def glyph(text, face, size, gap=0):
    face = face if text.isascii() else "msyhbd.ttc"
    font = ImageFont.truetype(str(ROOT/face),size)
    lengths = [font.getlength(c) for c in text]
    w = round(sum(lengths)+gap*len(text)+size)
    im = Image.new("L",(w,size*2))
    draw = ImageDraw.Draw(im)
    x = size//3
    for c,dx in zip(text,lengths):
        draw.text((round(x),size//5),c,font=font,fill=255)
        x += dx+gap
    return np.asarray(im.crop(im.getbbox()),np.uint8)


def stamp(img, mask, cx, cy, width, color=WHITE, alpha=1., reveal=1., lean=0.):
    if alpha < .002 or reveal <= 0:
        return
    w = max(1, round(width))
    h = max(1, round(mask.shape[0]*w/mask.shape[1]))
    a = cv.resize(mask,(w,h),interpolation=cv.INTER_AREA)
    if lean:
        ofs = round(lean*h)
        a = cv.warpAffine(a,np.float32([[1,-lean,ofs],[0,1,0]]),(w+ofs,h))
        w += ofs
    left,top = round(cx-w/2),round(cy-h/2)
    if reveal < 1:
        a[:,max(1,round(w*reveal)):] = 0
    x1,y1 = max(0,left),max(0,top)
    x2,y2 = min(img.shape[1],left+w),min(img.shape[0],top+h)
    if x2<=x1 or y2<=y1:
        return
    field = img[y1:y2,x1:x2]
    m = a[y1-top:y2-top,x1-left:x2-left].astype("f")*(alpha/255)
    field[:] = np.clip(field*(1-m[:,:,None])+np.float32(color)*m[:,:,None],0,255).astype(np.uint8)


def ribbon(img, meta, frame):
    start,stop = meta["start"], meta["end"]
    p = frame-start
    alpha = min(smooth((p+1)/13),smooth((stop-frame)/14))
    if alpha < .003:
        return
    h,w = img.shape[:2]
    u=w/1920
    x=round(u*(102-22*(1-alpha)))
    y=round(h-56*u)
    mark=round(35*u*alpha)
    cv.line(img,(x,y-mark//2),(x,y+mark//2),RED,max(1,round(6*u)))
    x += round(20*u)
    for label,face,height,tracking,color in [
        (meta["player"],"arialbd.ttf",32,3,WHITE),
        (meta["detail"],"consolab.ttf",23,3,SILVER)]:
        mask = glyph(label,face,height*3,tracking*3)
        span=mask.shape[1]*u/3
        stamp(img,mask,x+span/2,y,span,color,alpha,smooth(p/15))
        x += span+round(34*u)
    label=meta.get("tag","")
    if label:
        a = glyph(label,"consolab.ttf",64,8)
        span=a.shape[1]*u/3
        stamp(img,a,w-round(96*u)-span/2,y,span,SILVER,alpha)


def main_title(img, title, frame):
    p = (frame-title["start"])/(title["end"]-title["start"])
    if p<0 or p>=1:
        return
    h,w = img.shape[:2]
    visible = min(smooth(p/.13),smooth((1-p)/.16))
    reveal = smooth((p-.01)/.22)
    size = title.get("size",.61)
    stage = title.get("main","SINGAPORE")
    cv.convertScaleAbs(img,alpha=1.-.51*visible,dst=img)
    mask = glyph(stage,"impact.ttf",288,6)
    width = w*size*(.958+.063*p)
    y = h*.487
    cy = round(y)
    offset = width*.5*mask.shape[0]/mask.shape[1]
    sw = w*.0013
    stamp(img,mask,w*.5+sw,cy+sw,width,RED,visible*.9,reveal,.145)
    stamp(img,mask,w*.5,cy,width,WHITE,visible,reveal,.145)
    above,below = y-offset-h*.055,y+offset+h*.065
    cap = glyph(title["top"],"arialbd.ttf",70,17)
    stamp(img,cap,w*.5,above,min(.57,.0145*cap.shape[1]/cap.shape[0])*w,
          WHITE,visible,smooth(p/.17))
    label = glyph(title["lower"],"consolab.ttf",66,13)
    stamp(img,label,w*.5,below,min(.57,.013*label.shape[1]/label.shape[0])*w,
          WHITE,visible,smooth((p-.055)/.2))
    edge = int(w*(.5-size*.49+reveal*size*.98))
    if .01<p<.26:
        cv.line(img,(edge,round(y-offset*1.08)),(edge-round(offset*.3),round(y+offset*1.08)),
                RED,max(1,round(w/300)))


def live(img, cut, local, width, state):
    h=width*9//16
    _,_,_,flash,effect,v = state(cut,local)
    # 完整节目画面放在宽银幕中间，侧面的色彩来自当前帧。
    height=round(width*424/1920)*2
    center=round(height*8/9)*2
    band=(width-center)//2
    pad=(h-height)//2
    plate=cv.resize(img,(center,height),interpolation=cv.INTER_AREA)
    t=cv.resize(img,(44,25),interpolation=cv.INTER_AREA)
    t=cv.GaussianBlur(t,(17,17),4)
    base=cv.convertScaleAbs(cv.resize(t,(width,height)),alpha=.23,beta=3)
    base[:,band:band+center]=plate
    if flash:
        cv.convertScaleAbs(base,alpha=1.+flash*.09,beta=flash*6,dst=base)
    if effect=="white":
        cv.convertScaleAbs(base,alpha=1.-v*.4,beta=244*v,dst=base)
    elif effect=="fade":
        cv.convertScaleAbs(base,alpha=1.-smooth(math.sqrt(v)),dst=base)
    return cv.copyMakeBorder(base,pad,pad,0,0,cv.BORDER_CONSTANT,value=0)


def make(original, state):
    def paint(src, depth, cut, local, rows, titles, width):
        params = cut.data
        if params.get("program"):
            frame = live(src,cut,local,width,state)
        else:
            frame = original(src,depth,cut,local,rows,titles,width)
        now = cut.start+local
        if params.get("label"):
            ribbon(frame,params["label"],now)
        for item in params.get("cards",[]):
            main_title(frame,item,now)
        return frame
    return paint
