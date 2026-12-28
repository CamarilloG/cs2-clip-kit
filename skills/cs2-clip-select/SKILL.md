---
name: cs2-clip-select
description: 从本地 CS2 Demo、demo_core 解析缓存或已有剪辑工程中定位资源、筛选多杀/残局/同刻双杀高光候选，并生成可复核的第一视角录制计划或事件索引。当用户要从 .dem 找高光回合、排查现有剪辑工程可复用素材、按选手/地图/杀数筛选或确定下一环节应走哪个剪辑技能时使用。
---

# CS2 Demo 解析、工程定位与高光选段

本技能负责整条 CS2 剪辑链路的**起点与只读盘点**：定位已有工程与可复用素材、解析本地 `.dem`（自动复用 `demo_core` 内容寻址缓存）、按条件筛选高光回合，以及把用户需求路由到最短的下游交付技能。

> 约定：`$S` 为本技能目录，`$R` 为 `cs2-clip-kit` 仓库根目录，`$Out` 为新建输出目录。所有命令均保持源 Demo 和历史工程只读。

## 1. 先定位可复用工程与环境（跨环节最短路径）

已有成片、原录或剪辑表时，先用 `locate.py` 盘点可复用版本与本机 Python/FFmpeg 依赖（不执行外部工程代码）：

```bash
python -B -X utf8 "$S/scripts/locate.py" --repo "$R"
python -B -X utf8 "$S/scripts/locate.py" --edit "$Edit"
python -B -X utf8 "$S/scripts/locate.py" --edit "$Edit" --player <选手名> --same-tick
```

- 用片名、章节、帧数和验收报告区分版本，不能只按文件名排序判断新旧。
- `--events` / `--player` / `--chapter` 返回的 `event_index.position` 是原片按唯一帧排序的事件位置编号（同刻双杀保留两条人物记录并共用一个位置），可直接传给 `cs2-clip-qc-export` 的 `segment.py --event`。

| 用户要的结果 | 优先复用 | 下游技能 |
| --- | --- | --- |
| 挑高光回合、查残局、出录制清单 | `.dem`、解析缓存或场景表 | 本技能（`cs2-clip-select`） |
| 实录第一视角/多机位、补拍、声画校准 | 本地 `.dem` + Windows HLAE/CS2 | `cs2-clip-record` |
| 测曲目 BPM、分轨打点、纯音乐卡点快剪 | 真实配乐原件 + 回合实录 | `cs2-clip-beat` |
| 端到端原色高光、拆参考片、多机位编排、局部重剪 | 剪辑表、原录或参考视频 | `cs2-clip-edit` |
| 仅调配乐/游戏声电平、去配乐留比赛声、实录分轨 | 同版 `music.wav`/`game.wav`/`mix.wav` | `cs2-clip-mix` |
| 抽帧验收、按章/事件截片段、做离线回看页、归集工程 | 已验收成片与剪辑表 | `cs2-clip-qc-export` |

## 2. 从 Demo 或候选库筛选高光并生成录制计划

### 2.1 结构化筛选（兼容 `echoes` 录制清单）

```bash
# 从已有 scenes.json / demo_core 缓存目录筛选（仅需 Python 标准库）
python -B -X utf8 "$S/scripts/shortlist.py" "$Scenes" --map de_nuke --same-tick --output "$Out"

# 直接解析本地 .dem，核验散列并生成第一视角录制计划 pov.json（需仓库环境含 demoparser2）
python -B -X utf8 "$S/scripts/shortlist.py" "$Demo" --repo "$R" --min-kills 4 --wins-only --limit 3 --pov --output "$Out"
```

- 传目录时只查其中的 `core.json` 缓存，不扫描无关文件。
- 生成的 `pov.json` 含本机 Demo 路径，仅限本地录制使用；实录前先确认选手游戏内显示名（含改名/别名）与 Demo 版本能否在当前 CS2 中回放。

### 2.2 公共解析、高光节点与批量残局扫描

```bash
# 单场高光节点提取（多杀、1vN、关键击杀；自动复用 outputs/.demo-cache/ 公共缓存）
python "$R/src/demo/parse_demo.py" path/to/match.dem --player <玩家名或SteamID> --out outputs/nodes.json

# 批量扫描目录下所有 .dem 中的 1vN 残局候选
python "$R/src/demo/find_clutch.py" path/to/demos outputs/clutch_candidates.json

# 原色高光候选评估（仅规划，不启动游戏录制）
python "$R/tools/produce_highlights.py" path/to/match.dem --player <玩家名或SteamID> --plan-only --out outputs/highlights
```

## 3. 边界与注意事项

- 公共解析缓存默认写入 `outputs/.demo-cache/`（可用 `CS_DEMO_CACHE_DIR` 覆盖），按解压后 `demo_sha256` 寻址，换玩家查询自动命中同一缓存。
- 只要选段或定位结果时，交付简表与候选编号即可，不擅自触发录制或重渲。
