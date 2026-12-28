# Demo 同期声

镜头按成片帧号和 Demo tick 建一条时间曲线。画面使用每帧第一个采样点的时刻，声音沿相同的曲线逐采样读取。发生变速时，原声的音高也随录制速度变化，处理过程不会加入新的游戏音效。

## 接入

以 `src` 为 Python 模块根目录，需要 NumPy 和 SciPy。调用方提供已经解码到目标采样率的浮点双声道数组，形状为 `(采样数, 2)`。两路录制要先各自核对 Demo 的 SHA-256 和起始 tick。

```python
from edit.sync.audio import assemble
from edit.sync.clock import Clock, Take


def render_pair(digest, recording):
    view = Take("player", digest, 1000, 0.010)
    angle = Take("camera", digest, 994, -0.002)
    first = Clock([[0, 1010], [30, 1042]], view, view)
    second = Clock([[30, 1042], [60, 1074]], angle, view)
    video_seconds = [c.picture_seconds() for c in (first, second)]
    pcm = assemble([first, second], lambda take: recording[take.name], frames=60)
    records = [c.record() for c in (first, second)]
    return video_seconds, pcm, records
```

## 时间基准

- 默认每秒 64 tick、60 帧、48,000 个双声道采样，每个输出帧正好对应 800 个采样。采样率须是成片帧率的整数倍。
- `offset` 是录制起点所对应的校准秒数。原录位置等于 `(tick - start_tick) / tick_rate + offset`，允许起点落在第一个可读采样前，实际使用范围仍须有完整原声。
- 两列锚点采用保形三次插值。第三列可指定速度倍率，1 代表原速，使用分段三次 Hermite 插值。每个镜头从起始帧到终止帧之前，切换后由新镜头接手。
- 同一条声源在同一 tick 连贯切换机位时保持原声。跳过等待或更换录音源时在镜头内部短淡化。空档保留静音，便于另剪无声的选手席或场馆实拍。
- `record()` 记录两路录制的文件标识、Demo 摘要、采样区间、时间范围和速度极值。它可与原始锚点一起保存，供后续核查。

## 验证

在项目根目录执行 `python -m unittest discover -s tests -p test_replay_sync.py`。测试覆盖原速直通、变速瞬态、不同机位起点、立体声、空档、无声输入、非单调曲线和越界拒绝。项目内按真实片源另验事件时刻、录制偏移及成片封装延迟。
