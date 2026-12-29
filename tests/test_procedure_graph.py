import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from procedure_graph import (
    ProcedureGraph,
    Trace,
    TraceStep,
    build_demo_graph,
    canonical_args,
    tokenize,
)


class TestProcedureGraph(unittest.TestCase):
    def setUp(self):
        self.graph = build_demo_graph()

    def test_tokenize_chinese(self):
        terms = tokenize("发布前运行单元测试")
        self.assertIn("发", terms)
        self.assertIn("布", terms)
        self.assertIn("测", terms)
        self.assertIn("试", terms)

    def test_canonical_args(self):
        self.assertEqual(canonical_args("tests/unit/test_a.py"), "{v}")
        self.assertEqual(canonical_args("-r requirements.txt"), "{v}")
        self.assertEqual(canonical_args("seq=12345"), "seq={v}")

    def test_graph_stats(self):
        stats = self.graph.stats()
        self.assertEqual(stats["traces"], 5)
        self.assertGreaterEqual(stats["procedures"], 2)
        self.assertEqual(stats["feedback"], 0)

    def test_repeated_procedure_mined(self):
        query = "发布前运行单元测试并检查依赖"
        hits = self.graph.search(query)
        self.assertTrue(hits)
        proc, score = hits[0]
        self.assertEqual(proc.support, 2)
        self.assertEqual(proc.tools, ["read_config", "run_tests", "check_deps"])
        self.assertGreater(score, 1.0)

    def test_pointer_short(self):
        query = "部署前跑单元测试"
        result = self.graph.inject(query, full_plan_tokens=320)
        self.assertTrue(result["hit"])
        self.assertLess(result["pointer_tokens"], 80)
        self.assertGreater(result["saved_tokens"], 200)
        self.assertIn("[procedure:", result["pointer"])

    def test_no_match_inject(self):
        result = self.graph.inject("完全不相关的量子计算任务")
        self.assertFalse(result["hit"])
        self.assertEqual(result["saved_tokens"], 0)

    def test_extrapolate_extends_chain(self):
        chain = self.graph.extrapolate("发布前跑单元测试并检查依赖")
        self.assertGreaterEqual(len(chain), 3)
        self.assertEqual(chain[:3], ["read_config", "run_tests", "check_deps"])

    def test_feedback_prunes_bad_procedure(self):
        query = "发布前运行单元测试并检查依赖"
        pid = self.graph.inject(query)["procedure_id"]
        self.graph.feedback(pid, False)
        self.assertNotIn(pid, self.graph.procedures)
        self.assertEqual(self.graph.feedback_count, 1)

    def test_feedback_positive_keeps_procedure(self):
        query = "发布前运行单元测试并检查依赖"
        pid = self.graph.inject(query)["procedure_id"]
        self.graph.feedback(pid, True)
        self.assertEqual(self.graph.procedures[pid].success_rate, 1.0)

    def test_feedback_unknown_raises(self):
        with self.assertRaises(KeyError):
            self.graph.feedback("proc-missing", True)

    def test_prune(self):
        graph = ProcedureGraph(min_support=2)
        steps = [TraceStep("a", "1"), TraceStep("b", "2")]
        graph.record_trace(Trace("任务一", steps, True, 100))
        graph.record_trace(Trace("任务二", steps, False, 100))
        removed = graph.prune(min_rate=0.8)
        self.assertGreaterEqual(len(removed), 1)

    def test_empty_trace_ignored(self):
        graph = ProcedureGraph()
        graph.record_trace(Trace("空", [], True))
        self.assertEqual(graph.stats()["traces"], 0)

    def test_save_json(self):
        path = Path(__file__).resolve().parents[1] / ".work" / "graph.json"
        count = self.graph.save(path)
        self.assertEqual(count, 5)
        self.assertTrue(path.exists())
        path.unlink()

    def test_node_success_rate(self):
        node = next(iter(self.graph.nodes.values()))
        self.assertGreaterEqual(node.success_rate, 0.0)
        self.assertLessEqual(node.success_rate, 1.0)


if __name__ == "__main__":
    unittest.main()
