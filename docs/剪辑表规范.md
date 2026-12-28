# CS2 多机位剪辑

## 离线重剪

成片为 60 帧横屏 H.264，片源为 64 tick 真实对局的无界面录制。每次录制都保留独立的现场声文件，场外机位还可保留深度流。配乐直接读取本地音频原件，剪辑表控制取段、音量与淡化。变速只作用于实录画面和现场声。

在 Windows 上使用 Python 3.11、FFmpeg 和 FFprobe。合成需要 Windows 字体目录中的微软雅黑粗体和 Arial Black。昵称里的特殊符号会尝试 Segoe UI Symbol 和 Segoe UI Emoji。渲染和质检无需启动游戏。命令在项目根目录执行。

```powershell
$engine = 'src/edit/echoes'
python -m pip install -r "$engine/requirements.txt"
python "$engine/build.py" path/to/edit.json path/to/review.mp4 --width 960 --crf 17 --work path/to/cache
python "$engine/build.py" path/to/edit.json path/to/master.mp4 --work path/to/cache
```

`build.py` 默认输出 1920×1080、60 fps、CRF 14、BT.709、AAC 双声道 48 kHz。上下黑边各 116 像素，实际画幅 1920×848。目标文件已存在时拒绝覆盖。每个版本生成独立的剪辑表、节拍表、配乐和现场声分轨、混音及验收结果。指定 `--audio-only` 可单独试听混音。缓存按剪辑参数、源文件路径与时间、脚本版本区分，改混音增益不会使已有镜头失效。

| 入口 | 输入与结果 |
|---|---|
| `preflight.py` | 相机轨迹清单和地图三角网格。检查取景中心遮挡，保留原清单 |
| `capture.py` | 离线回放和机位清单。生成无界面画面、现场声和可选的深度流 |
| `align.py` | 原录及分镜事件 tick 数组。估算起点偏移，记录匹配数和残差 |
| `timeline.py` | 以成片帧和回放 tick 建立单调时间曲线，检查时间线、跨机位和错用声源 |
| `sound.py` | 核验配乐散列，处理现场声的起音、声像及衔接，输出三个 WAV |
| `render.py` | 逐帧合成，可只导出指定帧或指定镜头。支持播放器章节 |
| `verify.py` | 全片解码，检查时间戳、帧数、声道、黑边、响度、真峰值及混音偏移 |

## 素材结构

```text
edit.json
takes/
  alley_pov/
    plan.json
    record_meta.json
    take0000/
      beauty/video.mp4
      audio.wav
  alley_cam/
    plan.json
    record_meta.json
    take0000/
      beauty/video.mp4
      depth/video.mp4
      audio.wav
```

`record_meta.json` 中的 `plan` 和 `fps` 来自录制环节。读取时只取 `streams.take_dir` 的末级目录名，允许搬迁整个素材库。相对路径以剪辑表所在目录为基准。每个输入需要独立的素材编号；已完成的同名同配置录制会复用，不同配置需要新编号。

## 拍摄与校准

录制沿用项目 `src/record/hlae_record.py` 的 HLAE、CS2 路径与原录查找逻辑，须使用包含项目回放解析依赖的 Python 环境。支持 `HLAE_EXE`、`HLAE_HOOK_DLL` 和 `CS2_GAME_DIR`。使用本地 Demo，录制进程共享 `outputs/.hlae-record.lock`。启动前检查已有游戏和录制进程；超时只报告，不强制关闭。先用独立目录预览机位脚本。

```powershell
$engine = 'src/edit/echoes'
$python = '.venv/Scripts/python.exe'
& $python "$engine/preflight.py" angles.json outputs/geometry/tri checked.json --adjust
& $python "$engine/capture.py" checked.json preview --data . --preview
& $python "$engine/capture.py" checked.json takes --data . --ids alley_cam
& $python "$engine/capture.py" players.json takes --data . --ids alley_pov
python "$engine/align.py" takes anchors.json calibration.json
```

场外清单为 JSON 数组。每项含 `id`、`demo`、`demo_sha256`、`map_name`、`tickrate`（64）、`fps`、`start_tick`、`end_tick`、`depth`、`cameras`。每个机位至少有两个关键帧，相邻机位共用边界 tick。每行按 `[tick, x, y, z, 目标x, 目标y, 目标z, 视野角, 横滚角]` 排列。全程在世界坐标中插值，保留人物与环境的空间关系。

第一视角清单用 `"pov_names": ["游戏内显示名", "备用显示名"]` 替换 `cameras`，一般设 `"depth": false`。别名应来自同一参赛者。清单中路径为实际文件名，建议使用绝对路径。静态地图校验不能识别动态烟雾、人物出画和前景特效。录制后仍需看片，切点应避开机位边界。

`anchors.json` 将原录编号映射到对应的现场声事件 tick 数组，例如 `{"alley_pov": [20110, 20165, 20211]}`。偏移计算式为原录秒数减去 `(tick - start_tick) / 64`。核对波形与事件后，将选定值写入 `sources` 的 `offset` 字段。

## 剪辑表

片源、配乐和对局内容均留在本地。最小剪辑结构如下，示例时间只用于说明字段关系。添加配乐时填写与本地原件相符的 64 位十六进制 SHA-256，脚本会逐项核验。

```json
{
  "frames": 180,
  "takes": "takes",
  "sources": {"alley_pov": {"offset": -0.025}},
  "cuts": [
    {
      "src": "alley_pov",
      "keys": [[0, 20046], [60, 20110], [180, 20238]],
      "grade": "base",
      "accent": [[60, 0.5]],
      "db": -4
    }
  ],
  "events": [
    {
      "src": "alley_pov", "group": "alley", "tick": 20110,
      "frame": 60, "time": 1.0, "track": "曲名", "beat": 2,
      "player": "选手甲", "other": "选手乙", "hs": true, "side": 2
    }
  ],
  "music": [],
  "chapters": [{"frame": 0, "title": "开场"}]
}
```

| 字段 | 规则 |
|---|---|
| `keys` | 输出帧与源 tick 均严格递增，区间左闭右开。可为全部锚点增加第三列，指定源秒与成片秒之比 |
| `events` | 同一 tick 的多条事件共用一帧；`time` 为取整前的目标秒数。每条记录必须能反查到对应镜头的源 tick |
| `music` | 每项包含 `file`、`sha256`、`at`、`start`、`length`、`db`、`fade`。前三个时间值依次为成片入点、原曲入点和取段秒数。淡化为首尾秒数数组 |
| `sound`、`match` | 场外镜头指定同场另一机位作为声源。可写入首尾叠化帧数，如 `[9, 6]`，两路始终读取同一 tick。匹配源须来自同一 Demo |
| `zoom`、`x`、`y`、`roll` | 构图参数可用单值或等距关键帧数组，横纵偏移为相对全画幅中心的比例 |
| `lens`、`focus`、`backlight` | 实录深度虚化强度、焦面距离和近远景剪影区间。深度流为 4 至 1024 游戏单位的线性灰度 |
| `scope` | 第一视角实际开镜的 tick 区间，来自回放状态。以 `_pov` 结尾的机位默认显示准星和该组的事件提示 |
| `enter`、`exit` | 默认直接切换，可用 `push`、`pull`、`spin`、`left`、`right`、`up`、`down`、`white`、`fade`。长度以帧计 |
| `titles` | 每项含开始秒数 `at`、持续秒数 `dur` 和 `lines`。每行按文字、相对宽度、相对中心纵向偏移排列 |
| `trim_db` | 混音总线的额外衰减，允许 -24 至 0 dB |

## 本地回看与离线归集

回看页直接加载本地 MP4，支持章节、击杀前一秒跳转、单段循环和逐帧检查。空格控制播放，左右方向键切换章节，英文逗号和句号逐帧移动。两个同时发生的事件共用一个按钮。页面只写入展示用的章节、成片时间与媒体相对地址，不需要联网。媒体在另一盘符时使用本机路径。

```powershell
python "$engine/review.py" edit.json master.mp4 review.html --poster cover.jpg --small small.mp4
python "$engine/review.py" edit.json master.mp4 solo-review.html --prepare path/to/session --tracks audition
python "$engine/collect.py" edit.json offline
python "offline/echoes/build.py" "offline/剪辑表.json" recut.mp4 --work work
```

`--prepare` 读取合成目录的 `music.wav` 和 `game.wav`，把原有画面分别与两个声轨封装为 `music.mp4` 和 `game.mp4`。切换时复用当前时间码，避免浏览器的两个媒体时钟产生偏差。仅提供 `--tracks` 可复用已经制作的同版试听文件。不需要分轨时省略这两个参数即可。

`collect.py` 将实际使用的实录、时间线、引擎和当前版本的配乐剪辑轨收进新目录，逐个核对文件散列。离线目录只保留渲染所需元数据，适合同一配乐方案下的调色、切镜和重新混音。改动原曲选段需要保留原工程及音乐源文件。回放、媒体与生成的回看页均留在本地。

## 质检与回归

```powershell
python "$engine/render.py" path/to/edit.json path/to/stills --stills 20 50 110
python "$engine/verify.py" path/to/edit.json path/to/master.mp4 path/to/check.json --mix path/to/mix.wav
python -m unittest discover -s tests -p test_echoes_edit.py
```

`verify.json` 中的 `passed` 只覆盖编码和时间检查。暗场、过亮片段和静帧按帧号列出，需结合转场与实际构图复查。节拍误差衡量目标时间落到整数帧的差值。混音相关性衡量 AAC 与封装前 PCM 在抽样窗口内的相对延迟。两项均不能代替人工核对原始事件、音画和音乐重音。
