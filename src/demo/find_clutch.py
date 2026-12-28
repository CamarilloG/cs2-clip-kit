"""从一批 demo 里找残局：某一方只剩 1 人、对面还有 2 人以上，这个人之后又拿到击杀。
  python src/demo/find_clutch.py path/to/demos outputs/clutch_candidates.json
"""
import glob, json, os, sys
from demoparser2 import DemoParser

rows = []
for f in sorted(glob.glob(os.path.join(sys.argv[1], "*.dem"))):
    try:
        p = DemoParser(f)
        fe = sorted(int(t) for t in p.parse_event("round_freeze_end")["tick"])
        d = p.parse_event("player_death", player=["team_num"]).sort_values("tick")
        re_ = p.parse_event("round_end")
        for i, a in enumerate(fe):
            b = fe[i + 1] if i + 1 < len(fe) else 10 ** 9
            r = d[(d.tick >= a) & (d.tick < b)]
            if not 2 <= len(r) <= 10:
                continue
            tk = p.parse_ticks(["team_num"], ticks=[a])
            alive = {2: set(), 3: set()}
            for _, x in tk.iterrows():
                if int(x.team_num) in alive:
                    alive[int(x.team_num)].add(str(x["name"]))
            if len(alive[2]) != 5 or len(alive[3]) != 5:
                continue
            clutch = None
            for _, x in r.iterrows():
                ut = int(x.user_team_num) if x.user_team_num == x.user_team_num else 0
                if ut in alive:
                    alive[ut].discard(str(x.user_name))
                if clutch and str(x.attacker_name) == clutch["player"] and int(x.attacker_team_num) != ut:
                    clutch["kill_ticks"].append(int(x.tick))
                if clutch and str(x.user_name) == clutch["player"]:
                    clutch["died"] = True
                if not clutch:
                    for t in (2, 3):
                        if len(alive[t]) == 1 and len(alive[5 - t]) >= 2:
                            clutch = {"player": next(iter(alive[t])), "team": t, "vs": len(alive[5 - t]), "start_tick": int(x.tick),
                                      "kill_ticks": [], "died": False}
            if clutch and clutch["kill_ticks"]:
                e = re_[(re_.tick >= a) & (re_.tick < b)]
                won = bool(len(e)) and str(e.iloc[0].winner) == ("T" if clutch["team"] == 2 else "CT")
                rows.append({"demo": os.path.basename(f), "map": p.parse_header().get("map_name"), "idx": i + 1, **clutch, "won": won,
                             "kills": len(clutch["kill_ticks"]), "span_sec": round((clutch["kill_ticks"][-1] - clutch["start_tick"]) / 64, 1)})
    except BaseException as ex:  # 坏 demo 跳过
        print("ERR", os.path.basename(f), repr(ex)[:100], flush=True)
rows.sort(key=lambda x: (x["won"], min(x["kills"], x["vs"]), x["vs"]), reverse=True)
json.dump(rows, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
for x in rows[:25]:
    print(f"{'赢' if x['won'] else '输'} 1v{x['vs']} 拿{x['kills']}个 {'阵亡' if x['died'] else '存活'} {x['span_sec']}s  {x['map']} {x['demo']} [{x['player']}] tick {x['kill_ticks']}")
print("共", len(rows), "个残局")
