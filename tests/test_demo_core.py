"""公共解析回归测试。在临时目录中构造数据，不读取真实比赛。"""
import concurrent.futures
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import importlib.util
if not importlib.util.find_spec("demoparser2") or not importlib.util.find_spec("pandas"):
    raise unittest.SkipTest("需要安装 demoparser2 与 pandas")

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import demo_core as core
from demo import parse_demo


class ExampleParser:
    def __init__(self, path):
        self.path = path

    def parse_header(self):
        return {"map_name": "example"}

    def parse_player_info(self):
        return pd.DataFrame([{"name": "A", "steamid": 76561198000000001},
                             {"name": "B", "steamid": 76561198000000002}])

    def parse_event(self, name, **kwargs):
        if name == "round_freeze_end":
            return pd.DataFrame([{"tick": 10, "is_warmup_period": True},
                                 {"tick": 50, "total_rounds_played": 0},
                                 {"tick": 100, "total_rounds_played": 0},
                                 {"tick": 150, "total_rounds_played": 1},
                                 {"tick": 200, "total_rounds_played": 1}])
        if name == "round_end":
            return pd.DataFrame([{"tick": t, "winner": "CT"} for t in (40, 90, 120, 230)])
        if name == "player_death":
            rows = [{"tick": t, "attacker_steamid": "76561198000000001", "attacker_name": "A",
                     "user_steamid": "76561198000000002", "user_name": "B",
                     "attacker_team_num": 2, "user_team_num": 3, "weapon": "example"}
                    for t in [25, 75, 115, 115, 128, 175, 211]]
            rows[3].update(user_steamid="76561198000000003", user_name="C", assister_steamid="76561198000000004")
            rows[6].update(attacker_name=None, attacker_steamid=None)
            return pd.DataFrame(rows)
        data = {"round_start": [1, 45, 95, 145, 195],
                "round_announce_match_start": [50, 100], "buytime_ended": [110]}
        return pd.DataFrame({"tick": data[name]})


class SharedDemoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = self.root / "cache"
        self.demo = self.root / "a.dem"
        self.demo.write_bytes(b"match")
        self.parser = self.enterContext(patch.object(core, "DemoParser", side_effect=ExampleParser))

    def load(self):
        return core.load_core(self.demo, self.cache)

    def test_rename_reuses_data_and_registers_source(self):
        a = self.load()
        other = self.root / "b.dem"
        other.write_bytes(self.demo.read_bytes())
        b = core.load_core(other, self.cache)
        self.assertEqual(a["parse_record"]["parse_id"], b["parse_record"]["parse_id"])
        self.assertNotEqual(a["parse_record"]["source_id"], b["parse_record"]["source_id"])
        self.assertEqual(len(list(self.cache.rglob("source-*.json"))), 2)
        self.demo.write_bytes(b"different")
        self.assertNotEqual(self.load()["parse_record"]["parse_id"], a["parse_record"]["parse_id"])
        self.assertEqual(self.parser.call_count, 2)

    def test_parallel_calls_only_extract_once(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda n: self.load(), range(5)))
        self.assertEqual(self.parser.call_count, 1)
        self.assertEqual(sum(r["parse_record"]["cache_hit"] for r in results), 4)
        self.assertEqual(len({r["parse_record"]["parse_id"] for r in results}), 1)

    def test_versions_parameters_and_previous_cache(self):
        first = self.load()["parse_record"]
        for field in ("PROTOCOL", "PARSER", "PARAM_VERSION"):
            with patch.object(core, field, "other"):
                self.assertFalse(self.load()["parse_record"]["cache_hit"])
        with patch.dict(core.PARAMS, last_round_tail_sec=3):
            self.assertFalse(self.load()["parse_record"]["cache_hit"])
        self.assertEqual(len(list(self.cache.rglob("core.json"))), 5)
        self.assertEqual(self.load()["parse_record"]["parse_id"], first["parse_id"])

    def test_partial_corrupt_or_failed_results_are_not_hits(self):
        self.load()
        path = next(self.cache.rglob("core.json"))
        path.write_bytes(b'{"record":')
        self.assertFalse(self.load()["parse_record"]["cache_hit"])
        for key in ("data", "record"):
            item = json.loads(path.read_bytes())
            if key == "data":
                item["data"]["deaths"].pop()
            else:
                item["record"]["status"] = "error"
            path.write_text(json.dumps(item), encoding="utf-8")
            self.assertFalse(self.load()["parse_record"]["cache_hit"])
        self.assertTrue(self.load()["parse_record"]["cache_hit"])

    def test_error_can_retry_without_changing_source(self):
        with patch.object(core, "_extract", side_effect=ValueError("incomplete")):
            with self.assertRaises(ValueError):
                self.load()
        self.assertFalse(list(self.cache.rglob("core.json")))
        self.assertEqual(len(list(self.cache.rglob("error-*.json"))), 1)
        self.assertFalse(self.load()["parse_record"]["cache_hit"])
        self.assertEqual(self.demo.read_bytes(), b"match")

    def test_warmup_restart_aborted_round_and_same_tick(self):
        data = self.load()
        self.assertEqual([r["reason"] for r in data["excluded"]], ["warmup", "before_restart", "unfinished"])
        self.assertEqual([(r["round"], r["start_tick"]) for r in data["rounds"]], [(1, 95), (2, 195)])
        self.assertEqual([(e["round"], e["tick"], e["seq"]) for e in data["deaths"]],
                         [(1, 115, 0), (1, 115, 1), (1, 128, 0), (2, 211, 0)])
        self.assertEqual(data["deaths"][1]["assister_steamid"], "76561198000000004")
        self.assertEqual(data["deaths"][-1]["attacker_steamid"], "")
        self.assertEqual(data["players"][0]["steamid"], "76561198000000001")

    def test_overtime_no_announcement_and_incomplete_match(self):
        rounds, _ = core._rounds([{"tick": i} for i in range(1, 52, 2)],
                                 [{"tick": i, "winner": "T"} for i in range(2, 53, 2)], [], [], [])
        self.assertFalse(rounds[23]["overtime"])
        self.assertTrue(rounds[24]["overtime"])
        with self.assertRaises(ValueError):
            core._rounds([{"tick": 1}], [], [], [], [])

    def test_ambiguous_or_missing_ids(self):
        players = core._players([{"name": "a", "steamid": sid} for sid in (1, 2, 0, None)], [])
        self.assertEqual(len(players), 4)
        with self.assertRaises(ValueError):
            core.resolve_player(players, "a")
        with self.assertRaises(ValueError):
            core.resolve_player(players[-1:], "a")
        self.assertEqual(core.resolve_player(players, "2")["steamid"], "2")

    def test_cli_reuses_core_and_keeps_anchor_out_of_cache(self):
        first = self.load()["parse_record"]
        for anchor in ("1", "5"):
            target = self.root / "output.json"
            code = parse_demo.main([str(self.demo), "--player", "A", "--cache-dir", str(self.cache),
                                    "--anchor", "115:" + anchor, "-o", str(target)])
            self.assertEqual(code, 0)
            result = json.loads(target.read_bytes())
            self.assertEqual(result["parse_record"]["parse_id"], first["parse_id"])
            self.assertEqual(len(result["kills"]), 3)
            self.assertEqual(result["kills"][0]["video_sec"], float(anchor))
        self.assertEqual(self.parser.call_count, 1)

    def test_missing_optional_events_do_not_crash(self):
        class MinimalParser(ExampleParser):
            def parse_event(self, name, **kwargs):
                if name in ("round_announce_match_start", "buytime_ended"):
                    raise AttributeError("'list' object has no attribute 'columns'")
                if name in ("round_start", "player_death"):
                    return []
                return super().parse_event(name, **kwargs)

        with patch.object(core, "DemoParser", side_effect=MinimalParser):
            data = self.load()
        self.assertEqual(len(data["rounds"]), 3)
        self.assertEqual(data["deaths"], [])
        self.assertEqual(data["rounds"][0]["start_tick"], None)


if __name__ == "__main__":
    unittest.main()
