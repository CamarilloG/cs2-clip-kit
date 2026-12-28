"""本机玩家入口，调用与后台相同的生成命令，不承载剪辑决策。"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tkinter as tk
from tkinter import ttk

ROOT=Path(__file__).resolve().parent
MAPS={"de_dust2":"炙热沙城 II","de_inferno":"炼狱小镇","de_mirage":"荒漠迷城",
      "de_nuke":"核子危机","de_ancient":"远古遗迹","de_anubis":"阿努比斯"}
BG="#101215"
PANEL="#1e2227"
TEXT="#f6f7f8"
DIM="#b8c1cc"
HOT="#ff804a"
FONT="Microsoft YaHei UI"


def load(file):
    return json.loads(Path(file).read_bytes())


def options(book):
    choices=[]
    for key,row in book["clips"].items():
        if "movie" in row:
            name=row["player"]
            ticks=[e["tick"] for e in row["events"]]
        else:
            plan=load(Path(row["root"])/row["pov"]/"record_meta.json")["plan"]
            name=plan["player_name"].strip()
            ticks=row["ticks"]
        tag="同刻双杀" if len(set(ticks))<len(ticks) else str(len(ticks))+" 杀"
        map_name=MAPS.get(row["map"],row["map"])
        text=f"{map_name}     ·     第 {row['round']} 回合     ·     {tag}     ·     {name}"
        choices.append((key,text,len(ticks),len(set(ticks))))
    if not choices:
        raise ValueError("尚未登记可用片段")
    return sorted(choices,key=lambda p:(-p[2],p[1],p[0]))


def command(k,style):
    exe=Path(sys.executable).with_name("python.exe")
    return [str(exe if exe.exists() else sys.executable),"-B","-X","utf8",str(ROOT/"generate.py"),
            "--clip",k,"--style",style,"--width","1280"]


def panel(parent,color=BG):
    return tk.Frame(parent,bg=color)


def label(parent,text,size=11,color=TEXT,bold=False,**opts):
    return tk.Label(parent,text=text,bg=parent["bg"],fg=color,anchor="w",justify="left",
                    font=(FONT,size,"bold" if bold else "normal"),**opts)


def button(p,text,fn):
    return tk.Button(p,text=text,command=fn,relief="flat",bd=0,cursor="hand2",
                     font=(FONT,11,"bold"),padx=20,pady=9,fg=TEXT,bg="#37404a",
                     activebackground="#ffac80",activeforeground=BG,disabledforeground="#888f99")


class Player:
    def __init__(self,window):
        self.window=window
        self.book=load(ROOT/"catalog.json")
        self.styles=load(ROOT/"styles.json")
        self.items=options(self.book)
        self.proc=None
        self.movie=None
        self.style="pulse"
        window.title("高光时刻 · 一键生成")
        window.configure(bg=BG)
        window.protocol("WM_DELETE_WINDOW",self.close)
        area=panel(window)
        area.pack(padx=32,pady=24,fill="both",expand=True)
        top=panel(area)
        top.pack(fill="x")
        label(top,"CS2  /  高光快剪",19,TEXT,True).pack(side="left")
        label(top,"本地体验    ·    720p 60 fps",10,DIM).pack(side="right")
        label(area,"选择回合",11,DIM,True).pack(pady=(22,6),anchor="w")
        self.combo=ttk.Combobox(area,state="readonly",font=(FONT,12),width=68,
            values=[f"{i:02d}    {v[1]}" for i,v in enumerate(self.items,1)],height=12)
        self.combo.pack(fill="x",ipady=5)
        self.combo.current(0)
        self.combo.bind("<<ComboboxSelected>>",lambda *_:self.reset())
        label(area,"成片风格",11,DIM,True).pack(pady=(20,6),anchor="w")
        cards=panel(area)
        cards.pack(fill="x")
        self.cards={}
        for i,(key,r) in enumerate(self.styles.items()):
            cards.columnconfigure(i,weight=1,uniform="style")
            card=tk.Frame(cards,highlightthickness=2,bg=PANEL,cursor="hand2")
            card.grid(row=0,column=i,sticky="nsew",padx=(0,7) if i==0 else (7,0))
            body=panel(card,PANEL)
            body.pack(padx=15,pady=14,fill="both",expand=True)
            head=label(body,r["label"],15,HOT,True)
            head.pack(anchor="w")
            label(body,r["description"],11,TEXT,wraplength=316).pack(anchor="w",pady=(7,12))
            song=self.book["tracks"][r["track"]]
            label(body,song["name"],9,DIM,wraplength=310).pack(anchor="w")
            label(body,str(song["bpm"])+" BPM",10,DIM).pack(anchor="w")
            self.cards[key]=(card,head)
            for widget in [card,body,*body.winfo_children()]:
                widget.bind("<Button-1>",lambda _,k=key:self.pick(k))
        self.status=label(area,"",11,TEXT,wraplength=735)
        self.status.pack(anchor="w",pady=(23,8))
        self.bar=ttk.Progressbar(area,mode="indeterminate")
        self.bar.pack(fill="x")
        foot=panel(area)
        foot.pack(pady=(19,14),fill="x")
        self.go=button(foot,"一键生成",self.start)
        self.go.configure(bg=HOT,fg=BG)
        self.go.pack(side="left")
        self.play=button(foot,"播放成片",lambda:os.startfile(self.movie))
        self.play.pack(side="left",padx=10)
        self.show=button(foot,"打开文件夹",lambda:os.startfile(self.movie.parent))
        self.show.pack(side="right")
        label(area,"原录和真实配乐均在本机处理。没有合格反拍时保留第一视角。",10,DIM).pack(anchor="w")
        self.pick("pulse")
        window.resizable(False,False)

    def reset(self):
        self.movie=None
        self.play.configure(state="disabled")
        self.show.configure(state="disabled")
        _,_,events,points=self.items[self.combo.current()]
        self.status.configure(text=f"已选 {events} 次击杀 · {points} 个动作位置    /    {self.styles[self.style]['label']}")
        self.bar.configure(value=0)

    def pick(self,key):
        if self.proc is not None:
            return
        self.style=key
        for k,(box,title) in self.cards.items():
            box.configure(highlightbackground=HOT if k==key else "#343940")
            title.configure(fg=HOT if k==key else TEXT,text=("✓  " if k==key else "")+self.styles[k]["label"])
        self.reset()

    def start(self):
        if self.proc is not None:
            return
        self.reset()
        key=self.items[self.combo.current()][0]
        try:
            logs=ROOT.parent/"任务日志"
            logs.mkdir(exist_ok=True)
            self.log=logs/(datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")+".txt")
            with self.log.open("xb") as out:
                self.proc=subprocess.Popen(command(key,self.style),cwd=ROOT,stdout=out,
                    stderr=subprocess.STDOUT,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except OSError:
            self.status.configure(text="无法启动本机渲染，请检查 Python 环境和目录权限。")
            return
        self.go.configure(state="disabled")
        self.combo.configure(state="disabled")
        self.bar.configure(mode="indeterminate")
        self.bar.start(16)
        self.poll()

    def poll(self):
        rc=self.proc.poll()
        text=self.log.read_text(encoding="utf8",errors="replace").strip()
        if rc is None:
            stage="正在匹配音乐和动作…"
            if "混音" in text or "原画幅镜头" in text:
                stage="正在渲染镜头与混音…"
            if "成片复检" in text:
                stage="正在核对成片的画面与声音…"
            self.status.configure(text=stage)
            self.window.after(600,self.poll)
            return
        self.proc=None
        self.bar.stop()
        self.combo.configure(state="readonly")
        self.go.configure(state="normal")
        try:
            if rc:
                raise ValueError("生成失败")
            data=json.loads(text.splitlines()[-1])
            info=data["result"]
            self.movie=Path(data["movie"])
            if not info["passed"] or not self.movie.is_file():
                raise ValueError("缺少成片")
            note="已找到同版成片" if data["cache_hit"] else "生成完成"
            self.status.configure(text=f"{note}    ·    {info['duration']:.2f} 秒    ·    {info['events']} 次击杀    ·    {info['shots']} 个镜头")
            self.bar.configure(mode="determinate",value=100)
            self.play.configure(state="normal")
            self.show.configure(state="normal")
        except (ValueError,KeyError,IndexError):
            self.status.configure(text="生成未通过，请保留原片。详情见任务日志 "+self.log.name)

    def close(self):
        if self.proc is not None:
            self.window.withdraw()
            self.window.after(500,self.wait_close)
        else:
            self.window.destroy()

    def wait_close(self):
        if self.proc is not None:
            self.window.after(500,self.wait_close)
        else:
            self.window.destroy()


if __name__=="__main__":
    app=tk.Tk()
    Player(app)
    app.mainloop()
