# 赛事剪辑引擎

可把离线 Demo 实录、固定视角录像、比赛转播与原速音乐放到同一条 60 fps 时间线上。原录像只读。脚本以独立进程运行，渲染缓存可供多次导出复用。

## 环境

- Windows、Python 3.11 或以上、FFmpeg 与 FFprobe。依赖 NumPy、SciPy、OpenCV、Pillow、PyAV，需支持 libx264。字幕默认使用系统自带的 Impact、Arial、Consolas 和微软雅黑。
- `--engine` 指向本地已核验的 `src/edit/echoes` 目录，包含同版 `timeline.py`、`render.py`、`look.py`、`sound.py` 和 `verify.py`。这个目录会作为 Python 依赖导入，仅使用可信源码。
- 工程清单与原始影音留在本机。终版导出使用新的影片路径。工作目录用于存放同版本混音、镜头与检查报告。

## 渲染

```powershell
$run = 'src/edit/tournament/assembly.py'
$common = @('edit.json','movie.mp4','--engine','./echoes','--work','./work','--width','1920','--crf','15')
python -B -X utf8 $run @common --mode check
python -B -X utf8 $run @common --mode picture --only 1 2
python -B -X utf8 $run @common --mode audio
python -B -X utf8 $run @common --mode full
```

`check` 核验时间线、镜头范围、素材散列、音视频流和事件映射。配乐、现场声音的散列在混音时核验。`picture` 只准备画面，从第 1 镜起编号。`full` 复用相同输入的镜头，生成混音并写入章节，随后全片解码检查。若终检失败，保留文件供诊断。修改引擎或编码器版本后应换用新的缓存目录。

## 字段

沿用 Echoes 的 `sources`、`cuts`、`music`、`events`、`chapters` 与 `frames`。成片帧号从 0 开始，出点不含终止帧。第一个镜头须从 0 帧开始。每个事件的 `frame` 和 `time` 分别记录成片整数帧和目标乐拍秒数。

| 类型 | 字段 | 用途 |
|---|---|---|
| Demo 原录 | `sources[id].sha256`、可选的 `offset` | 使用回放文件 SHA-256 和校准秒差。镜头的 `keys` 按比赛 tick 定位 |
| 固定视频 | `sources[id].video`、`sha256` | 指向 1920×1080、约 60 fps 的本地音画文件。以视频散列核对。支持非零首帧时刻，按原始显示时间定位 |
| 事件 | `tick`、`original_tick` | 固定视频的源坐标为本地显示时间乘 64，`original_tick` 单独保留比赛回放 tick。禁止把二者混用 |
| 画幅 | `program`、`full_frame` | 转播保留完整记分界面。仅启用前者时居中显示，同时启用则走全幅 YUV 4:2:0 帧管线 |
| 选手标识 | `label` | 以 `start`、`end`、`player`、`detail` 和可选的 `tag` 指定成片帧范围与文字 |
| 标题 | `cards` | 各条包含 `main`、`top`、`lower`、`start`、`end` 和可选的宽度比例 `size` |
| 音乐电平 | `music_gain` | 可选的 `[[成片秒数, 分贝], ...]` 数组。时间严格递增，增益在 −60 到 0 dB 内按分贝线性插值，首尾沿用最近值。用于在现场收音处降低配乐电平，保留原始音高及播放速度 |
| 同期声 | `venue` | 需要减弱转播解说的来源编号列表。仅处理对应的变速音轨，合轨解说仍可能残留 |
| 原速收音 | `beds` | 各条使用 `file`、`sha256`、`start`、`at`、`length`、`db`、`fade`，时间单位秒。用于保留整句解说和现场反应 |

## 验收与限制

`work/<影片名>-<摘要前缀>/verify.json` 记录逐帧时间误差、画幅、静止与极端亮度区间、章节、响度和封装音频互相关。全幅镜头不要求上下遮幅，有字幕的遮幅检验字幕上下留白，同时记录含字区域的亮度。数值验收不能确认人物身份、击杀可见性或音乐重拍，仍须对照比赛事件抽查实录。转播视角切换、图层延迟和原生慢动作均可影响真实画面与击杀提示之间的间隔。

```powershell
python -B -m unittest discover -s tests -p test_tournament.py
```
