---
name: cs2-clip-qc-export
description: CS2 高光成片技术验收与抽帧质检（黑边/时码/响度/同帧双杀/异常暗亮场与静帧排查）、按章节/事件/帧区间无损逻辑截取独立 MP4、生成离线可搜索事件回看页，以及 echoes 工程离线归集迁移。用户只做质检时不自动改片；只取现成片段时不启动游戏或重渲。
---

# CS2 成片质检、分段导出与离线回看交付

本技能负责交付前的**验收闭环**与交付期的**按需切片/回看/打包迁移**，全程离线运行，无需启动 CS2，也无需重渲完整视频。

> 约定：`$S` 为本技能目录，`$R` 为 `cs2-clip-kit` 仓库根目录，`$E` 为 `$R/src/edit/echoes`（或工程内可信 `echoes` 目录）。`$Edit` 与 `$Movie` 必须为同一版本。

## 1. 成片抽帧质检与全片技术验收

```bash
# 按章节抽检事件前后帧（细节复查，无需原录）
python -B -X utf8 "$S/scripts/inspect_cut.py" "$Edit" "$Movie" "$SpotDir" --engine "$E" --chapter 9 --mode details

# 全片技术验收（逐帧检查时码/像素格式/黑边/章节/音画时长/响度/真峰值，带 mix.wav 时同时测封装延迟）
python -B -X utf8 "$S/scripts/inspect_cut.py" "$Edit" "$Movie" "$FullDir" --engine "$E" --mode both --full --mix "$MixWav"
```

- `--mode` 可选：`events`（每个唯一事件帧一张）、`details`（追加事件前后帧）、`shots`（每镜前中后）、`both`（事件 + 分镜）、`issues`（配合 `--full` 聚焦疑似暗场、过亮段和静帧）。
- 区分三层结论：① **技术校验**（`check.json` 的 `technical_passed`，空值表示仅抽检）；② **事件正确性**（同帧双杀、胜负揭示、字幕、枪声）；③ **人工观感判断**（遮挡、烟雾、出画、音乐重音体感）。
- 汇报问题按「成片帧 / 章节 / 镜头号 / 现象 / 证据 / 建议局部修订」列出；用户仅要求质检时不擅自改片。

## 2. 按章节、事件或帧区间截取独立片段

只需 Python 3.11、FFmpeg、FFprobe，无需原录、原曲或 `echoes` 引擎：

```bash
# 仅预览截取计划（不编码）
python -B -X utf8 "$S/scripts/segment.py" "$Edit" "$Movie" "$Out" --chapter 9 --plan

# 按全片事件位置编号导出（前留 1 秒、后留 1.5 秒，严格不跨章）
python -B -X utf8 "$S/scripts/segment.py" "$Edit" "$Movie" "$Out" --event 32 --before 1 --after 1.5

# 按 0 起点成片帧区间导出（左闭右开），并缩放至 960p 轻量版
python -B -X utf8 "$S/scripts/segment.py" "$Edit" "$Movie" "$AltOut" --frames 5131 5443 --width 960
```

- 只知道选手名时，先用 `cs2-clip-select/scripts/locate.py --edit "$Edit" --player <选手名>` 获取 `event_index.position`。
- 导出后核对 `clip.json` 中的 `event_window.actual_frames` 与 `limited_by`：若触发 `chapter_start` 或 `chapter_end`，说明章界收短了留白，汇报时需明确说明实际留量，不把单段说成完整回合。

## 3. 生成离线可搜索事件回看页（`moments.py` + `posters.py`）

把筛选与下载权交给观看者时，批量预切独立片段并生成零外链离线单页：

```bash
# 1. 准备片段（先用单个 --chapter 测试；省略 --chapter 为全片所有事件建片）
python -B -X utf8 "$S/scripts/moments.py" prepare "$Edit" "$Movie" "$Shelf" --chapter 9 --width 960 --before 1 --after 1.5

# 2. 可选：为每个片段避开闪白/暗场重挑封面帧（需 PyAV/OpenCV/NumPy）
python -B -X utf8 "$S/scripts/posters.py" "$Shelf"

# 3. 生成离线网页（打开 index.html 即可按玩家/地图/同刻多杀搜索并保存本机 MP4）
python -B -X utf8 "$S/scripts/moments.py" page "$Shelf"
```

- 页面支持锚点直达（如 `index.html#p033`）；移动交付时保持 `index.html` 与同级 `媒体/` 目录相对位置不变。

## 4. 全片多轨试听回看页与工程离线归集（`echoes`）

```bash
# 生成支持章节、逐帧检查与配乐/比赛声分轨切换的离线回看页
python -B -X utf8 "$E/review.py" "$Edit" "$Movie" "$PageHtml" --poster "$Poster" --small "$SmallMp4" --prepare "$StemsDir" --tracks "$TracksDir"

# 将实际用到的原录、剪辑表、等长配乐轨与引擎归集到独立目录（含逐文件散列校验）
python -B -X utf8 "$E/collect.py" "$Edit" "$OfflineBundle"

# 在归集目录内离线重建影片验证可复现性
python -B -X utf8 "$OfflineBundle/echoes/build.py" "$OfflineBundle/剪辑表.json" "$NewVideo" --work "$Work"
```

- `collect.py` 不带原始 Demo 与未裁剪完整原曲，适合跨机器交接调色、切镜与重混；迁移后先验散列，再抽渲单镜确认环境一致。
- 勿上传或公开分发未获授权的比赛录像、第三方音频或商业曲目原件。
