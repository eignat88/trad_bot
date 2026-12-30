"""Offline unit tests for the initial #363 one-shot probe."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

FILE = Path(__file__).resolve().parents[1] / "monitoring/operations/memory_probe.py"
SPEC = importlib.util.spec_from_file_location("memory_probe", FILE)
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)


class MemoryProbeTests(unittest.TestCase):
    def test_limit_states(self):
        for value in ("infinity", "max"):
            self.assertEqual(m.limit(value), {"kind": "unlimited", "bytes": None})
        self.assertEqual(m.limit("536870912"), {"kind": "finite", "bytes": 536870912})
        for value in (None, "[not set]", "bad", "-1", "9223372036854775808"):
            self.assertEqual(m.limit(value), {"kind": "unknown", "bytes": None})

    def test_parse_kib(self):
        self.assertEqual(m.kib_fields("VmRSS: 512 kB\nRssAnon: nope\n",
                                      ("VmRSS", "RssAnon")),
                         {"VmRSS": 524288, "RssAnon": None})

    def test_events(self):
        self.assertEqual(m.events("oom 4\noom_kill 2\n"),
                         {"oom": 4, "oom_kill": 2, "oom_group_kill": None})

    def test_missing_is_unknown(self):
        r = m.sample_unit("test.service", show_fn=lambda _: {})
        self.assertEqual(r["sample_status"], "unknown_or_changed")
        self.assertIsNone(r["memory_current_bytes"])
        self.assertIsNone(r["cgroup_memory_events"]["oom_kill"])

    def test_pid_change(self):
        samples = iter([{"MainPID": "1", "ActiveState": "active", "MemoryCurrent": "33"},
                        {"MainPID": "2", "ActiveState": "active", "MemoryCurrent": "34"}])
        r = m.sample_unit("test.service", show_fn=lambda _: next(samples), read_fn=lambda _: "")
        self.assertIsNone(r["main_pid"])
        self.assertIsNone(r["memory_current_bytes"])

    def test_stable_sample(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cg = root / "system.slice/test.service"
            cg.mkdir(parents=True)
            (cg / "memory.events").write_text("oom 3\noom_kill 1\n")
            p = {"MainPID": "17", "ActiveState": "active", "MemoryCurrent": "120",
                 "MemoryMax": "256", "EffectiveMemoryMax": "200",
                 "ControlGroup": "/system.slice/test.service",
                 "ActiveEnterTimestampMonotonic": "123", "NRestarts": "1"}
            r = m.sample_unit("test.service", show_fn=lambda _: p,
                              read_fn=lambda path: m.read_text(path) if path.name == "memory.events"
                              else "VmRSS: 11 kB\nRssAnon: 10 kB\n", cgroup_root=root)
            self.assertEqual(r["memory_current_bytes"], 120)
            self.assertEqual(r["effective_memory_max"]["bytes"], 200)
            self.assertEqual(r["rss_anon_bytes"], 10240)
            self.assertEqual(r["cgroup_memory_events"]["oom_kill"], 1)
            self.assertIsNotNone(r["cgroup_inode"])

    def test_cgroup_path_escape(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(m.cgroup_path(Path(d), "/../../etc"))
            self.assertIsNone(m.cgroup_path(Path(d), "/"))

    def test_entry_quality_in_scope(self):
        self.assertIn("trad-bot-me-entry-quality-prospective-oos.service", m.UNITS)


if __name__ == "__main__":
    unittest.main()
