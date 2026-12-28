---
name: cs2-clip-mix
description: 对 CS2 高光的真实配乐、游戏现场声与混音母带做试听、局部区间电平调整、纯比赛声导出、实录人声分离与逐杀起音核验，并支持无损复制原视频流重新封装。保持原曲原速，不生成替代音乐或合成音效。
---

# CS2 游戏原声、配乐重混与实录分轨

本技能专攻**仅动声音、不动画面**的高效迭代与音画同步核验：基于同版三条无损分轨（`music.wav`、`game.wav`、`mix.wav`）做局部增益调整或纯比赛声重封，并整合 `rebeat` 实录分轨与 `highlight_audio` 响度控制能力。

> 约定：`$S` 为本技能目录，`$R` 为 `cs2-clip-kit` 仓库根目录，`$E` 为 `$R/src/edit/echoes`（或工程内可信 `echoes` 目录）。所有输出均写入新目录，绝不覆盖原始分轨。

## 1. 局部调音量并无损复制视频流重封装（最快路径）

只需压低/抬高某一章或某段帧区间的音乐或比赛声时，不要重新渲染画面：

```bash
# 按章节调整音乐电平，同时复用原视频流重新封装并校验响度/相关性
python -B -X utf8 "$S/scripts/remix.py" "$Edit" "$Stems" "$Out" --engine "$E" --chapter 9 --music-db -3 --movie "$Movie"

# 按成片帧区间调整比赛声（左闭右开，0 起点）
python -B -X utf8 "$S/scripts/remix.py" "$Edit" "$Stems" "$Out2" --engine "$E" --frames 5131 5443 --game-db +2 --movie "$Movie"
```

- 省略 `--chapter` 与 `--frames` 表示作用于全片；默认在改动区间内部做 45 ms 渐变，严格保持区间外 PCM 采样不变（写入 `remix.json` 的 `outside_unchanged` 与 `changed_samples`）。
- 脚本会先用原 `music.wav` + `game.wav` 复算母带与 `mix.wav` 比对，不通过说明分轨版本不一致，必须先对齐版本。
- 多次微调时，始终从**原始分轨**重新应用最终 dB 差值，严禁对压缩后的 AAC 层层转码。

## 2. 一键导出「仅保留比赛声」版本

```bash
python -B -X utf8 "$S/scripts/remix.py" "$Edit" "$Stems" "$OutGameOnly" --engine "$E" --game-only --movie "$Movie"
```

- `--game-only` 将配乐分轨置零，混音与原始比赛声逐采样一致（不能同时传局部区间或增益参数）。
- 仅在原录具备独立比赛声时有效，无法从已混入 BGM 的单轨成片里剥离原曲。

## 3. 修改剪辑表配乐段落后仅重建音轨

当需要改变单镜头现场声增益（`cuts[].db`）或改动配乐取段入点/长度/淡化时，修改剪辑表副本后只跑 `sound.py`：

```bash
python -B -X utf8 "$E/sound.py" "$EditCopy" "$NewStems"
```

- `$NewStems` 必须为新目录；若原录或曲目 SHA-256 校验失败，核对原始音频文件，严禁为绕过校验擅自篡改散列。
- 若使用离线归集包（仅含本版等长裁剪乐轨），重选原曲其他乐句需回到含完整原曲的主工程。

## 4. 实录分轨与逐杀起音核验（`src/edit/rebeat/` & `src/edit/highlight_audio.py`）

针对赛事长片或需要精细控制击杀瞬态的实录混音，仓库提供确定性音频处理模块：
- `src/edit/rebeat/separate.py`：保留原相位的人声分离（不生成额外音频）。
- `src/edit/rebeat/attack.py` & `mixer.py`：以采样号分界的短时增益曲线与 48 kHz 双声道实录剪辑。
- `src/edit/rebeat/audit.py`：对齐成片游戏声与配乐，逐事件输出实际响度差与最近瞬态位置。
- `src/edit/highlight_audio.py`：按视频帧拼接游戏原声、局部压低背景音乐并在 AAC 编码后复测响度（目标 -18 ~ -14 LUFS，真峰值 ≤ -1 dBTP）。

## 5. 声画复核要点

- 重点试听起段、换曲接缝、高密度连杀和结尾淡出：排查削波、声像突跳、节奏漂移、枪声被音乐掩盖或淡化过早。
- `outside_unchanged` 针对 PCM 母带成立；重新编码为 AAC 后帧边界编码器延迟属正常现象，以互相关延迟与实际听感为准。
