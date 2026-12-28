"""高光回归使用小型合成事件和临时目录，不启动游戏，不连接外部服务。"""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import importlib.util
import unittest
from unittest.mock import patch

if not importlib.util.find_spec("demoparser2"):
    raise unittest.SkipTest("需要安装 demoparser2")

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))
import _paths  # noqa: E402
import highlight_audio as audio
import highlight_capture as capture
import highlight_overlay
import highlight_plan as plan
import highlight_qc as qc
import highlight_render as render
import highlight_review as review
import highlight_timeline as clock
import hlae_cam
import hlae_record
import produce_highlights as cli


def event(t, victim, attacker="p", seq=0, **flags):
    """p 和 a 开头的玩家为 T，b 开头的玩家为 CT。"""
    return dict(tick=t, round=1, user_steamid=victim, user_team_num=3 if victim.startswith("b") else 2,
                attacker_steamid=attacker, attacker_team_num=3 if attacker.startswith("b") else 2,
                seq=seq, **flags)


def situation(rows, mates=0, rivals=3, winner="T", end=None):
    roster = dict(p=2)
    roster.update({f"a{i+1}": 2 for i in range(mates)})
    roster.update({f"b{i+1}": 3 for i in range(rivals)})
    pointers = {}
    for row in rows:
        pointers.setdefault(row["tick"]-1, roster.copy())
        roster.pop(row["user_steamid"], None)
    end = end or rows[-1]["tick"]
    r = dict(round=1, freeze_end_tick=0, end_tick=end, window_end_tick=end+450, winner_side=winner)
    return r, pointers


def analyze(rows, **opts):
    r, rosters = situation(rows, **opts)
    return plan.analyze_round(r, rows, "p", rosters)


def clutch():
    return analyze([event(220, "b1", thrusmoke=True), event(3100, "a1", "b3"),
                    event(3910, "b2"), event(4169, "b3")], mates=1)


def four():
    return analyze([event(320, "b1", headshot=True), event(903, "b2", headshot=True),
                    event(1006, "b3", headshot=True), event(1444, "b4")], mates=3, rivals=4)


def metrics(n=120):
    return dict(luma=np.full(n, 135.), black=np.zeros(n), white=np.zeros(n), motion=np.ones(n),
                left=np.full(n, .46), right=np.full(n, .54), person=np.full(n, .02))


def item(c, key="m1r01"):
    tick1 = c["end_tick"] + 128
    total = round(tick1 * clock.FPS / plan.HZ)
    return key, dict(map="de_test", player="球员甲", sha256="abcdef", sid="p"), c, dict(
        frames=total, tick0=0, tick1=tick1, metrics=metrics(total//5+1))


def timeline(c):
    return clock.build_timeline([item(c)])


def all_events(tl, kind):
    return [e for clip in tl["clips"] for e in clip["events"] if e["kind"] == kind]


class Selection(unittest.TestCase):
    def test_long_gap_includes_transition_and_winning_kill(self):
        c = clutch()
        self.assertEqual((c["clutch_start"], c["clutch_vs"], c["clutch_win"]), (3100, 2, True))
        self.assertEqual(len(c["spans"]), 3)
        tl = timeline(c)
        self.assertEqual([e["tick"] for e in all_events(tl, "kill")], [220, 3910, 4169])
        self.assertEqual(all_events(tl, "ally_out")[-1]["after"], [1, 2])
        self.assertEqual(all_events(tl, "result")[-1]["tick"], 4169)
        self.assertLess(tl["frames"], 15 * clock.FPS)

    def test_late_one_on_one_survives_cut(self):
        c = analyze([event(300, "b1"), event(506, "b2"), event(2667, "a1", "b3"),
                     event(2835, "b3")], mates=1)
        self.assertTrue(c["clutch_win"])
        self.assertEqual(c["clutch_vs"], 1)
        self.assertEqual(len(c["spans"]), 2)
        self.assertTrue(c["spans"][-1][0] < 2667 < 2835 < c["spans"][-1][1])

    def test_advantage_is_not_a_clutch(self):
        c = analyze([event(300, "b1"), event(893, "b2", "a1"), event(1114, "b3")], mates=4)
        self.assertEqual([k["after"] for k in c["kills"]], [[5, 2], [5, 0]])
        self.assertFalse(c["clutch_win"])
        self.assertEqual(c["clutch_vs"], 0)

    def test_loss_after_pullback_never_announces_a_win(self):
        c = analyze([event(200, "b1"), event(259, "a1", "b2"), event(870, "b2"),
                     event(915, "b3", headshot=True), event(1069, "p", "b4")],
                    mates=1, rivals=4, winner="CT", end=1620)
        self.assertEqual((c["clutch_vs"], c["headshots"], c["clutch_win"]), (3, 1, False))
        self.assertEqual(c["kills"][-1]["after"], [1, 1])

    def test_late_team_result_and_blind_flag(self):
        c = analyze([event(400, "b1", headshot=True), event(438, "b2", attackerblind=True),
                     event(1347, "b3"), event(2627, "b4", "a1")], mates=4, rivals=4)
        tl = timeline(c)
        self.assertEqual([e["flags"] for e in all_events(tl, "kill")], [["爆头"], ["被闪"], []])
        self.assertFalse(all_events(tl, "result"))

    def test_same_tick_sequence_and_posthumous(self):
        c = analyze([event(300, "b1"), event(300, "b2", seq=1), event(300, "p", "b3", 2),
                     event(300, "b3", seq=3)], winner="CT")
        self.assertEqual([k["after"] for k in c["kills"]], [[1, 2], [1, 1]])
        self.assertFalse(c["clutch_win"])
        self.assertIsNone(analyze([event(300, "a1"), event(310, "p")], mates=1))

    def test_missing_roster_disables_clutch_claims(self):
        rows = [event(300, "b1")]
        r, _ = situation(rows, rivals=1)
        c = plan.analyze_round(r, rows, "p", {})
        self.assertIsNone(c["kills"][0]["before"])
        self.assertFalse(c["clutch_win"])
        self.assertEqual(c["clutch_vs"], 0)

    def test_incomplete_and_duplicate_choices(self):
        m = dict(candidates=[clutch(), dict(four(), round=4)])
        self.assertEqual([x["round"] for x in plan.select_rounds(m, rounds=[4, 1])], [4, 1])
        for invalid in ([], [1, 1], [2]):
            with self.assertRaises(ValueError):
                plan.select_rounds(m, rounds=invalid)
        with self.assertRaises(ValueError):
            plan.select_rounds(m, limit=0)
        self.assertEqual(plan.select_rounds(m, 1)[0]["round"], 1)

    def test_clutch_decided_by_round_end_not_last_kill(self):
        c = analyze([event(200, "a1", "b1"), event(320, "b1")], mates=1, rivals=2, end=2200)
        self.assertTrue(c["clutch_win"])
        self.assertEqual(all_events(timeline(c), "result")[0]["tick"], 2200)
        self.assertGreaterEqual(capture._range(c)[1], c["spans"][-1][1])


class Timeline(unittest.TestCase):
    def test_beats_leave_close_actions_one_piece(self):
        entry = item(four())
        tl = clock.build_timeline([entry], beats=[.4*i for i in range(70)])
        self.assertEqual([sum(e["kind"] == "kill" for e in c["events"]) for c in tl["clips"]], [1, 2, 1])
        kills = all_events(tl, "kill")
        self.assertEqual([e["count"] for e in kills], [1, 2, 3, 4])
        self.assertAlmostEqual(kills[2]["frame"]-kills[1]["frame"], 103/64*60, delta=1)
        for clip in tl["clips"]:
            self.assertLessEqual(abs(clip["beat"]["error_ms"]), 1000/(2*60)+.01)
        self.assertEqual(tl["frames"], sum(c["end"]-c["start"] for c in tl["clips"]))

    def test_hud_escapes_player_and_validates_cues(self):
        tl = timeline(four())
        tl["chapters"][0]["player"] = "球员{\\fs500}\n甲"
        with tempfile.TemporaryDirectory() as d:
            ass = Path(d)/"hud.ass"
            highlight_overlay.overlay(tl, ass)
            body = ass.read_text(encoding="utf-8-sig")
            self.assertNotIn(r"\fs500", body)
            self.assertIn("回合胜利", body)
            with self.assertRaises(ValueError):
                highlight_overlay.overlay(tl, ass, cues=[dict(start=0, end=tl["frames"]+1, text="越界")])

    def test_must_include_every_kill_exactly_once(self):
        c = clutch()
        c["spans"].pop()
        with self.assertRaisesRegex(ValueError, "遗漏"):
            timeline(c)
        with self.assertRaisesRegex(ValueError, "重复"):
            clock.build_timeline([item(four()), item(four())])

    def test_no_false_cross_round_state(self):
        tl = clock.build_timeline([item(four()), item(clutch(), "m2r01")])
        first = next(c for c in tl["clips"] if c["key"] == "m2r01")
        self.assertEqual(first["initial"], [2, 3])
        self.assertEqual(first["gap"], 0)
        self.assertEqual(all_events(tl, "kill")[4]["count"], 1)


class Quality(unittest.TestCase):
    def test_bad_angle_rejects_and_good_angle_still_needs_review(self):
        d = metrics()
        self.assertEqual(qc.check_shot(d, 0, 2, "orbit")["status"], "review")
        for key, value, reason in [("black", .5, "大面积暗区"), ("white", .44, "大面积亮区"),
                                   ("near", .8, "近景遮挡"), ("far", .7, "远平面占比异常"),
                                   ("person", 0, "人物覆盖不足"), ("motion", 0, "疑似定帧")]:
            data = {**d, key: np.full(120, value)}
            self.assertIn(reason, qc.check_shot(data, 0, 1, "victim_tp")["reasons"])
        self.assertEqual(qc.check_shot(d, 99, 100, "orbit")["status"], "reject")

    def test_floor_gap_even_when_only_four_percent_black(self):
        d = metrics()
        d.update(lower_band=np.zeros(120), floor_gap=np.zeros(120))
        d["black"][2] = .04
        d["lower_band"][2] = .48
        d["floor_gap"][2] = .51
        self.assertIn("疑似穿地", qc.check_shot(d, 0, 1, "low_sweep")["reasons"])
        self.assertEqual(qc.check_shot(d, 1, 2, "low_sweep")["status"], "review")

    def test_real_short_flash_and_unusable_frozen_main(self):
        x = metrics()
        x["white"][1:3] = .95
        self.assertEqual(qc.check_shot(x, 0, 2, "pov")["status"], "pass")
        x["white"][1:11] = .95
        self.assertEqual(qc.check_shot(x, 0, 2, "pov")["status"], "reject")
        entry = item(four())
        entry[-1]["metrics"]["motion"][:] = 0
        with self.assertRaisesRegex(ValueError, "主录异常"):
            clock.build_timeline([entry])

    def test_portrait_keeps_every_visible_body_and_center(self):
        for left, right in ((.30, .64), (.33, .80), (.08, .69), (.48, .54), (.38, 1.), (.0, .98)):
            d = metrics()
            d["left"][1] = left
            d["right"][8] = right
            crop = qc.vertical_crop(d, 0, 1)
            a, w = crop["x"], crop["width"]
            self.assertLessEqual(a, left)
            self.assertGreaterEqual(a+w+1e-6, right)
            self.assertGreaterEqual((.5-a)/w, 1/3 - .00001)
            self.assertLessEqual((.5-a)/w, 2/3 + .00001)
            self.assertLessEqual(a+w, 1.000001)
        self.assertEqual(qc.vertical_crop({}, 0, 1)["width"], 1)
        self.assertEqual(qc.vertical_crop(d, 0, 1)["width"], 1)

    def test_reject_stale_and_truncated_main(self):
        _, match, c, t = item(four())
        shot = dict(kind="pov", start_tick=0, end_tick=t["tick1"], timescale=1.)
        p = dict(demo_sha256=match["sha256"], player_steamid=match["sid"], round=1,
                 map_name=match["map"], tickrate=64, start_tick=0, end_tick=t["tick1"],
                 shots=[shot], kills=c["kills"], kill_fx=dict(fov_punch_enabled=False,
                 kill_roll_deg=0, dutch_breath_deg=0))
        meta = dict(plan=p, aspect="16:9", fps=60, clean_hud=True, sky_preset="day")
        qc.validate_take(meta, c, match)
        for bad in (dict(p, demo_sha256="other"), dict(p, round=12), dict(p, player_steamid="b1"),
                    dict(p, kills=c["kills"][:2]), dict(p, shots=[dict(shot, timescale=.5)]),
                    dict(p, shots=[dict(shot, kind="victim_tp")]), dict(p, end_tick=1200),
                    dict(p, kill_fx=dict(p["kill_fx"], fov_punch_enabled=True))):
            with self.assertRaises(ValueError):
                qc.validate_take(dict(meta, plan=bad), c, match)
        for changed in (dict(meta, sky_preset="night"), dict(meta, clean_hud=False)):
            with self.assertRaises(ValueError):
                qc.validate_take(changed, c, match)

    def test_mix_dips_only_when_speaking(self):
        game = np.ones((240*audio.STEP, 2), np.float32)
        x = audio.narrated_mix(game, np.zeros(len(game)), [dict(start=60, end=120)])
        self.assertAlmostEqual(x[0, 0], 1)
        self.assertLess(x[80*audio.STEP, 0], .5)
        self.assertAlmostEqual(x[-1, 1], 1)

    def test_single_raw_and_music_share_video(self):
        with tempfile.TemporaryDirectory() as d, patch.object(audio, "game_track"), \
                patch.object(audio, "music_mix"), patch.object(audio, "encode_audio"), \
                patch.object(render, "video") as encode, patch.object(render, "mux") as mux:
            def saved(tl, base, sound, dest, vertical):
                dest.touch()
                return dict(file=dest.name)
            mux.side_effect = saved
            report = render.produce({}, {}, Path(d)/"out", versions=["beat", "original"], bgm="song.mp3")
            self.assertEqual(encode.call_count, 1)
            self.assertEqual(set(report["videos"]), {"beat", "original"})

    def test_beat_version_requires_bgm(self):
        with tempfile.TemporaryDirectory() as d, patch.object(audio, "game_track"):
            with self.assertRaisesRegex(ValueError, "--bgm"):
                render.produce({}, {}, Path(d)/"out", versions=["beat"])


class FilesAndReview(unittest.TestCase):
    def test_no_overwrite_and_no_game_on_plan(self):
        with tempfile.TemporaryDirectory() as d, patch.object(hlae_cam, "analyze_round", return_value={}), \
                patch.object(hlae_record.subprocess, "Popen") as launch:
            folder = Path(d)
            marker = folder/"keep.mp4"
            marker.write_bytes(b"raw")
            with self.assertRaises(FileExistsError):
                hlae_record.main(["test.dem", "p", d, "--plan-only"])
            self.assertEqual(marker.read_bytes(), b"raw")
            self.assertNotEqual(capture.new_path(folder, marker.name), marker)
            self.assertEqual(capture.new_path(folder, marker.name).suffix, ".mp4")
            launch.assert_not_called()

    def test_preview_only_does_not_start_game(self):
        m = dict(candidates=[clutch()])
        with tempfile.TemporaryDirectory() as d, patch.object(cli, "analyze_match", return_value=m), \
                patch.object(capture, "_run") as launch:
            cli.main(["test.dem", "--player", "p", "--out", d, "--plan-only"])
            self.assertTrue((Path(d)/"候选分析.json").is_file())
            self.assertFalse((Path(d)/"recordings").exists())
            launch.assert_not_called()

    def test_review_script_handles_demo_names(self):
        tl = timeline(clutch())
        tl["chapters"][0]["player"] = "</script>测试"
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            review.write_page(path, {"timeline": tl})
            raw = (path/"index.html").read_text(encoding="utf8")
            self.assertNotIn("</script>测试", raw)
            self.assertIn(r"\u003c/script>测试", raw)

    def test_replays_need_matching_cut_and_explicit_approval(self):
        entry = item(clutch())
        tl = clock.build_timeline([entry])
        with tempfile.TemporaryDirectory() as d, patch.object(review, "reverse_take") as reverse:
            root = Path(d)
            path = root/"video.mp4"
            path.write_bytes(b"first")
            reverse.return_value = dict(entry[-1], beauty=str(path))
            def visit(approved):
                return review.prepare_replays(root, [entry], tl, ["m1r01_k3"], approved)[0]
            row = visit([])
            self.assertEqual(row["status"], "review")
            self.assertLess(row["reverse_end"], all_events(tl, "kill")[-1]["frame"]-2)
            self.assertEqual(visit([row["token"]])["status"], "approved")
            path.write_bytes(b"re-recorded")
            self.assertEqual(visit([row["token"]])["status"], "review")
            reverse.return_value["metrics"]["person"][:] = 0
            self.assertEqual(visit([row["token"]])["status"], "reject")

    def test_reuse_does_not_launch_when_source_missing(self):
        with tempfile.TemporaryDirectory() as d, patch.object(capture, "_run") as launch:
            with self.assertRaises(FileNotFoundError):
                capture.main_take(Path(d), "m1r01", {}, clutch(), reuse_only=True)
            launch.assert_not_called()

    def test_director_avoids_ambiguous_names_and_shots(self):
        r = dict(round=1, freeze_end_tick=20, end_tick=500, window_end_tick=800)
        core = dict(players=[dict(name="甲", raw_name=" 甲", steamid="p")],
                    parse_record=dict(key=dict(demo_sha256="hash")), match=dict(map_name="de_test"),
                    rounds=[r], deaths=[event(320, "b1"), event(410, "b2")])
        with patch("demo_core.load_core", return_value=core):
            p = hlae_cam.plan_pov("test.dem", "p", 1)
            self.assertEqual(len(p["kills"]), 2)
            self.assertEqual([s["kind"] for s in p["shots"]], ["pov"])
            js = hlae_cam.build_director_js(p, "C:/sample", fps=60, clean_hud=True)
            self.assertNotIn("nm.includes(", js)
            self.assertIn("beauty capture beforeUi", js)
            self.assertIn("FOV_PUNCH_ENABLED = false", js)
            core["players"].append(dict(name="甲", raw_name="甲", steamid="q"))
            with self.assertRaisesRegex(ValueError, "重名"):
                hlae_cam.plan_pov("test.dem", "p", 1)


if __name__ == "__main__":
    unittest.main()
