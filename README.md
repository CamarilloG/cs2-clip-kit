# cs2-clip-kit

面向社区与创作者的 **CS2 高光剪辑脚手架与跨 Agent Skill 工具包**（纯本地、离线优先、不依赖第三方在线录制或大模型配音服务）。

将「Demo 解析选段 → Windows 本地 HLAE 多流录制 → 音乐节拍分析与打点 → 原色高光 / 多机位离线重剪 → 分轨重混 → 质检与离线回看交付」收拢为一套结构清晰的 Python 脚手架与 6 个高内聚跨 Agent Skill（兼容 Claude Code / Codex / Antigravity / `.agents`）。

---

## 核心能力与环境分层

| 层级 | 能力范围 | 运行平台 | 核心入口 |
| --- | --- | --- | --- |
| **跨平台离线分析与后期** | Demo 解析与缓存、残局/多杀选段、节拍与分轨分析、交互打点页、参考片拆解、`echoes` 60fps 多机位渲染、局部重剪、分轨重混、技术验收、按章/事件截片、离线回看页与工程归集 | Windows / macOS / Linux | `src/demo/`、`src/edit/`、`skills/cs2-clip-*/scripts/` |
| **可选 MIR 音乐检索** | Beat This! 自动节拍网格拟合、Demucs 四轨分离与起音检测 | Windows / macOS / Linux（建议独立 `.venv-mir`） | `src/edit/beat_grid.py`、`src/edit/stem_points.py` |
| **本地游戏实录** | Demo 原生第一人称与场外多机位 HLAE 多流录制（无界面画面 + 深度流 + 人物抠像 + 同期声） | **仅 Windows + CS2 + HLAE (`AfxHookSource2.dll`)** | `src/record/hlae_record.py`、`src/edit/echoes/capture.py`、`tools/produce_highlights.py` |

---

## 6 个跨 Agent Skill 一览

所有 Skill 位于 `skills/` 下，遵循通用 `SKILL.md` 规范，附带确定性 Python 脚本与自检安装器：

| Skill | 职责 | 内置脚本与资产 |
| --- | --- | --- |
| [cs2-clip-select](skills/cs2-clip-select/SKILL.md) | Demo 解析、已有工程与事件编号定位、多杀/残局筛选与第一视角录制计划 | `locate.py`、`shortlist.py` |
| [cs2-clip-record](skills/cs2-clip-record/SKILL.md) | Windows HLAE 多流录制、场外机位遮挡预检、同 tick 机位对照与声画偏移校准 | `angles.py` |
| [cs2-clip-beat](skills/cs2-clip-beat/SKILL.md) | 真实配乐三频段起音、BPM 节拍网格、Beat This!/Demucs、交互打点页与独立卡点快剪 | `listen.py`、`grid.py` |
| [cs2-clip-edit](skills/cs2-clip-edit/SKILL.md) | 端到端原色高光出片、参考片拆解、`echoes` 离线多机位草稿构建与局部换镜重剪 | `structure.py`、`compare.py`、`draft.py`、`recut.py` |
| [cs2-clip-mix](skills/cs2-clip-mix/SKILL.md) | 游戏原声与配乐分轨局部重混、纯比赛声无损视频流重封装、`rebeat` 实录起音核验 | `remix.py` |
| [cs2-clip-qc-export](skills/cs2-clip-qc-export/SKILL.md) | 全片技术验收与抽帧质检、按章/事件/帧区间截片、离线事件回看页与工程归集 | `inspect_cut.py`、`segment.py`、`moments.py`、`posters.py`、`assets/moments.html` |

详细指令示例与复用边界见 [docs/技能目录.md](docs/技能目录.md)。

---

## 快速安装与环境自检

### 1. 安装 Python 依赖（Python 3.11+ 与 FFmpeg / FFprobe）

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

# 如需 Beat This! / Demucs 自动测拍与分轨（可选，建议独立虚拟环境）
pip install -r requirements-mir.txt
```

### 2. 运行环境自检

```bash
python skills/manage.py --doctor
```

### 3. 安装 Skill 到你的 AI Agent

`skills/manage.py` 默认只做只读计划预览，不覆盖已有同名且内容不同的目录：

```bash
# 预览安装计划（--agent 支持 claude | codex | antigravity | agents，默认 agents）
python skills/manage.py --agent claude

# 安装并做逐文件 SHA-256 校验
python skills/manage.py --agent claude --install
python skills/manage.py --agent codex --install
python skills/manage.py --agent antigravity --install

# 或安装到任意自定义目录 / 只装指定技能
python skills/manage.py --target /path/to/skills --only select beat edit --install

# 核对已安装技能与仓库源文件是否逐字节一致
python skills/manage.py --agent claude --verify
```

### 4. Windows 本地录制环境变量（仅实录阶段需要）

```powershell
$env:HLAE_EXE      = "C:\Tools\HLAE\HLAE.exe"
$env:HLAE_HOOK_DLL = "C:\Tools\HLAE\x64\AfxHookSource2.dll"   # 可省略，默认按 HLAE_EXE 同级推断
$env:CS2_GAME_DIR  = "C:\Program Files (x86)\Steam\steamapps\common\Counter-Strike Global Offensive\game"
```

更多配置步骤见 [docs/快速上手.md](docs/快速上手.md)。

---

## 目录结构

```text
cs2-clip-kit/
├── skills/                  # 6 个跨 Agent Skill + manage.py 安装/校验/自检器
├── src/
│   ├── _paths.py            # 公共子目录路径引导
│   ├── demo_core.py         # 公共 Demo 解析层与内容寻址缓存
│   ├── radar_maps.py        # 竞技地图坐标映射与雷达底图查找
│   ├── demo/                # parse_demo.py / find_clutch.py
│   ├── director/            # highlight_plan.py / highlight_timeline.py
│   ├── record/              # hlae_record.py / hlae_cam.py / hlae_compose.py / highlight_capture.py / highlight_qc.py
│   └── edit/
│       ├── echoes/          # 离线多机位 60fps 剪辑引擎（preflight/capture/align/timeline/sound/look/render/build/verify/review/collect）
│       ├── sync/            # 回放同步时钟与同期声
│       ├── rebeat/          # 实录人声分离、强拍瞬态增益与核验
│       ├── tournament/      # 赛事转播画幅与现场收音混剪
│       ├── flashcut/        # 确定性单回合节拍快剪/电影反拍模板
│       ├── beat_grid.py     # Beat This! 节拍网格
│       ├── stem_points.py   # Demucs 分轨起音
│       ├── make_mark_page.py# 交互打点页生成
│       ├── arrange_mix.py   # 多曲乐句拼接
│       ├── beat_montage.py  # 纯音乐卡点集锦
│       ├── cine_*.py        # 冲击点 / 一杀一镜 / 多曲分段卡点引擎
│       ├── velocity_ramp.py # 连续 S 曲线/贝塞尔变速与小数帧混合（可选 RIFE 光流）
│       └── highlight_*.py   # 原色高光音频/浮层/渲染/离线复盘页
├── tools/
│   ├── produce_highlights.py# 端到端本地 Demo 原色高光 CLI
│   └── beat_marker.html     # 零依赖离线音乐波形打点网页
├── assets/radars/           # 9 张常用地图雷达底图 PNG
├── docs/                    # 快速上手、技能目录与 echoes 剪辑表规范
└── tests/                   # 完整离线单元测试套件（无需 CS2 或外网）
```

---

## 常用工作流示例

```bash
# 1. 仅分析本地 Demo 高光候选（不启动 CS2）
python tools/produce_highlights.py path/to/match.dem --player <玩家名或SteamID> --plan-only --out outputs/highlights

# 2. 原色高光出片（原声横屏 + 竖屏原声，Windows HLAE）
python tools/produce_highlights.py path/to/match.dem --player <玩家名或SteamID> --rounds 13 17 --versions original vertical --out outputs/highlights

# 3. 离线多机位重建与验收（echoes）
python src/edit/echoes/build.py path/to/edit.json path/to/preview.mp4 --width 960 --crf 17 --work path/to/cache
python src/edit/echoes/verify.py path/to/edit.json path/to/preview.mp4 path/to/check.json

# 4. 运行全部离线回归测试
python -m unittest discover -s tests -v
```

---

## 许可与使用边界

- 代码与文档采用 [MIT License](LICENSE)。
- 本仓库不包含任何 CS2 游戏文件、Demo 录像、商业音乐曲目或第三方闭源二进制（如 HLAE / RIFE）。
- 剪辑所用配乐与比赛素材请遵守对应版权与授权条款；未经授权的影音原件仅用于本地试剪，勿公开分发。
