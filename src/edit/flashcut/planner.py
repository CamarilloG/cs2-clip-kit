"""确定性剪辑决策。输入仅为一个回合的事件、素材覆盖与已校准的原曲网格。"""
from __future__ import annotations

from collections import defaultdict
from fractions import Fraction
import math
import re

FPS, HZ = 60, 64


def ordered(clip):
    """同一个 tick 可以对应多名对手。相同事件重复投递时只计一次。"""
    if clip.get("side") not in (2, 3) or not clip.get("player", "").strip() or clip["round"]<1:
        raise ValueError("缺少主角或阵营")
    events = {}
    for e in clip["events"]:
        tick = e["tick"]
        if type(tick) is not int or not clip["lo"] < tick < clip["hi"]:
            raise ValueError("事件时间未被原录覆盖")
        if not e["other"] or not isinstance(e["id"],str) or not e["id"] or not isinstance(e["hs"], bool):
            raise ValueError("缺少事件编号、对手或标记")
        if events.setdefault(e["id"], e) != e:
            raise ValueError("同一事件编号出现冲突")
    if not 1 <= len(events) <= 5:
        raise ValueError("当前模板适用于单个回合的一至五次击杀")
    result = defaultdict(list)
    for e in sorted(events.values(), key=lambda e: (e["tick"], e["id"])):
        result[e["tick"]].append(e)
    return result


def rhythm(groups, profile, bpm):
    """按四分之一拍搜索。代价兼顾自然速度、强拍、相邻段速度差和收尾位置。"""
    period = Fraction(60, 1)/Fraction(str(bpm))
    if not .3 <= period <= .9:
        raise ValueError("拍速超出模板适用范围")
    ticks = list(groups)
    # 状态包含小节相位与最近的速度档位。长等待直接切到下一组动作。
    start = profile["lead"]*4
    states = {(start % 16, 10): (0., [start], 1.)}
    breaks = set()
    for i, (a, b) in enumerate(zip(ticks, ticks[1:]), 1):
        dt = (b-a)/HZ
        new = {}
        if dt > profile["gap"]:
            breaks.add(b)
            choices = [16 if profile["angles"] else 12]
        else:
            ideal = dt/float(period)*4/profile["pace"]
            choices = range(max(1, math.floor(ideal*.63)), math.ceil(ideal*1.52)+1)
            if dt < float(period)/4:
                choices = [1]
        for cost, path, last in states.values():
            for step in choices:
                q = path[-1]+step
                ratio = dt/(float(period)*step/4) if b not in breaks else 1.
                if not 0.53 <= ratio <= 1.78 and dt >= .12:
                    continue
                importance = 1.8 if i == len(ticks)-1 or len(groups[b]) > 1 else 1.
                penalty = (0 if q % 4 == 0 else .28 if q % 2 == 0 else .73)*importance
                score = cost+4.8*math.log(ratio/profile["pace"])**2+penalty
                score += .38*math.log(ratio/last)**2
                key = q % 16, round(ratio*10)
                if key not in new or score < new[key][0]:
                    new[key] = (score, path+[q], ratio)
        if not new:
            raise ValueError("动作过密，无法构建有效节拍")
        states = new
    _, path, _ = min(states.values(), key=lambda s: (s[0], s[1]))
    # 连续几帧内的动作若强行分配拍号会变得迟滞。归并为一个重音旁的原速细节。
    marks = []
    for i, (tick, q) in enumerate(zip(ticks, path)):
        beat = Fraction(q, 4)
        t = period*beat
        frame = round(t*FPS)
        if i and tick-ticks[i-1] <= 6:
            prev = marks[-1]["frame"]
            frame = prev+max(1, round((tick-ticks[i-1])*FPS/HZ))
            t, beat = Fraction(frame, FPS), None
        marks.append(dict(tick=tick, time=float(t), frame=frame,
                          beat=float(beat) if beat is not None else None, jump=tick in breaks))
    return marks, period


def groups_for_edit(clip, marks, period, profile):
    groups = []
    for mark in marks:
        if not groups or mark["jump"]:
            groups.append([])
        groups[-1].append(mark)
    result = []
    for i, group in enumerate(groups):
        first, last = group[0], group[-1]
        start = result[-1]["stop"] if i else 0
        tail = profile["tail"] if i == len(groups)-1 else (1.5 if profile["angles"] else 1.15)
        stop = last["frame"]+round(float(period)*FPS*tail)
        pre = 2.75 if profile["angles"] else 2.05
        approach, release = (1.19,.68) if profile["angles"] else (.85,.53)
        lo = max(clip["lo"], first["tick"]-round((pre if not i else approach)*HZ))
        hi = min(clip["hi"], last["tick"]+round((1.42 if i == len(groups)-1 else release)*HZ))
        if first["tick"]-lo < 12 or hi-last["tick"] < 12:
            raise ValueError("原录在关键动作前后留量不足")
        # 缩短首尾，避免在极短原录上长时间停帧。开头保留绝对拍号。
        if not i:
            start = max(0, first["frame"]-round((first["tick"]-lo)*FPS/HZ/.55))
        if i == len(groups)-1:
            stop = min(stop, last["frame"]+round((hi-last["tick"])*FPS/HZ/.42))
        if i and lo <= result[-1]["hi"]:
            raise ValueError("跳切区间不递增")
        result.append(dict(start=start, stop=stop, lo=lo, hi=hi, marks=group))
    return result


def interpolate(points, tick):
    a, b = points[0], points[-1]
    for left, right in zip(points, points[1:]):
        if left[0] <= tick <= right[0]:
            a, b = left, right
            break
    u = min(1., max(0., (tick-a[0])/(b[0]-a[0])))
    return [x+(y-x)*u for x, y in zip(a[1:], b[1:])]


def visibility(points, tick, events):
    """以实际机位与事件坐标检查取景。遮挡和主体辨识仍受原始机位质量限制。"""
    cam = interpolate(points, tick)
    eye, target, fov = cam[:3], cam[3:6], cam[6]
    direction = [y-x for x,y in zip(eye, target)]
    def norm(v):
        return [a/max(1.e-8,math.hypot(*v)) for a in v]
    def dot(a,b):
        return sum(x*y for x,y in zip(a,b))
    front=norm(direction)
    x,y,z=front
    right=norm((y,-x,0.))
    up=norm((-z*x,-z*y,x*x+y*y))
    def score(pos):
        line = [y-x for x,y in zip(eye, pos)]
        line[2] += 36
        distance = dot(front,line)
        if distance <= 1.:
            return -1.
        half = distance*math.tan(math.radians(fov/2))
        # 录像视角基于 4:3，换算为宽画幅，并扣除上下遮幅和边缘余量。
        return 1.-max(abs(dot(right,line))/(1.16*half),abs(dot(up,line))/(.50*half))
    if any(not e.get("pos") for e in events):
        return -1.
    return min(score(e["pos"]) for e in events)


def angle(clip, start, stop, *, result=None):
    options = []
    for name, cam in sorted(clip.get("cameras", {}).items()):
        if cam["sha256"] != clip["sha256"] or start < cam["lo"] or stop > cam["hi"]:
            continue
        for points in cam["shots"]:
            if points[0][0] > start or stop >= points[-1][0]:
                continue
            quality = 0.
            if result:
                quality = visibility(points, start, result)
                if quality <= 0:
                    continue
            options.append((quality, name))
    return max(options)[1] if options else None


def opening(clip, first_tick):
    # 首镜只能使用一个连续机位，给第一视角留出动作前的时间。
    options=[]
    for name,cam in sorted(clip.get("cameras",{}).items()):
        if cam["sha256"] != clip["sha256"]:
            continue
        for pts in cam["shots"]:
            a=max(clip["lo"],cam["lo"],pts[0][0]+2,first_tick-185)
            b=min(cam["hi"],pts[-1][0]-2,first_tick-66)
            if b-a>=52 and first_tick-b<=106:
                options.append((min(108,b-a)-.65*abs(first_tick-b-74),name,max(a,b-110),b))
    return max(options) if options else None


def smooth(points, impact_speed):
    secants = [(v[1]-u[1])*FPS/(HZ*(v[0]-u[0])) for u,v in zip(points,points[1:])]
    if not secants or min(secants) <= 0:
        raise ValueError("源时间和成片时间必须递增")
    keys = []
    for i,(f,t) in enumerate(points):
        limit = min(secants[max(0,i-1):i+1])
        # 事件处降速，中间恢复，限制两端切线避免越过下一个动作。
        speed = min(limit*1.16, 1.44 if i in (0,len(points)-1) else impact_speed)
        keys.append([f,t,round(speed,6)])
    return keys


def arrange(clip, profile, song):
    events = ordered(clip)
    opening_shot=opening(clip,min(events)) if profile["angles"] else None
    if profile["angles"] and not opening_shot:
        profile=dict(profile,lead=4)
    marks, period = rhythm(events, profile, song["bpm"])
    sections = groups_for_edit(clip, marks, period, profile)
    origin = sections[0]["start"]
    n = sections[-1]["stop"]-origin
    # 选取完整原速乐句，使最后一个主重音落于小节首拍。
    last = next(m["beat"] for m in reversed(marks) if m["beat"] is not None)
    offset = float(period)*((-last) % 4)+origin/FPS
    if offset+n/FPS > song["available"]:
        raise ValueError("原曲可用乐句长度不足")
    pov = clip["pov"]
    label = re.sub("[^A-Z0-9 ]", "", clip["map"].removeprefix("de_").upper())[:18] or "CS2"
    title = f"{label} / R{clip['round']:02d} / {sum(map(len,events.values()))}K"
    timeline = dict(frames=n, takes=clip["root"], title=title, trim_db=-.7,
                    sources={pov: dict(sha256=clip["sha256"], offset=clip["offset"])},
                    chapters=[dict(frame=0, title=title)], titles=[], events=[], cuts=[],
                    music=[dict(file=song["file"], sha256=song["sha256"], start=song["cue"]+offset,
                                at=0, length=n/FPS, db=profile["music_db"], fade=[.20,.56])])
    first_hit = marks[0]["frame"]-origin
    if first_hit >= 77:
        timeline["titles"].append(dict(at=.10, dur=min(1.13,first_hit/FPS-.37), grow=.07,
            lines=[[label,min(.39,len(label)*.039),-.042],
                   [f"ROUND {clip['round']:02d}   /   {sum(map(len,events.values()))}K",.195,.097]]))
    decisions = []
    for i, section in enumerate(sections):
        nodes = section["marks"]
        left = [section["start"]-origin, section["lo"]]
        right = [section["stop"]-origin, section["hi"]]
        body = [[m["frame"]-origin, m["tick"]] for m in nodes]
        intro = outro = None
        if opening_shot and not i:
            _,intro,left[1],end_tick=opening_shot
            intro_end=[body[0][0]-round(2.5*float(period)*FPS),end_tick]
        if profile["angles"] and i == len(sections)-1:
            outro_start = [body[-1][0]+11, body[-1][1]+6]
            if right[0]-outro_start[0] >= 32 and right[1]-outro_start[1] >= 24:
                for stop_tick in (right[1],body[-1][1]+72,body[-1][1]+58):
                    if stop_tick>right[1]:
                        continue
                    outro = angle(clip, outro_start[1], stop_tick, result=events[body[-1][1]])
                    if outro:
                        right[1]=stop_tick
                        break
        def insert(name, a, b, phase):
            cam = clip["cameras"][name]
            timeline["sources"][name] = dict(sha256=cam["sha256"], offset=cam["offset"])
            cut = dict(src=name, group=pov, sound=pov, grade=profile["grade"], view=False,
                       keys=smooth([a,b],.7), db=profile["game_db"], zoom=[1.01,1.062],
                       lens=.29 if cam["depth"] else 0, focus=148, vignette=.31)
            if phase == "intro":
                cut.update(match=[0,6],exit="push",exit_len=5)
            timeline["cuts"].append(cut)
        if intro:
            insert(intro,left,intro_end,"intro")
            left = intro_end
        keys = smooth([left,*body,outro_start if outro else right],profile["impact_speed"])
        cut = dict(src=pov,group=pov,keys=keys,grade=profile["grade"],view=True,feed=True,
                   cross=False,db=profile["game_db"],lens=0,bloom=.12,vignette=.19,
                   zoom=[1.032,1.,1.014] if not profile["angles"] else [1.,1.018],
                   accent=[[f,profile["accent"]*(1.25 if len(events[t])>1 else 1)] for f,t in body])
        if i or intro:
            cut.update(enter=profile["transition"],enter_len=7)
        if i < len(sections)-1:
            cut.update(exit=profile["transition"],exit_len=6)
        timeline["cuts"].append(cut)
        if outro:
            insert(outro,outro_start,right,"outro")
        for m in nodes:
            for event in events[m["tick"]]:
                timeline["events"].append(dict(group=pov,src=pov,frame=m["frame"]-origin,
                    time=m["time"]-origin/FPS,tick=m["tick"],track=profile["track"],beat=m["beat"],
                    player=clip["player"],other=event["other"],hs=event["hs"],side=clip["side"]))
        decisions.append(dict(first_tick=nodes[0]["tick"],last_tick=nodes[-1]["tick"],
                              skipped_ticks=0 if not i else section["lo"]-sections[i-1]["hi"],
                              intro=intro,outro=outro))
    timeline["cuts"][0].update(enter="fade",enter_len=10)
    timeline["cuts"][-1].update(exit="fade",exit_len=18)
    return timeline,dict(sections=decisions,positions=len(marks),events=len(timeline["events"]),
                         bpm=song["bpm"],music_start=song["cue"]+offset,frames=n,
                         max_rounding_ms=round(max(abs(m["time"]-m["frame"]/FPS) for m in marks)*1000,4))
