---
name: cs2-clip-beat
description: CS2 集锦音乐节拍检测、Demucs 分轨找点、交互式网页打点、已知 BPM 的节拍网格规划与误差核验、多曲拼接编排，以及纯音乐卡点快剪和连续变速曲线渲染。当用户要分析配乐节奏、做打点页面、排击杀音乐落点或把已录回合直接剪成音乐卡点集锦时使用。不用于单纯调音量（交由 cs2-clip-mix）。
---

# CS2 音乐节拍分析、打点与卡点快剪

本技能覆盖从**真实配乐分析 → 人工复核打点 → 节拍网格规划 → 独立卡点快剪**的完整节奏链路。所有配乐均取自用户提供的真实发行录音或现场录音并保留原速，不用合成音效或生成音乐替代缺失曲目。

> 约定：`$S` 为本技能目录，`$R` 为 `cs2-clip-kit` 仓库根目录。基础分析仅需 Python + FFmpeg + NumPy/SciPy；自动 BPM/分轨（`beat_grid.py` / `stem_points.py`）需安装可选 MIR 依赖（`requirements-mir.txt`）。

## 1. 配乐测拍、起音分析与人工打点

### 1.1 轻量三频段起音分析与已知 BPM 节拍网格（零深度学习依赖）

```bash
# 测量单段真实音源三频段强起音候选
python -B -X utf8 "$S/scripts/listen.py" "$Audio" --start 30 --duration 45 --output "$Onsets"

# 已知 BPM 时按 Demo 事件 tick 分配拍点并计算区段平均倍速
python -B -X utf8 "$S/scripts/grid.py" plan --bpm 127 --origin 0 --duration 90.71 --ticks 141084 141084 --beats 188 --output "$Plan"

# 依据剪辑表中的 track/beat/time 复核 60 fps 量化误差
python -B -X utf8 "$S/scripts/grid.py" audit "$Edit" --output "$Report"
```

- 原曲取段起点 = `原曲目标重拍秒数 - 目标拍号 × 60 ÷ BPM`；成片拍点 = `origin + 拍号 × 60 ÷ BPM`。
- 同刻双杀保留两条事件但只分配一个拍点锚点；检查 `average_speed`，极端变速优先换拍或裁减空档，保证动作连贯和结局清晰。
- 避免将短窗口估算的 BPM 直接外推到整首；务必用耳朵复核强拍、半/倍速与窗口首尾漂移。

### 1.2 自动节拍网格、Demucs 分轨找点与交互打点页面（可选 MIR 环境）

```bash
# 用 Beat This! 拟合整首歌恒定 BPM 网格，在曲目旁生成 <歌名>.beats.json
python "$R/src/edit/beat_grid.py" path/to/song.flac

# 用 Demucs 拆成 vocals/drums/bass/other 四轨并找候选起音，生成 .points.json 与 .marks.json
python "$R/src/edit/stem_points.py" path/to/song.flac --stems vocals,drums --thresh 0.2

# 生成自包含音频与波形的离线打点页面（基于 tools/beat_marker.html，直接拖音频也可免脚本使用）
python "$R/src/edit/make_mark_page.py" path/to/song.flac --stems vocals

# 多首歌按乐句边界拼接并归一化至 -14 LUFS（供长集锦分段剪辑用）
python "$R/src/edit/arrange_mix.py" path/to/mix_plan.json outputs/mix
```

## 2. 独立卡点快剪与连续变速引擎

手头已有录好的回合目录（HLAE `record_meta.json` 或标准回合目录）和配乐时，按风格选用：

| 脚本 | 剪法定位 | 典型命令 |
| --- | --- | --- |
| `src/edit/beat_montage.py` | 纯音乐节拍卡点集锦（击杀与切镜落拍） | `python "$R/src/edit/beat_montage.py" outputs/beat <回合目录...> --bgm path/to/song.mp3` |
| `src/edit/cine_montage.py` | 电影感单曲卡点（支持人工 `--marks` 打点文件） | `python "$R/src/edit/cine_montage.py" outputs/cine <回合目录...> --bgm path/to/song.flac --marks marks.json` |
| `src/edit/cine_impact.py` | 参考片式「冲击点」连续镜头（只将关键击杀卡在小节第 1 拍） | `python "$R/src/edit/cine_impact.py" mix.json outputs/impact <素材目录...> --plan-only` |
| `src/edit/cine_edit.py` | 一杀一镜高密度快剪（切点全在拍上，能量高段自动加密） | `python "$R/src/edit/cine_edit.py" mix.json outputs/fastcut <素材目录...> --plan-only` |
| `src/edit/cine_parts.py` | 多曲长集锦自动分章装填（按 `arrange_mix` 编排逐段渲染后整曲铺底） | `python "$R/src/edit/cine_parts.py" mix.json outputs/parts <素材目录...> --plan-only` |
| `src/edit/flashcut/generate.py` | 确定性单回合规则模板快剪（`pulse` 节拍快剪 / `cinema` 电影反拍） | `python "$R/src/edit/flashcut/generate.py" --catalog catalog.json --clip-id <ID> --style pulse --output outputs/fc` |
| `src/edit/velocity_ramp.py` | 连续 S 曲线/三次贝塞尔变速与小数帧混合（可选 `RIFE_NCNN_BIN` 光流补帧） | 按模块或 CLI 调用，支持无卡顿坡道变速 |

## 3. 核验要求

- 无论哪种快剪脚本，首次运行均建议先带 `--plan-only` 确认选入回合数、击杀落拍比例和变速倍率，再正式渲染。
- `grid.py audit` 的取整误差只反映目标拍点量化到 60 fps 的差值，不能替代人耳复听画面动作与音乐重音的真实对齐。
