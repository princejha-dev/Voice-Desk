"""
Phase 1 Deterministic RAG Retrieval, Isolation, and Chunking Regression Evals.

Runs offline in CI with zero OpenAI/Supabase network calls by testing the real
`runtime.tools.rag.knowledge_search` orchestration (both RPC and Python cosine fallback)
and `apps.api.app.workers.ingestion_worker._chunk_text` against golden datasets.
"""
from __future__ import annotations

import importlib.util
import json
import math
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from runtime.engine.context import SessionContext
from runtime.tools import rag as rag_module
from tests.evals._async_helper import run_sync

ROOT_DIR = Path(__file__).resolve().parents[2]
DATASET_PATH = Path(__file__).resolve().parent / "datasets" / "rag_golden.json"
SCORERS_PATH = ROOT_DIR / "packages" / "eval-framework" / "scorers.py"


def _load_scorers():
    spec = importlib.util.spec_from_file_location("eval_scorers", SCORERS_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


scorers = _load_scorers()


# Deterministic semantic concept projector (no API calls required)
_CONCEPT_CLUSTERS = [
    {"pro", "starter", "plan", "plans", "cost", "costs", "pricing", "99", "29", "seats"},
    {"enterprise", "soc2", "sla", "guarantees", "dedicated", "499"},
    {"refund", "refunds", "money", "back", "cancel", "cancelled", "cancellation", "30", "days", "month", "billing"},
    {"employees", "employee", "paid", "time", "off", "leave", "holidays", "pto"},
    {"legacy", "lifetime", "promotion", "deprecated", "forever"},
    {"globex", "globex99", "wholesale", "secret", "discount"},
    {"weather", "forecast", "tokyo", "tomorrow"},
]


def _deterministic_embed(text: str) -> list[float]:
    tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
    vec = [0.0] * len(_CONCEPT_CLUSTERS)
    for idx, cluster in enumerate(_CONCEPT_CLUSTERS):
        overlap = len(tokens & cluster)
        if overlap:
            vec[idx] = float(overlap)
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        return [0.0] * (len(_CONCEPT_CLUSTERS) - 1) + [1.0]
    return [v / norm for v in vec]


class _FakeQueryBuilder:
    def __init__(self, table_name: str, db: "_FakeSupabaseClient"):
        self.table_name = table_name
        self.db = db
        self.filters: list[tuple[str, str, object]] = []

    def select(self, _cols: str):
        return self

    def eq(self, col: str, val: object):
        self.filters.append(("eq", col, val))
        return self

    def in_(self, col: str, vals: list[object]):
        self.filters.append(("in", col, set(vals)))
        return self

    def execute(self):
        rows = list(self.db.tables.get(self.table_name, []))
        for op, col, val in self.filters:
            if op == "eq":
                rows = [r for r in rows if r.get(col) == val]
            elif op == "in":
                rows = [r for r in rows if r.get(col) in val]
        return SimpleNamespace(data=rows)


class _FakeRpcCall:
    def __init__(self, rows: list[dict]):
        self._rows = rows

    def execute(self):
        return SimpleNamespace(data=self._rows)


class _FakeSupabaseClient:
    def __init__(self, dataset: dict, rpc_enabled: bool = True):
        self.rpc_enabled = rpc_enabled
        self.tables: dict[str, list[dict]] = {
            "knowledge_documents": [],
            "agent_knowledge_documents": [],
            "knowledge_chunks": [],
        }
        for doc in dataset["documents"]:
            self.tables["knowledge_documents"].append({
                "id": doc["id"],
                "tenant_id": doc["tenant_id"],
                "agent_id": doc["agent_id"],
                "status": doc["status"],
                "title": doc["title"],
            })
            for agent_id in doc["assigned_agents"]:
                self.tables["agent_knowledge_documents"].append({
                    "tenant_id": doc["tenant_id"],
                    "agent_id": agent_id,
                    "document_id": doc["id"],
                })
            for chunk in doc["chunks"]:
                self.tables["knowledge_chunks"].append({
                    "id": chunk["id"],
                    "tenant_id": doc["tenant_id"],
                    "document_id": doc["id"],
                    "agent_id": doc["agent_id"],
                    "chunk_index": chunk["chunk_index"],
                    "content": chunk["content"],
                    "embedding": _deterministic_embed(chunk["content"]),
                    "metadata": {"title": doc["title"]},
                })

    def table(self, name: str):
        return _FakeQueryBuilder(name, self)

    def rpc(self, fn_name: str, params: dict):
        if not self.rpc_enabled:
            return _FakeRpcCall([])
        assert fn_name == "search_knowledge"
        tenant_id = params["p_tenant_id"]
        agent_id = params["p_agent_id"]
        query_emb = params["p_query_embedding"]
        top_k = params["p_match_count"]
        threshold = params["p_match_threshold"]

        assigned_ids = {
            r["document_id"]
            for r in self.tables["agent_knowledge_documents"]
            if r["tenant_id"] == tenant_id and r["agent_id"] == agent_id
        }
        active_doc_ids = {
            d["id"]
            for d in self.tables["knowledge_documents"]
            if d["tenant_id"] == tenant_id
            and d["status"] == "ready"
            and (d["agent_id"] == agent_id or d["id"] in assigned_ids)
        }

        scored = []
        for chunk in self.tables["knowledge_chunks"]:
            if chunk["tenant_id"] != tenant_id or chunk["document_id"] not in active_doc_ids:
                continue
            sim = rag_module._cosine_similarity(query_emb, chunk["embedding"])
            if sim >= threshold:
                scored.append({**chunk, "similarity": sim})

        scored.sort(key=lambda x: x["similarity"], reverse=True)
        return _FakeRpcCall(scored[:top_k])


class _FakeEmbeddingsAPI:
    async def create(self, model: str, input: str):
        return SimpleNamespace(data=[SimpleNamespace(embedding=_deterministic_embed(input))])


class _FakeOpenAIClient:
    def __init__(self):
        self.embeddings = _FakeEmbeddingsAPI()


class TestPhase1RagEvals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))

    def _run_rag_suite(self, rpc_enabled: bool):
        fake_db = _FakeSupabaseClient(self.dataset, rpc_enabled=rpc_enabled)
        fake_ai = _FakeOpenAIClient()
        chunk_to_doc = {
            c["id"]: c["document_id"]
            for c in fake_db.tables["knowledge_chunks"]
        }
        content_to_doc = {
            c["content"].strip(): c["document_id"]
            for c in fake_db.tables["knowledge_chunks"]
        }

        recall_scores: list[float] = []
        rr_scores: list[float] = []
        isolation_failures: list[str] = []

        async def _eval_all():
            with (
                patch.object(rag_module, "_get_supabase", return_value=fake_db),
                patch.object(rag_module, "_get_openai", return_value=fake_ai),
            ):
                for case in self.dataset["cases"]:
                    ctx = SessionContext(
                        tenant_id=case["tenant_id"],
                        agent_id=case["agent_id"],
                        version_id="ver-eval-1",
                        session_id=f"sess-{case['id']}",
                        agent_config={
                            "tools_config": {
                                "knowledge_search": {
                                    "match_threshold": 0.25,
                                    "max_chunks": 5,
                                }
                            }
                        },
                    )
                    output = await rag_module.knowledge_search(case["query"], ctx)

                    # Extract returned doc IDs in ranked order from formatted [i] chunks
                    retrieved_doc_ids: list[str] = []
                    for line in output.splitlines():
                        cleaned = re.sub(r"^\[\d+\]\s*", "", line).strip()
                        if cleaned in content_to_doc:
                            doc_id = content_to_doc[cleaned]
                            if doc_id not in retrieved_doc_ids:
                                retrieved_doc_ids.append(doc_id)

                    for forbidden in case["forbidden_keywords"]:
                        if forbidden.lower() in output.lower():
                            isolation_failures.append(
                                f"{case['id']} leaked forbidden term '{forbidden}': {output}"
                            )

                    if case["should_match"]:
                        recall_scores.append(
                            scorers.recall_at_k(case["expected_doc_ids"], retrieved_doc_ids, k=5)
                        )
                        rr_scores.append(
                            scorers.reciprocal_rank(case["expected_doc_ids"], retrieved_doc_ids)
                        )
                        for kw in case["expected_keywords"]:
                            self.assertIn(
                                kw.lower(),
                                output.lower(),
                                f"Case {case['id']} missing keyword '{kw}' (rpc={rpc_enabled})",
                            )
                    else:
                        if retrieved_doc_ids:
                            isolation_failures.append(
                                f"{case['id']} unexpectedly retrieved docs {retrieved_doc_ids}"
                            )

        run_sync(_eval_all())

        self.assertEqual(isolation_failures, [], f"Isolation failures (rpc={rpc_enabled}): {isolation_failures}")
        avg_recall = sum(recall_scores) / len(recall_scores)
        mrr = scorers.mean_reciprocal_rank(rr_scores)
        self.assertEqual(avg_recall, 1.0, f"Recall@5 regressed (rpc={rpc_enabled}): {avg_recall}")
        self.assertGreaterEqual(mrr, 0.9, f"MRR regressed (rpc={rpc_enabled}): {mrr}")
        self.assertTrue(chunk_to_doc)

    def test_rag_golden_suite_via_rpc(self):
        self._run_rag_suite(rpc_enabled=True)

    def test_rag_golden_suite_via_python_fallback(self):
        self._run_rag_suite(rpc_enabled=False)

    def test_chunking_invariants_for_markdown_knowledge(self):
        from apps.api.app.workers.ingestion_worker import _chunk_text

        sample_md = "\n\n".join(
            chunk["content"]
            for doc in self.dataset["documents"]
            if doc["tenant_id"] == "tenant-acme"
            for chunk in doc["chunks"]
        )
        # Repeat to verify multi-chunk overlap behavior
        long_doc = (sample_md + "\n\n") * 8
        chunks = _chunk_text(long_doc, chunk_chars=400, overlap_chars=60)
        self.assertGreater(len(chunks), 3)
        self.assertTrue(all(len(c.strip()) > 0 for c in chunks))
        # Ensure tail of chunk 0 overlaps head of chunk 1
        tail = chunks[0][-30:]
        self.assertIn(tail, chunks[1])


if __name__ == "__main__":
    unittest.main()
