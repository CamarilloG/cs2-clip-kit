---
name: cs2-clip-edit
description: CS2 高光剪辑核心工作流：端到端本地 Demo 原色高光出片（横屏原声/卡点/竖屏与盲选调色页）、参考片结构拆解与切点复核，以及 echoes 离线多机位工程的新建草稿、局部重剪、换机位、调色、转场、片名与缓存渲染。只要截取现成成片时请用 cs2-clip-qc-export。
---

# CS2 原色高光、参考片拆解、多机位编排与局部重剪

本技能整合三条剪辑生产能力：① **端到端本地 Demo 原色高光流水线**（`produce_highlights.py`），② **参考片结构拆解**（`structure.py` / `compare.py`），③ **`echoes` 60 fps 离线多机位时间线编排与局部重剪**（`draft.py` / `recut.py` / `build.py` / `render.py`，以及 `sync` 与 `tournament` 扩展）。

> 约定：`$S` 为本技能目录，`$R` 为 `cs2-clip-kit` 仓库根目录，`$E` 为 `$R/src/edit/echoes`（或工程内可信 `echoes` 目录）。所有修改均写入新目录，保持原录与原剪辑表只读。

## 1. 端到端本地 Demo 原色高光（第一人称原色 + 原声/卡点/竖屏）

适合从本地 `.dem` 一键产出干净、可信、动作连贯的第一人称高光，并生成带小地图轨迹与调色盲选的离线复盘页：

```bash
# 仅分析候选回合，不启动游戏（跨平台）
python "$R/tools/produce_highlights.py" path/to/match.dem --player <玩家名或SteamID> --plan-only --out outputs/highlights

# 录制并出片（支持 original 原声版 / beat 重点卡点版 / vertical 竖屏原声版；默认 original）
python "$R/tools/produce_highlights.py" path/to/match.dem --player <玩家名或SteamID> --rounds 13 17 --versions original vertical --out outputs/highlights

# 已有主录时复用素材离线重渲染（无需启动 CS2），可附带 --compare 生成原色 vs 调色盲选对比
python "$R/tools/produce_highlights.py" path/to/match.dem --player <玩家名或SteamID> --rounds 13 17 --reuse-only --versions original beat --bgm path/to/song.mp3 --compare --out outputs/highlights
```

- `--style` 支持 `original`（默认原色）、`cool-film`、`vivid`；`beat` 版本需配乐旁存在同名 `.beats.json`。
- `--replays m1r13_k3` 可录制指定击杀的对手视角供离线复核，人工通过后用 `--approved <指纹>` 合入复盘页。

## 2. 参考片拆解与结构对比（离线分析）

从已有剪辑表读取精确边界，或对本地视频做像素扫描生成候选切点（需 PyAV/OpenCV/NumPy/SciPy）：

```bash
# 精确读取剪辑表的镜头时长、机位比例与入场效果
python -B -X utf8 "$S/scripts/structure.py" --edit "$Edit" --output "$Report"

# 对参考视频做切点像素扫描（按 PTS 读取，不假设固定 60 fps）
python -B -X utf8 "$S/scripts/structure.py" --video "$Video" --start 10 --duration 35 --output "$Report"

# 同时拥有剪辑表与像素扫描时，核验漏报与误报帧
python -B -X utf8 "$S/scripts/compare.py" --truth "$Truth" --scan "$Scan" --tolerance 2 --output "$Comparison"
```

- 拆片重点：选一个完整乐句、一个连续动作与一次段落衔接，记录动作前留量、落点位置、结果揭示时机与声音延续，区分「参考片观察」与「新片可执行建议」。

## 3. 从选段新建单机位草稿工程（`echoes`）

已有 `cs2-clip-select` 生成的 `shortlist.json` 与已校准第一视角原录时，用 `draft.py` 建可编辑工程：

```bash
# 原速比赛声草稿
python -B -X utf8 "$S/scripts/draft.py" "$Shortlist" "$Take" "$NewDir" --engine "$E" --offset "$Offset" --pick "$ID"

# 结合 grid.py plan 生成的节拍网格与真实原曲建卡点草稿
python -B -X utf8 "$S/scripts/draft.py" "$Shortlist" "$Take" "$NewBeatDir" --engine "$E" --offset "$Offset" --pick "$ID" --grid "$Grid" --music "$Song" --start "$InSec" --track "$TrackName"
```

- `$InSec` 为原曲入点秒数；必要时用 `--bounds 入点tick 出点tick` 收紧前后留白。

## 4. 对已有工程做局部重剪与换机位

```bash
# 拆出第 9 章，把原第 57 镜换回同场第一视角，并去掉章节边缘转场特效；先加 --plan 仅预览
python -B -X utf8 "$S/scripts/recut.py" "$Edit" "$Out" --engine "$E" --chapter 9 --swap 57=alley_pov --plain-edges

# 局部构建预览版（960p）或正式母带（1080p CRF 14）
python -B -X utf8 "$E/build.py" "$Out/edit.json" "$Out/preview.mp4" --width 960 --crf 16 --work "$Work"
python -B -X utf8 "$E/build.py" "$Out/edit.json" "$Out/master.mp4" --work "$Work"
```

- `--shots 54 57` 选镜头区间（含两端，原片 1 起点）；`--swap` 与 `--grade` 均用原片镜头号，可重复传参。
- 换机位会自动核验两路 Demo 散列、原录覆盖范围与第一视角身份证据（写入 `mapping.json`），绝不冒用其他角色。
- 最小重渲提速：
  - 单抽几帧确认构图/调色：`python -B -X utf8 "$E/render.py" "$Edit" "$Stills" --width 960 --stills 5329 5341`
  - 只重渲单镜进缓存：`python -B -X utf8 "$E/render.py" "$Edit" "$ShotCache" --width 960 --crf 16 --only 57`
- 完整剪辑表字段（`keys`、`events`、`music`、`sound`/`match`、`lens`/`focus`/`backlight`、`enter`/`exit`、`titles`）见 `$R/docs/剪辑表规范.md`；赛事转播与同期声扩展见 `src/edit/tournament/` 与 `src/edit/sync/`。
