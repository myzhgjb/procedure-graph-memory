"""procedure-graph-memory: 工具调用轨迹的过程图记忆与指针复用。

参考 YC Memorable（把 agent 的 tool-call trace 编码成轻量过程图，相似任务
用图搜索外推工作流并注入 50-100 token 指针）、cocoindex-io/cocomem 与
akitaonrails/ai-memory：不重复推理出计划，而是复用已验证的过程路径。

纯 Python 标准库实现，零第三方依赖。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

TERM_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")
STOPWORDS = {"的", "了", "在", "并", "和", "与", "a", "the", "to", "of", "for", "and"}
DYNAMIC_RE = re.compile(
    r"(sk-[A-Za-z0-9]+|\d+|[a-zA-Z0-9_.-]+\.[a-zA-Z0-9]+|[a-zA-Z0-9_.-]+/[a-zA-Z0-9_./-]+)"
)


def tokenize(text: str) -> List[str]:
    return [t for t in TERM_RE.findall(text.lower()) if t not in STOPWORDS]


def canonical_args(raw: str) -> str:
    """把路径、数字、密钥、目录名与带值参数归一化为占位符，提升复用率。"""
    s = DYNAMIC_RE.sub("{v}", raw.strip().lower())
    s = re.sub(r"(?<!\w)(tests|test|unit|src|docs)(?!\w)", "{v}", s)
    s = re.sub(r"-\w\s+\S+", "{v}", s)
    return re.sub(r"\s+", " ", s).strip()[:80] or "{empty}"


@dataclass
class TraceStep:
    tool: str
    args: str
    ok: bool = True
    ms: int = 0

    def signature(self) -> str:
        return f"{self.tool}({canonical_args(self.args)})"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Trace:
    task: str
    steps: List[TraceStep]
    success: bool
    tokens: int = 0
    created: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["steps"] = [s.to_dict() for s in self.steps]
        return data


@dataclass
class ProcedureNode:
    node_id: str
    tool: str
    args_sig: str
    occurrences: int = 0
    successes: int = 0

    @property
    def success_rate(self) -> float:
        return self.successes / max(self.occurrences, 1)

    def to_dict(self) -> Dict[str, Any]:
        return {**asdict(self), "success_rate": round(self.success_rate, 3)}


@dataclass
class ProcedureEdge:
    src: str
    dst: str
    count: int = 0
    successes: int = 0

    @property
    def weight(self) -> float:
        return self.successes / max(self.count, 1)

    def to_dict(self) -> Dict[str, Any]:
        return {**asdict(self), "weight": round(self.weight, 3)}


@dataclass
class Procedure:
    procedure_id: str
    path: List[str]
    tools: List[str]
    keywords: List[str]
    support: int
    successes: int
    avg_tokens: int
    tasks: List[str] = field(default_factory=list)

    @property
    def success_rate(self) -> float:
        return self.successes / max(self.support, 1)

    def pointer(self) -> str:
        """生成短指针（约 50-100 token），供注入 prompt 替代重新规划。"""
        chain = " -> ".join(self.tools)
        return (
            f"[procedure:{self.procedure_id} support={self.support} "
            f"ok={round(self.success_rate * 100)}%] {chain} "
            f"(节点 {','.join(self.path)})"
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            **asdict(self),
            "success_rate": round(self.success_rate, 3),
            "pointer": self.pointer(),
        }


class ProcedureGraph:
    """从多条执行轨迹中归纳带权过程图，并做图搜索复用。"""

    def __init__(self, min_support: int = 2):
        self.min_support = min_support
        self.nodes: Dict[str, ProcedureNode] = {}
        self.edges: Dict[Tuple[str, str], ProcedureEdge] = {}
        self.traces: List[Trace] = []
        self.procedures: Dict[str, Procedure] = {}
        self.feedback_count = 0

    def _upsert_node(self, sig: str, ok: bool) -> None:
        node = self.nodes.get(sig)
        if node is None:
            tool = sig.split("(", 1)[0]
            args_sig = sig[len(tool):].strip("()")
            node = ProcedureNode(sig, tool, args_sig)
            self.nodes[sig] = node
        node.occurrences += 1
        node.successes += int(ok)

    def _upsert_edge(self, src: str, dst: str, ok: bool) -> None:
        key = (src, dst)
        edge = self.edges.get(key)
        if edge is None:
            edge = ProcedureEdge(src, dst)
            self.edges[key] = edge
        edge.count += 1
        edge.successes += int(ok)

    def record_trace(self, trace: Trace) -> None:
        """把一次完整工具调用轨迹并入过程图，并重新归纳高频过程。"""
        if not trace.steps:
            return
        self.traces.append(trace)
        sigs = [s.signature() for s in trace.steps]
        for sig, step in zip(sigs, trace.steps):
            self._upsert_node(sig, step.ok and trace.success)
        for a, b, step in zip(sigs, sigs[1:], trace.steps[1:]):
            self._upsert_edge(a, b, step.ok and trace.success)
        self._rebuild_procedures()

    def _collect_paths(self) -> Dict[Tuple[str, ...], List[Trace]]:
        """按轨迹的前缀/连续子序列收集重复出现的过程片段。"""
        sequences: Dict[Tuple[str, ...], List[Trace]] = {}
        for trace in self.traces:
            sigs = [s.signature() for s in trace.steps]
            seen: set[Tuple[str, ...]] = set()
            for start in range(len(sigs)):
                for end in range(start + 2, min(len(sigs), start + 6) + 1):
                    seq = tuple(sigs[start:end])
                    if seq not in seen:
                        seen.add(seq)
                    sequences.setdefault(seq, []).append(trace)
        return {seq: ts for seq, ts in sequences.items() if len(ts) >= self.min_support}

    def _rebuild_procedures(self) -> None:
        self.procedures.clear()
        frequent = self._collect_paths()
        longer = list(frequent.keys())
        for seq, traces in frequent.items():
            # 去掉被更长高频路径完全覆盖的短路径
            if any(
                len(other) > len(seq)
                and any(other[i:i + len(seq)] == seq for i in range(len(other) - len(seq) + 1))
                for other in longer
            ):
                continue
            digest = hashlib.sha256("\x1f".join(seq).encode("utf-8")).hexdigest()[:8]
            pid = "proc-" + digest
            keywords = sorted(set().union(*(set(tokenize(t.task)) for t in traces)))
            avg_tokens = int(sum(t.tokens for t in traces) / len(traces))
            self.procedures[pid] = Procedure(
                procedure_id=pid,
                path=list(seq),
                tools=[self.nodes[s].tool for s in seq],
                keywords=keywords,
                support=len(traces),
                successes=sum(1 for t in traces if t.success),
                avg_tokens=avg_tokens,
                tasks=[t.task for t in traces],
            )

    def search(self, query: str, k: int = 3, beam: int = 5) -> List[Tuple[Procedure, float]]:
        """图搜索：按任务词命中、路径支持度、成功率与边权综合排序。"""
        terms = set(tokenize(query))
        ranked: List[Tuple[Procedure, float]] = []
        for proc in self.procedures.values():
            overlap = terms.intersection(proc.keywords)
            if not overlap:
                continue
            coverage = len(overlap) / max(len(terms), 1)
            edge_weights = [
                self.edges.get((a, b), ProcedureEdge(a, b)).weight
                for a, b in zip(proc.path, proc.path[1:])
            ]
            edge_score = sum(edge_weights) / max(len(edge_weights), 1)
            score = coverage * 1.5 + proc.success_rate * 0.8 + min(proc.support, 6) * 0.12 + edge_score * 0.4
            ranked.append((proc, score))
        ranked.sort(key=lambda x: -x[1])
        return ranked[:k]

    def extrapolate(self, query: str, max_steps: int = 6) -> List[str]:
        """从命中过程出发，在图上游走外推一条更适合当前任务的工具链。"""
        hits = self.search(query, k=2)
        if not hits:
            return []
        seed = hits[0][0].path
        chain = list(seed)
        while len(chain) < max_steps:
            candidates = [(e, e.weight) for e in self.edges.values() if e.src == chain[-1]]
            if not candidates:
                break
            best = max(candidates, key=lambda x: x[1])
            if best[0].dst in chain:
                break
            chain.append(best[0].dst)
        return [self.nodes[s].tool for s in chain]

    def inject(self, query: str, full_plan_tokens: int = 320) -> Dict[str, Any]:
        """生成可注入 prompt 的指针与节省估计。"""
        hits = self.search(query, k=1)
        if not hits:
            return {"hit": False, "pointer": "", "saved_tokens": 0}
        proc, score = hits[0]
        pointer = proc.pointer()
        pointer_tokens = max(int(len(pointer) / 3), 12)
        return {
            "hit": True,
            "procedure_id": proc.procedure_id,
            "score": round(score, 3),
            "pointer": pointer,
            "pointer_tokens": pointer_tokens,
            "full_plan_tokens": full_plan_tokens,
            "saved_tokens": max(full_plan_tokens - pointer_tokens, 0),
            "extrapolated": self.extrapolate(query),
        }

    def feedback(self, procedure_id: str, success: bool) -> None:
        """对复用结果做反馈，降低失败过程及其边的权重。"""
        proc = self.procedures.get(procedure_id)
        if proc is None:
            raise KeyError(f"过程不存在: {procedure_id}")
        self.feedback_count += 1
        delta = 1 if success else -2
        proc.successes = min(proc.support, max(0, proc.successes + delta))
        for a, b in zip(proc.path, proc.path[1:]):
            edge = self.edges.get((a, b))
            if edge:
                edge.successes = min(edge.count, max(0, edge.successes + delta))
        if not success:
            self.prune()

    def prune(self, min_rate: float = 0.4) -> List[str]:
        """清理成功率低于阈值的过程，避免把失效流程反复注入。"""
        removed = [pid for pid, p in self.procedures.items() if p.success_rate < min_rate]
        for pid in removed:
            del self.procedures[pid]
        return removed

    def stats(self) -> Dict[str, Any]:
        return {
            "traces": len(self.traces),
            "nodes": len(self.nodes),
            "edges": len(self.edges),
            "procedures": len(self.procedures),
            "feedback": self.feedback_count,
        }

    def save(self, path: Path) -> int:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "traces": [t.to_dict() for t in self.traces],
            "nodes": [n.to_dict() for n in self.nodes.values()],
            "edges": [e.to_dict() for e in self.edges.values()],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return len(self.traces)


def _steps(*pairs: Tuple[str, str, bool]) -> List[TraceStep]:
    return [TraceStep(tool, args, ok, 120) for tool, args, ok in pairs]


def build_demo_graph() -> ProcedureGraph:
    graph = ProcedureGraph(min_support=2)
    traces = [
        Trace(
            "发布前运行单元测试并检查依赖",
            _steps(("read_config", "config.yaml", True), ("run_tests", "tests", True), ("check_deps", "requirements.txt", True)),
            True, 380,
        ),
        Trace(
            "部署前跑单元测试与依赖校验",
            _steps(("read_config", "config.prod.yaml", True), ("run_tests", "tests/unit", True), ("check_deps", "pyproject.toml", True)),
            True, 360,
        ),
        Trace(
            "排查线上接口超时日志",
            _steps(("fetch_logs", "api.log", True), ("grep_error", "timeout", True), ("run_tests", "repro.py", True)),
            True, 520,
        ),
        Trace(
            "安装依赖后验证构建",
            _steps(("check_deps", "requirements.txt", True), ("install_deps", "-r requirements.txt", True), ("run_tests", "tests", True)),
            True, 410,
        ),
        Trace(
            "安装依赖后验证构建（重试）",
            _steps(("check_deps", "pyproject.toml", True), ("install_deps", "-e .", True), ("run_tests", "tests", True)),
            True, 400,
        ),
    ]
    for trace in traces:
        graph.record_trace(trace)
    return graph


def demo() -> None:
    graph = build_demo_graph()
    print("=== 过程图记忆 · 真实运行 ===")
    print("图统计:", json.dumps(graph.stats(), ensure_ascii=False))
    query = "发布前跑单元测试并检查依赖"
    result = graph.inject(query, full_plan_tokens=320)
    print("任务:", query)
    print("指针注入:", json.dumps(result, ensure_ascii=False))
    print("全部候选过程:")
    for proc, score in graph.search(query):
        print(f"  {proc.procedure_id} score={score:.2f} support={proc.support} {proc.pointer()}")
    print("图外推工具链:", graph.extrapolate(query))
    target = result["procedure_id"]
    graph.feedback(target, False)
    print("负反馈后统计:", json.dumps(graph.stats(), ensure_ascii=False))
    print("负反馈后注入命中:", graph.inject(query)["hit"])


def main() -> None:
    parser = argparse.ArgumentParser(description="过程图记忆演示")
    parser.add_argument("--save", default="", help="可选：导出过程图 JSON 路径")
    args = parser.parse_args()
    demo()
    if args.save:
        count = build_demo_graph().save(Path(args.save))
        print("过程图导出:", args.save, "轨迹数:", count)


if __name__ == "__main__":
    main()
