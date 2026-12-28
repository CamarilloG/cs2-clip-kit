# CS2 高光快剪一键生成 · 脚本接入索引

## 玩家入口

在已有回合的「生成高光」处展示两种风格。默认「节拍快剪」，选择后一次提交生成任务。后台按已登记事件、机位与真实录音执行固定算法。生成全程无需大模型、提示词、人工逐段标记或网络推理服务。

| 风格 | 玩家看到的变化 | 素材要求 |
| --- | --- | --- |
| 节拍快剪 `pulse` | 跟随鼓点压缩等待，连续动作保留第一视角，重音处短暂减速并提亮 | 原始画面与比赛声 |
| 电影反拍 `cinema` | 较长的起收镜头，冷色调，条件合适时加入环境镜头或结尾反拍 | 第一视角即可。额外镜头取自同一对局中已有且时间覆盖的机位 |

本机体验目录已配置 `catalog.json`，双击 `start.cmd`，选回合和风格，点「一键生成」。面板只承担选择、发起、状态和播放。线上客户端可直接使用既有页面。

## 调用与返回

```json
{"clip_id":"d5_pov","style":"pulse"}
```

1. 上游校验账号对该片段的使用权限，从可信服务取得本次任务的素材清单与曲库。额外字段、未知标识和路径形式的标识会被拒绝。
2. 已有队列在独立工作进程中调用 `generate.run(job, book, output_dir, width=1280)`。使用解压后的 `flashcut` 作为工作目录或加入 Python 搜索路径。目录按访问权限隔离。
3. 仅在成功后把 `movie` 对应的 MP4 交给既有存储和播放流程。返回还含 `cache_hit` 和 `result`。内部路径、事件明细、日志和清单仅供工作进程使用。
4. 多机位渲染异常时，自动用第一视角重试一次，记录 `result.fallback`。无有效原录、曲目变更或验收失败时抛出异常。建议保留原有生成方式供失败回退。线上队列、权限与回退对接仍需平台实现。

```python
from pathlib import Path
from catalog import read
from generate import run

def handle(job, authorized_catalog, output_dir):
    result = run(job, read(authorized_catalog), Path(output_dir))
    return Path(result["movie"])
```

同一输出目录的同一任务用文件锁串行。模板、轨道、剪辑表、分辨率、核心源码及源文件状态参与指纹。成片复用前核对验收记录和文件摘要。录制服务应冻结已登记文件。跨机器调度时仍由平台负责任务去重、超时、限流和清理中间文件。

## 素材交接

### 单个 MP4

工作进程只需接收第一视角原录、事件和已登记的真实曲目。无需安装游戏或提供原始 Demo。视频由上游保证 16∶9 恒定帧率、24 至 240 fps、画面和双声道现场声起点对齐。输出为 60 fps H.264、48 kHz 双声道 AAC。原片含界面时保留画幅。

`catalog.json` 示例中的路径、摘要、时间和名称均为示意值。运行前替换为受信任服务登记的实际值。

```json
{
  "clips": {
    "round_08": {
      "movie": "D:/media/round08.mp4",
      "movie_sha256": "<原录文件的 SHA-256>",
      "sha256": "<对局指纹>",
      "actor": "101", "player": "P1", "round": 8, "map": "de_nuke", "side": 2,
      "pov": "round_08", "tickrate": 64, "start_tick": 4000, "offset": 0.0,
      "events": [
        {"id": "e1", "tick": 4192, "hs": true, "other": "P2"},
        {"id": "e2", "tick": 4256, "hs": false, "other": "P3"}
      ]
    }
  },
  "tracks": {
    "phantom": {"file":"D:/music/a.flac","sha256":"<曲目文件的 SHA-256>","name":"曲目 A","cue":12.0,"available":40,"bpm":127},
    "spell": {"file":"D:/music/b.flac","sha256":"<曲目文件的 SHA-256>","name":"曲目 B","cue":15.0,"available":40,"bpm":128}
  }
}
```

- 事件由上游按同一主角、同一回合筛选，阵营取 2 或 3，时间为 64 tick。视频秒数 = (tick − start_tick) ÷ 64 + offset。上游需保证时间校准、事件归属、文件和元数据相互匹配。片段两端应预留足够画面，建议各留 3 秒。
- 支持每回合 1 至 5 次击杀。相同事件 ID 的重复记录去重，冲突记录报错。同一 tick 的不同事件保留并共享重音。极近的动作按原速细节保留。
- 音乐按固定 BPM 和 4/4 拍登记。`cue` 是一个小节起拍的原曲秒数，`available` 是从该点开始连续可用的秒数。曲库入库时一次性校准并核验使用范围。音乐全程原速，素材缺失或长度不足时终止。无生成音乐或合成节拍替代。
- `index_local.py` 是两批既有多轨录制的离线适配示例。它读取原录目录、事件、机位预检和时间校准数据。生产侧可直接构造清单。普通 MP4 路径无法提供反拍。

### 多机位与剪辑规则

| 可复用能力 | 入口 | 关键行为 |
| --- | --- | --- |
| 原录核对 | `catalog.material`、`native.ingest` | 按输入类型装载原录，检查时长与登记信息 |
| 节拍分配 | `planner.ordered`、`rhythm` | 以四分之一拍为候选，结合速度变化和重音分配事件位置 |
| 等待压缩 | `groups_for_edit` | 按模板间隔拆组，保留动作前后画面 |
| 速度曲线 | `smooth` | 对源 tick 与输出帧做单调映射，动作处减速 |
| 多机位 | `opening`、`angle`、`visibility` | 按同场、连续覆盖、预检与取景估算选镜头，关键帧始终保留第一视角。几何估算无法保证画面中主体清晰 |
| 视觉与音乐 | `arrange`、`styles.json`、`echoes` | 动态标题、调色、转场、重音强调，适配干净原录的推拉和景深，现场声随画面变速，原曲连续播放 |
| 验收与交付 | `generate.run`、`native.render_full` | 写入临时目录，校验帧数、时间戳、音轨及封装同步，通过后发布 |

同一风格的节奏、调色、机位开关、曲目绑定和混音参数保存在 `styles.json`。变更后递增 `version` 并重跑回归。增加风格还需同步命令行选项与面板布局。

## 运行与验证

建议使用已验证的 Windows、Python 3.11、FFmpeg 与 ffprobe（含 libx264），以及微软雅黑、Arial Black 和 Segoe 字体。桌面入口另需 Tk 和 pythonw。使用默认 Python 环境安装依赖，或在已激活的虚拟环境中执行。

源码工作区打包时，`--engine` 指向独立渲染引擎目录 `src/edit/echoes`。版本和文件摘要见 `engine.lock.json`。可从同一个仓库获取该版源码。已包含引擎的本地脚本包直接从解压步骤开始。

```powershell
# 在仓库根目录执行
git archive --format=zip --output=engine-src.zip ee1acdd7cf70bea8e316555e1e3e30a467031e51 src/edit/echoes
Expand-Archive -LiteralPath engine-src.zip -DestinationPath engine-src
python src/edit/flashcut/package.py --engine engine-src/src/edit/echoes --output flashcut.zip
Expand-Archive -LiteralPath flashcut.zip -DestinationPath runtime
Set-Location runtime/flashcut
python -m pip install -r echoes/requirements.txt
python -m unittest discover -s tests
# 将真实素材清单配置为 catalog.json 后执行
python -X utf8 generate.py --clip round_08 --style pulse --plan
python -X utf8 generate.py --clip round_08 --style pulse --output results
python -X utf8 acceptance.py --catalog catalog.json --output results --report report.json
```

命令行最后一行为 JSON，前面可含渲染日志。`--plan` 仅生成剪辑表并验证时间曲线。批量复核会重新规划所有组合，核对已存在成片的指纹、验收记录与摘要。尚未渲染的组合标记为 `rendered=false`。脚本包不含音乐、用户数据、原录和依赖安装包。
