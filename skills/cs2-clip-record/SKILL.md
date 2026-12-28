---
name: cs2-clip-record
description: 基于本地 Windows + CS2 + HLAE (AfxHookSource2) 的 Demo 原生第一视角与场外多机位设计、几何遮挡预检、多流录制（画面/深度/人物抠像/音频）、同 tick 反拍对照与声画偏移校准。当用户需要录制 Demo 回合、检查机位遮挡、对比同场多个机位或校准实录音频偏移时使用。纯成片裁切无需本技能。
---

# CS2 HLAE 录制、机位设计与声画校准

本技能覆盖**纯本地 HLAE 录制链路**（不依赖 OBS 或外部录制服务），并区分两类工作：
- **离线机位分析 / 预检 / 声画校准**：跨平台可运行（无需启动 CS2）。
- **实际游戏录制**：仅限 **Windows + CS2 + HLAE (`AfxHookSource2.dll`)**，且严禁在 CS2 或 HLAE 已运行时强行接管。

> 约定：`$S` 为本技能目录，`$R` 为 `cs2-clip-kit` 仓库根目录，`$E` 为 `$R/src/edit/echoes`（或工程内可信 `echoes` 目录）。

## 1. 录制前环境检查（Windows 实录必需）

实录前先确认环境变量已配置（或通过 `python "$R/skills/manage.py" --doctor` 一键自检）：

- `HLAE_EXE`：`HLAE.exe` 绝对路径
- `HLAE_HOOK_DLL`：`AfxHookSource2.dll` 路径（未设时默认取 `HLAE_EXE` 同级 `x64/AfxHookSource2.dll`）
- `CS2_GAME_DIR`：CS2 的 `game` 目录（含 `bin/win64/cs2.exe` 与 `csgo/cfg`）

注意：
1. 确认当前没有正在运行的 `cs2.exe` 或 `hlae.exe`；录制进程通过 `outputs/.hlae-record.lock` 互斥，超时只报错，不强杀游戏。
2. 先用 `--plan-only` 或 `--preview` 在新目录预览生成的导演脚本，确认 tick 范围与机位无误后再启动 CS2。
3. 补拍必须使用新输出目录与新素材编号，严禁覆盖原录。

## 2. 现有机位对照（离线，无需启动游戏）

比较剪辑表中某一镜头的当前机位与同场备选机位（含可选深度流）：

```bash
python -B -X utf8 "$S/scripts/angles.py" "$Edit" "$Out" --engine "$E" --shot 57 --frames 5341 5355 5365 --depth
```

- 不传 `--frames` 时均匀抽样；`--alt` 指定已校准同场机位，默认对照该镜头的声源；无深度流时去掉 `--depth`。
- 输出 `angles.jpg`（左列为当前未调色原录，后续列为对照机位与深度）及 `angles.json`（各路采样时刻与偏差）。
- 静态几何预检无法拦截动态烟雾、人物出画与前景特效：先看事件前后主角、对手与结果是否清晰；能换同场可见机位就走 `cs2-clip-edit` 局部换镜，缺角度再补录。

## 3. 单回合 HLAE 多流录制与合成（`hlae_record.py`）

适合快速录制单个高光回合的干净第一视角或自动运镜多流素材（`beauty`、`depth`、`players`、`audio.wav`）：

```bash
# 仅生成 plan.json 与 afx_director_preview.js 预演（跨平台）
python "$R/src/record/hlae_record.py" path/to/match.dem "<玩家名>" outputs/rec_r13 --round 13 --cam-mode pov --fps 60 --clean-hud --plan-only

# 正式启动 HLAE + CS2 录制（Windows）
python "$R/src/record/hlae_record.py" path/to/match.dem "<玩家名>" outputs/rec_r13 --round 13 --cam-mode pov --fps 120 --res 1920x1080 --clean-hud

# 可选：用纯 FFmpeg 合成深度虚化与原生高帧慢动作样片
python "$R/src/record/hlae_compose.py" outputs/rec_r13 --out outputs/rec_r13/compose.mp4 --out-fps 60
```

- 指定连续第一人称区间可加 `--tick-range START END`（左闭右开，仅限 `--cam-mode pov`）。
- 支持 `--aspect 16:9|4:3|9:16`（4:3 默认后处理拉伸至 16:9，加 `--no-stretch-43` 保留原生比例）。

## 4. `echoes` 离线多机位清单、几何预检与声画校准

用于多机位精剪工程（场外轨道 + 第一视角组合）：

```bash
# 1. 场外相机轨道三角网格遮挡预检（第一视角 pov_names 清单可跳过）
python -B -X utf8 "$E/preflight.py" "$Angles" path/to/map_tri "$Checked" --adjust

# 2. 生成导演脚本预览（不启动 CS2）
python -B -X utf8 "$E/capture.py" "$Checked" "$Preview" --data "$R" --ids "$Id" --preview

# 3. 正式录制（Windows，需含 demoparser2 与 HLAE 环境）
python -B -X utf8 "$E/capture.py" "$Checked" "$Takes" --data "$R" --ids "$Id"

# 4. 用 Demo 事件 tick 与实录音频估算起点偏差 offset
python -B -X utf8 "$E/align.py" "$Takes" "$Anchors" "$Report"
```

- 场外轨道每行格式：`[tick, x, y, z, target_x, target_y, target_z, fov, roll]`，相邻机位共用边界 tick，剪辑切点避开机位边界。
- 声画换算公式：`实录秒数 = (tick - start_tick) / 64 + offset`。核对匹配数、残差与波形后，将确认值写入剪辑表副本的 `sources.<id>.offset`。
- 跨机位替换必须校验两路素材拥有相同 `demo_sha256`、覆盖所需 tick 区间且角色身份一致。
