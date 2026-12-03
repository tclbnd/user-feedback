"""Unit tests for the cdcsync Gear-CDC chunker and sync planner.

Covers:
- the deterministic SHA-256-derived Gear table,
- strict config validation (bool/float/range/mask),
- the exact UTF-8 byte-stream Gear CDC cutting contract and partition
  invariants,
- CDC locality after a mid-document insertion (strict fixture + synthetic),
- global fingerprint reference counting, cross-document / intra-document
  dedup, and zero-ref-only deletion protection,
- added / modified / unchanged / deleted classification and metrics,
- the strict_sync.json golden plan and the CLI entry point.
"""
import hashlib
import json
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

from cdcsync import (
    CDCSyncError,
    GEAR_TABLE,
    build_snapshot,
    chunk_bytes,
    chunk_text,
    evaluate_case,
    plan_sync,
    validate_chunk_config,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


BASIC_CASE = load_fixture("basic_sync.json")
STRICT_CASE = load_fixture("strict_sync.json")


def spec_boundaries(data, min_size, max_size, mask_bits):
    """Independent transcription of the README CDC cut rule (test oracle)."""
    mask = (1 << mask_bits) - 1
    n = len(data)
    boundaries = []
    start = 0
    while start < n:
        if n - start <= min_size:
            end = n
        else:
            limit = min(start + max_size, n)
            fp = 0
            end = limit
            for pos in range(start, limit):
                fp = ((fp << 1) + GEAR_TABLE[data[pos]]) & 0xFFFFFFFF
                if (pos - start + 1) >= min_size and (fp & mask) == 0:
                    end = pos + 1
                    break
        boundaries.append((start, end))
        start = end
    return boundaries


def block_doc(label, count=1):
    """Build a document from ``count`` deterministic 64-byte blocks.

    With min_size == max_size == 64 the CDC rule emits exactly 64-byte
    blocks (plus a possible tail), so identical block strings imply
    identical chunk fingerprints regardless of CDC mask luck.
    """
    block = (label * 64)[:64]
    return block * count


class BasicCDCSyncTest(unittest.TestCase):
    def test_basic_chunk_and_snapshot(self):
        report = evaluate_case(BASIC_CASE)
        self.assertTrue(report["valid"], report.get("error"))
        ch = report["results"][0]
        # The 32-byte intro is below min_size=64 -> a single tail chunk.
        self.assertEqual(ch["chunk_count"], 1)
        self.assertEqual(ch["chunks"][0]["size"], 32)
        snap = report["results"][1]
        self.assertEqual(snap["document_count"], 2)

    def test_basic_sync_plan(self):
        report = evaluate_case(BASIC_CASE)
        self.assertTrue(report["valid"], report.get("error"))
        sync = report["results"][2]
        self.assertEqual(sync["written_doc_ids"], ["doc2"])
        self.assertEqual(len(sync["chunks_to_embed"]), 1)
        self.assertEqual(sync["chunks_to_delete"], [])
        # Both basic documents are 32 bytes -> one chunk each; doc1 reused.
        self.assertEqual(sync["next_total_bytes"], 64)
        self.assertEqual(sync["reused_bytes"], 32)
        self.assertEqual(sync["byte_reuse_ratio"], 0.5)
        self.assertEqual(sync["embed_savings_ratio"], 0.5)
        embed = sync["chunks_to_embed"][0]
        self.assertEqual(embed["size"], 32)
        self.assertEqual(embed["ref_count"], 1)
        self.assertEqual(embed["doc_ids"], ["doc2"])


class GearTableSpecTest(unittest.TestCase):
    def test_table_is_exact_sha256_derived_tuple(self):
        expected = tuple(
            int.from_bytes(
                hashlib.sha256(f"cdcsync-gear-v1:{b}".encode("ascii")).digest()[:4],
                "big",
            )
            for b in range(256)
        )
        self.assertIsInstance(GEAR_TABLE, tuple)
        self.assertEqual(len(GEAR_TABLE), 256)
        self.assertEqual(GEAR_TABLE, expected)
        for value in GEAR_TABLE:
            self.assertIsInstance(value, int)
            self.assertNotIsInstance(value, bool)
            self.assertGreaterEqual(value, 0)
            self.assertLessEqual(value, 0xFFFFFFFF)

    def test_known_literals_lock_determinism(self):
        # Values pinned from the documented derivation; any drift in the
        # derivation salt/encoding changes these and breaks reproducibility.
        self.assertEqual(GEAR_TABLE[0], 2459057583)
        self.assertEqual(GEAR_TABLE[1], 1942467140)
        self.assertEqual(GEAR_TABLE[65], 4039403094)
        self.assertEqual(GEAR_TABLE[255], 3805682254)
        self.assertEqual(len(set(GEAR_TABLE)), 256)


class ConfigValidationTest(unittest.TestCase):
    def test_defaults_are_valid(self):
        self.assertEqual(validate_chunk_config(), (64, 512, 7))

    def test_boundary_values_accepted(self):
        self.assertEqual(validate_chunk_config(1, 1, 1), (1, 1, 1))
        self.assertEqual(validate_chunk_config(1, 512, 31), (1, 512, 31))
        self.assertEqual(validate_chunk_config(100, 100, 31), (100, 100, 31))

    def test_booleans_and_floats_rejected(self):
        bad_values = [True, False, 1.0, 64.0, 7.0, "64", None, [64]]
        for field_index, kwargs in enumerate(
            (
                {"min_size": True},
                {"max_size": False},
                {"mask_bits": True},
                {"min_size": 64.0},
                {"max_size": 512.0},
                {"mask_bits": 7.0},
                {"min_size": "64"},
                {"mask_bits": None},
            )
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(CDCSyncError):
                    validate_chunk_config(**kwargs)
                with self.assertRaises(CDCSyncError):
                    chunk_bytes(b"abc", **kwargs)
                with self.assertRaises(CDCSyncError):
                    chunk_text("abc", **kwargs)
        # Every non-int scalar in every field is rejected.
        for bad in bad_values:
            with self.assertRaises(CDCSyncError):
                validate_chunk_config(bad, 512, 7)
            with self.assertRaises(CDCSyncError):
                validate_chunk_config(64, bad, 7)
            with self.assertRaises(CDCSyncError):
                validate_chunk_config(64, 512, bad)

    def test_range_constraints_rejected(self):
        invalid_configs = [
            (0, 512, 7),    # min_size must be > 0
            (-1, 512, 7),   # negative min
            (64, 0, 7),     # max_size must be > 0
            (128, 64, 7),   # min > max
            (64, 512, 0),   # mask_bits >= 1
            (64, 512, 32),  # mask_bits <= 31
            (64, 512, -1),
        ]
        for cfg in invalid_configs:
            with self.subTest(cfg=cfg):
                with self.assertRaises(CDCSyncError):
                    validate_chunk_config(*cfg)

    def test_invalid_config_reported_by_evaluate_case(self):
        case = {
            "name": "bad-config",
            "operations": [{"op": "chunk", "content": "x",
                            "config": {"mask_bits": 0}}],
        }
        report = evaluate_case(case)
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])
        self.assertIn("mask_bits", report["error"])

    def test_config_must_be_object(self):
        report = evaluate_case({
            "operations": [{"op": "snapshot", "documents": [], "config": [1, 2]}]
        })
        self.assertFalse(report["valid"])
        self.assertIn("config", report["error"])


class ChunkBytesContractTest(unittest.TestCase):
    def test_empty_inputs(self):
        self.assertEqual(chunk_bytes(b""), [])
        self.assertEqual(chunk_text(""), [])

    def test_result_shape_and_indices(self):
        chunks = chunk_bytes(b"x" * 200, 32, 96, 5)
        self.assertTrue(chunks)
        for i, chunk in enumerate(chunks):
            self.assertEqual(set(chunk.keys()), {"index", "offset", "size", "hash"})
            self.assertEqual(chunk["index"], i)
            self.assertIsInstance(chunk["size"], int)
            self.assertGreater(chunk["size"], 0)
            self.assertEqual(len(chunk["hash"]), 64)
            self.assertRegex(chunk["hash"], r"^[0-9a-f]{64}$")

    def test_partition_contiguity_hashes_and_bounds(self):
        corpora = [
            b"",
            b"a",
            b"a" * 1000,
            bytes(range(256)) * 8,
            ("知识库增量同步" * 40).encode("utf-8"),
            ("The quick brown fox jumps over the lazy dog. " * 12).encode(),
            ("混合 mixed 中文 12345 \n\t\r " * 30).encode("utf-8"),
        ]
        configs = [
            (64, 512, 7),
            (16, 64, 4),
            (1, 1, 1),
            (32, 32, 9),
            (64, 384, 7),
            (5, 20, 31),
        ]
        for data in corpora:
            for cfg in configs:
                with self.subTest(n=len(data), cfg=cfg):
                    chunks = chunk_bytes(data, *cfg)
                    min_size, max_size, _ = cfg
                    if not data:
                        self.assertEqual(chunks, [])
                        continue
                    # Exact byte partition with contiguous offsets.
                    reconstructed = b"".join(
                        data[c["offset"]:c["offset"] + c["size"]] for c in chunks
                    )
                    self.assertEqual(reconstructed, data)
                    self.assertEqual(chunks[0]["offset"], 0)
                    self.assertEqual(
                        chunks[-1]["offset"] + chunks[-1]["size"], len(data)
                    )
                    for i, c in enumerate(chunks):
                        if i > 0:
                            self.assertEqual(
                                c["offset"],
                                chunks[i - 1]["offset"] + chunks[i - 1]["size"],
                            )
                        self.assertEqual(
                            c["hash"],
                            hashlib.sha256(
                                data[c["offset"]:c["offset"] + c["size"]]
                            ).hexdigest(),
                        )
                        self.assertLessEqual(c["size"], max_size)
                        if i < len(chunks) - 1:
                            self.assertGreaterEqual(c["size"], min_size)
                    # Boundaries exactly match the documented cut rule.
                    self.assertEqual(
                        [(c["offset"], c["offset"] + c["size"]) for c in chunks],
                        spec_boundaries(data, *cfg),
                    )

    def test_deterministic(self):
        data = ("确定性 Gear 滚动哈希内容定义分块。" * 25).encode("utf-8")
        self.assertEqual(chunk_bytes(data, 48, 200, 8),
                         chunk_bytes(data, 48, 200, 8))
        self.assertEqual(chunk_text(data.decode("utf-8"), 48, 200, 8),
                         chunk_bytes(data, 48, 200, 8))

    def test_utf8_byte_offsets_not_code_points(self):
        text = "中文测试" * 100  # 400 code points, 1200 UTF-8 bytes
        chunks = chunk_text(text, 64, 256, 7)
        self.assertEqual(sum(c["size"] for c in chunks), len(text.encode("utf-8")))
        for c in chunks:
            # Offsets are byte offsets into the UTF-8 stream.
            self.assertLessEqual(c["offset"], len(text.encode("utf-8")))
        self.assertEqual(
            [c["offset"] for c in chunks],
            sorted(c["offset"] for c in chunks),
        )

    def test_golden_periodic_vector_with_intra_document_duplicates(self):
        data = ("The quick brown fox jumps over the lazy dog. " * 4).encode()
        chunks = chunk_bytes(data, min_size=16, max_size=64, mask_bits=4)
        self.assertEqual(
            [(c["offset"], c["size"]) for c in chunks],
            [(0, 22), (22, 45), (67, 45), (112, 45), (157, 23)],
        )
        # The three aligned periodic windows are byte-identical -> same hash.
        self.assertEqual(chunks[1]["hash"], chunks[2]["hash"])
        self.assertEqual(chunks[2]["hash"], chunks[3]["hash"])
        self.assertEqual(
            [c["hash"] for c in chunks],
            [
                "0ec4cdc3ab31a48025746379b070b1af6b152e6dd1eefe8a16d1855c85711d72",
                "e11c927769e4fb35391d9f6598b2cd0e600b36e2a09430f6ae0eea437d1811c0",
                "e11c927769e4fb35391d9f6598b2cd0e600b36e2a09430f6ae0eea437d1811c0",
                "e11c927769e4fb35391d9f6598b2cd0e600b36e2a09430f6ae0eea437d1811c0",
                "68fcdc9199947e291b820f4f4ec5bee3249c2e66e443d098624647244d5a7262",
            ],
        )

    def test_min_equals_max_forces_fixed_width_blocks(self):
        chunks = chunk_bytes(b"A" * 130, min_size=64, max_size=64, mask_bits=7)
        self.assertEqual([c["size"] for c in chunks], [64, 64, 2])
        self.assertEqual(chunks[0]["hash"], hashlib.sha256(b"A" * 64).hexdigest())
        self.assertEqual(chunks[1]["hash"], chunks[0]["hash"])
        self.assertEqual(chunks[2]["hash"], hashlib.sha256(b"A" * 2).hexdigest())

    def test_type_errors(self):
        with self.assertRaises(CDCSyncError):
            chunk_bytes("not bytes")
        with self.assertRaises(CDCSyncError):
            chunk_text(b"not text")


class CDCLocalityTest(unittest.TestCase):
    def test_strict_guide_insertion_disturbs_only_one_chunk(self):
        sync_op = STRICT_CASE["operations"][2]
        cfg = sync_op["config"]
        prev = {d["doc_id"]: d["content"] for d in sync_op["prev_documents"]}
        nxt = {d["doc_id"]: d["content"] for d in sync_op["next_documents"]}

        prev_chunks = chunk_text(prev["guide"], **cfg)
        next_chunks = chunk_text(nxt["guide"], **cfg)
        prev_hashes = [c["hash"] for c in prev_chunks]
        next_hashes = [c["hash"] for c in next_chunks]

        # The fixture inserts a 13-byte span inside line [14].
        self.assertIn("[INSERT-15B]", nxt["guide"])
        self.assertEqual(len(prev_hashes), 20)
        self.assertEqual(len(next_hashes), 20)

        # Sequence alignment: 9 identical chunks before the edit and 10 after.
        prefix = 0
        for a, b in zip(prev_hashes, next_hashes):
            if a != b:
                break
            prefix += 1
        suffix = 0
        for a, b in zip(reversed(prev_hashes), reversed(next_hashes)):
            if a != b:
                break
            suffix += 1
        self.assertEqual(prefix, 9)
        self.assertEqual(suffix, 10)
        # The single affected chunk grows by exactly the inserted byte span.
        self.assertEqual(prev_chunks[prefix]["size"], 134)
        self.assertEqual(next_chunks[prefix]["size"], 147)
        # The final chunk fingerprint is fully reused.
        self.assertEqual(prev_hashes[-1], next_hashes[-1])

        report = evaluate_case(STRICT_CASE)
        self.assertTrue(report["valid"], report["error"])
        sync = report["results"][2]
        guide = next(u for u in sync["doc_updates"] if u["doc_id"] == "guide")
        self.assertEqual(guide["action"], "modified")
        self.assertEqual(guide["prev_chunk_count"], 20)
        self.assertEqual(guide["next_chunk_count"], 20)
        self.assertEqual(guide["reused_chunk_count"], 19)
        self.assertEqual(guide["new_chunk_count"], 1)
        self.assertEqual(guide["removed_chunk_count"], 1)
        # The old affected fingerprint is reclaimed; the new one is embedded.
        embed_hashes = {e["hash"] for e in sync["chunks_to_embed"]}
        delete_hashes = set(sync["chunks_to_delete"])
        self.assertIn(next_hashes[prefix], embed_hashes)
        self.assertIn(prev_hashes[prefix], delete_hashes)
        # The stale guide chunk is exactly one of the two global deletions.
        self.assertEqual(len(sync["chunks_to_delete"]), 2)

    def test_mid_document_insertion_synthetic_high_reuse(self):
        vocabulary = [
            "Authentication gateways rotate signing keys every ninety days",
            "Vector indexes partition embeddings by tenant namespace",
            "Incremental crawlers record content digests and HTTP validators",
            "Rate limiters combine sliding windows with token buckets",
            "Distributed caches isolate hot keys through jittered TTLs",
            "Telemetry collectors downsample verbose debug spans",
            "Schema registries reject breaking field deletions",
            "Hybrid retrieval blends sparse BM25 with dense cosine scores",
        ]
        lines = []
        for i in range(48):
            lines.append(f"[{i:02d}] {vocabulary[i % len(vocabulary)]}. (rev-{i * 17})")
        base = "\n".join(lines) + "\n"
        mid = len(lines) // 2
        edited_lines = list(lines)
        edited_lines[mid] = edited_lines[mid].replace(
            "(rev-", "(rev-[LOCAL-EDIT-99B] "
        )
        edited = "\n".join(edited_lines) + "\n"

        cfg = {"min_size": 64, "max_size": 384, "mask_bits": 7}
        ph = [c["hash"] for c in chunk_text(base, **cfg)]
        nh = [c["hash"] for c in chunk_text(edited, **cfg)]

        common = sum((Counter(ph) & Counter(nh)).values())
        # A localized edit must leave the overwhelming majority reusable,
        # and the tail boundary/fingerprint must resynchronize.
        self.assertGreaterEqual(common, len(ph) - 2)
        self.assertEqual(ph[-1], nh[-1])
        # Suffix of at least several chunks is byte-for-byte identical.
        suffix = 0
        for a, b in zip(reversed(ph), reversed(nh)):
            if a != b:
                break
            suffix += 1
        self.assertGreaterEqual(suffix, 5)


class SnapshotTest(unittest.TestCase):
    def test_strict_snapshot_golden(self):
        report = evaluate_case(STRICT_CASE)
        self.assertTrue(report["valid"], report["error"])
        snap = report["results"][1]
        self.assertEqual(snap["op"], "snapshot")
        self.assertEqual(snap["document_count"], 3)
        self.assertEqual(snap["total_bytes"], 1088)
        self.assertEqual(snap["total_chunks"], 8)
        self.assertEqual(snap["unique_chunks"], 5)
        self.assertEqual(snap["dedup_ratio"], 0.375)
        self.assertEqual(list(snap["documents"]),
                         ["empty_doc", "handbook_a", "handbook_b"])
        self.assertEqual(list(snap["ref_counts"]), sorted(snap["ref_counts"]))
        # The five shared-prefix chunks across handbook_a/b carry count 2.
        shared = [h for h, count in snap["ref_counts"].items() if count == 2]
        self.assertEqual(len(shared), 3)
        self.assertEqual(snap["documents"]["empty_doc"],
                         {"byte_length": 0, "chunk_hashes": []})

    def test_ref_counts_match_flattened_occurrences(self):
        docs = [
            {"doc_id": "d1", "content": "Alpha block content. " * 30},
            {"doc_id": "d2", "content": "Alpha block content. " * 30},
            {"doc_id": "d3", "content": "完全不同的中文内容。" * 20},
            {"doc_id": "d4", "content": ""},
        ]
        snap = build_snapshot(docs, {"min_size": 48, "max_size": 160,
                                     "mask_bits": 6})
        flattened = Counter()
        for doc in snap["documents"].values():
            flattened.update(doc["chunk_hashes"])
        self.assertEqual(dict(flattened), snap["ref_counts"])
        self.assertEqual(sum(snap["ref_counts"].values()),
                         snap["total_chunks"])
        self.assertEqual(snap["unique_chunks"], len(snap["ref_counts"]))
        expected_ratio = round(
            (snap["total_chunks"] - snap["unique_chunks"]) / snap["total_chunks"], 6
        ) if snap["total_chunks"] else 0.0
        self.assertEqual(snap["dedup_ratio"], expected_ratio)
        # d1 and d2 are byte-identical -> identical chunk sequences; any
        # intra-document periodic repeats multiply the global count too.
        self.assertEqual(
            snap["documents"]["d1"]["chunk_hashes"],
            snap["documents"]["d2"]["chunk_hashes"],
        )
        d1_multiplicity = Counter(snap["documents"]["d1"]["chunk_hashes"])
        for digest, within_d1 in d1_multiplicity.items():
            self.assertEqual(snap["ref_counts"][digest], 2 * within_d1)

    def test_empty_document_list(self):
        snap = build_snapshot([])
        self.assertEqual(snap["document_count"], 0)
        self.assertEqual(snap["total_bytes"], 0)
        self.assertEqual(snap["total_chunks"], 0)
        self.assertEqual(snap["unique_chunks"], 0)
        self.assertEqual(snap["dedup_ratio"], 0.0)
        self.assertEqual(snap["documents"], {})
        self.assertEqual(snap["ref_counts"], {})

    def test_document_schema_and_uniqueness(self):
        with self.assertRaises(CDCSyncError):
            build_snapshot([{"doc_id": "d", "content": "a"},
                            {"doc_id": "d", "content": "b"}])
        with self.assertRaises(CDCSyncError):
            build_snapshot([{"doc_id": "", "content": "a"}])
        with self.assertRaises(CDCSyncError):
            build_snapshot([{"doc_id": 1, "content": "a"}])
        with self.assertRaises(CDCSyncError):
            build_snapshot([{"doc_id": "d", "content": 123}])
        with self.assertRaises(CDCSyncError):
            build_snapshot("not-a-list")
        report = evaluate_case({"operations": [
            {"op": "snapshot", "documents": [{"doc_id": "d", "content": "x"},
                                             {"doc_id": "d", "content": "y"}]}]})
        self.assertFalse(report["valid"])
        self.assertIn("duplicate doc_id", report["error"])


class SyncPlanningRefCountTest(unittest.TestCase):
    """Deterministic 64-byte-block scenario exercising reference counting."""

    CFG = {"min_size": 64, "max_size": 64, "mask_bits": 7}

    def setUp(self):
        p = block_doc("P")  # 64 bytes of 'P'
        q = block_doc("Q")
        r = block_doc("R")
        s = block_doc("S")
        t = block_doc("T")
        self.prev = [
            {"doc_id": "doc1", "content": p + q},   # [P, Q]
            {"doc_id": "doc2", "content": p + r},   # [P, R]  P shared
            {"doc_id": "doc3", "content": s + s},   # [S, S] same-doc repeat
        ]
        self.nxt = [
            {"doc_id": "doc2", "content": p + r},   # unchanged; P survives
            {"doc_id": "doc3", "content": s + s},   # unchanged; S refcount 2
            {"doc_id": "doc4", "content": t + t},   # added; T repeated twice
        ]
        self.sync = plan_sync(self.prev, self.nxt, self.CFG)
        self.ph = {
            "P": hashlib.sha256(b"P" * 64).hexdigest(),
            "Q": hashlib.sha256(b"Q" * 64).hexdigest(),
            "R": hashlib.sha256(b"R" * 64).hexdigest(),
            "S": hashlib.sha256(b"S" * 64).hexdigest(),
            "T": hashlib.sha256(b"T" * 64).hexdigest(),
        }

    def test_actions_and_written_ids(self):
        updates = {u["doc_id"]: u for u in self.sync["doc_updates"]}
        self.assertEqual(set(updates), {"doc1", "doc2", "doc3", "doc4"})
        self.assertEqual(updates["doc1"]["action"], "deleted")
        self.assertEqual(updates["doc1"]["chunk_hashes"], [])
        self.assertEqual(updates["doc2"]["action"], "unchanged")
        self.assertEqual(updates["doc3"]["action"], "unchanged")
        self.assertEqual(updates["doc4"]["action"], "added")
        self.assertEqual(self.sync["written_doc_ids"], ["doc1", "doc4"])

    def test_shared_block_protected_and_only_zero_ref_deleted(self):
        # doc1 is deleted, but P is still referenced by doc2 -> P kept.
        self.assertEqual(self.sync["chunks_to_delete"], [self.ph["Q"]])
        self.assertNotIn(self.ph["P"], self.sync["chunks_to_delete"])
        self.assertNotIn(self.ph["S"], self.sync["chunks_to_delete"])

    def test_new_repeated_block_embedded_once_with_refcount(self):
        embed = self.sync["chunks_to_embed"]
        self.assertEqual(len(embed), 1)
        entry = embed[0]
        self.assertEqual(entry["hash"], self.ph["T"])
        self.assertEqual(entry["size"], 64)
        # T occurs twice inside the single new document.
        self.assertEqual(entry["ref_count"], 2)
        self.assertEqual(entry["doc_ids"], ["doc4"])
        # Global next ref counts reflect multiplicity.
        self.assertEqual(self.sync["next_ref_counts"][self.ph["T"]], 2)
        self.assertEqual(self.sync["next_ref_counts"][self.ph["S"]], 2)
        self.assertEqual(self.sync["next_ref_counts"][self.ph["P"]], 1)

    def test_embed_list_is_unique_sorted_and_self_consistent(self):
        hashes = [e["hash"] for e in self.sync["chunks_to_embed"]]
        self.assertEqual(hashes, sorted(hashes))
        self.assertEqual(len(hashes), len(set(hashes)))
        prev_snap = build_snapshot(self.prev, self.CFG)
        for entry in self.sync["chunks_to_embed"]:
            self.assertNotIn(entry["hash"], prev_snap["ref_counts"])
            self.assertEqual(
                entry["ref_count"], self.sync["next_ref_counts"][entry["hash"]]
            )
            expected_docs = sorted(
                did for did, doc in build_snapshot(self.nxt, self.CFG)["documents"].items()
                if entry["hash"] in doc["chunk_hashes"]
            )
            self.assertEqual(entry["doc_ids"], expected_docs)
        self.assertEqual(
            self.sync["chunks_to_delete"],
            sorted(set(prev_snap["ref_counts"]) - set(self.sync["next_ref_counts"])),
        )

    def test_metrics(self):
        # Next occurrences: doc2 2 + doc3 2 + doc4 2 = 6 blocks * 64 bytes.
        self.assertEqual(self.sync["next_total_chunks"], 6)
        self.assertEqual(self.sync["next_total_bytes"], 384)
        self.assertEqual(self.sync["next_unique_chunks"], 4)  # P,R,S,T
        self.assertEqual(self.sync["reused_unique_chunks"], 3)  # P,R,S
        # Reused occurrences: P,R once each + S twice = 4 blocks.
        self.assertEqual(self.sync["reused_bytes"], 4 * 64)
        self.assertEqual(self.sync["byte_reuse_ratio"], round(256 / 384, 6))
        # Only T needs a real embedding call although it appears twice.
        self.assertEqual(self.sync["embed_savings_ratio"], round(5 / 6, 6))


class CrossDocumentDedupTest(unittest.TestCase):
    def test_identical_new_documents_share_each_fingerprint_once(self):
        content = ("Shared CDC paragraph used by every tenant handbook. " * 12)
        prev = []
        nxt = [
            {"doc_id": "tenant_a", "content": content},
            {"doc_id": "tenant_b", "content": content},
        ]
        cfg = {"min_size": 64, "max_size": 200, "mask_bits": 6}
        sync = plan_sync(prev, nxt, cfg)
        snap = build_snapshot(nxt, cfg)
        k = snap["unique_chunks"]
        self.assertGreater(k, 1)
        # Every unique new fingerprint appears exactly once in embed list.
        self.assertEqual(len(sync["chunks_to_embed"]), k)
        embed_hashes = [e["hash"] for e in sync["chunks_to_embed"]]
        self.assertEqual(len(embed_hashes), len(set(embed_hashes)))
        for entry in sync["chunks_to_embed"]:
            self.assertEqual(entry["ref_count"], 2)
            self.assertEqual(entry["doc_ids"], ["tenant_a", "tenant_b"])
        self.assertEqual(sync["chunks_to_delete"], [])
        self.assertEqual(sync["written_doc_ids"], ["tenant_a", "tenant_b"])
        # All chunk occurrences are duplicates across the two docs.
        self.assertEqual(sync["next_total_chunks"], 2 * k)
        self.assertEqual(sync["embed_savings_ratio"], round((2 * k - k) / (2 * k), 6))

    def test_empty_sides_metrics_zero(self):
        sync = plan_sync([], [], {"min_size": 64, "max_size": 512, "mask_bits": 7})
        self.assertEqual(sync["next_total_bytes"], 0)
        self.assertEqual(sync["next_total_chunks"], 0)
        self.assertEqual(sync["byte_reuse_ratio"], 0.0)
        self.assertEqual(sync["embed_savings_ratio"], 0.0)
        self.assertEqual(sync["chunks_to_embed"], [])
        self.assertEqual(sync["chunks_to_delete"], [])
        self.assertEqual(sync["doc_updates"], [])
        self.assertEqual(sync["written_doc_ids"], [])


class DocumentClassificationTest(unittest.TestCase):
    CFG = {"min_size": 64, "max_size": 512, "mask_bits": 7}

    def test_all_four_actions_in_one_plan(self):
        short = lambda text: text  # all payloads stay under min_size -> 1 chunk
        prev = [
            {"doc_id": "keep", "content": short("identical stable document body.")},
            {"doc_id": "gone", "content": short("this document will be deleted.")},
            {"doc_id": "change", "content": short("version one of the document.")},
        ]
        nxt = [
            {"doc_id": "keep", "content": short("identical stable document body.")},
            {"doc_id": "change", "content": short("version two with edited body!")},
            {"doc_id": "added", "content": short("a brand new document appears.")},
        ]
        sync = plan_sync(prev, nxt, self.CFG)
        actions = {u["doc_id"]: u["action"] for u in sync["doc_updates"]}
        self.assertEqual(actions, {
            "keep": "unchanged",
            "gone": "deleted",
            "change": "modified",
            "added": "added",
        })
        self.assertEqual(sync["written_doc_ids"], ["added", "change", "gone"])
        by_id = {u["doc_id"]: u for u in sync["doc_updates"]}
        self.assertEqual(by_id["keep"]["reused_chunk_count"], 1)
        self.assertEqual(by_id["change"]["reused_chunk_count"], 0)
        self.assertEqual(by_id["change"]["new_chunk_count"], 1)
        self.assertEqual(by_id["change"]["removed_chunk_count"], 1)
        self.assertEqual(by_id["gone"]["chunk_hashes"], [])
        self.assertEqual(by_id["added"]["new_chunk_count"], 1)
        # Prev-only fingerprints: the deleted document's chunk AND the
        # modified document's superseded chunk -> both are zero-ref deletes.
        old_change = hashlib.sha256("version one of the document.".encode()).hexdigest()
        gone_hash = hashlib.sha256("this document will be deleted.".encode()).hexdigest()
        new_change = hashlib.sha256("version two with edited body!".encode()).hexdigest()
        added_hash = hashlib.sha256("a brand new document appears.".encode()).hexdigest()
        self.assertEqual(set(sync["chunks_to_delete"]), {gone_hash, old_change})
        # Next-only fingerprints: the modified doc's new chunk plus the
        # added doc's chunk -> each embedded exactly once.
        self.assertEqual({e["hash"] for e in sync["chunks_to_embed"]},
                         {new_change, added_hash})
        self.assertTrue(all(e["ref_count"] == 1 for e in sync["chunks_to_embed"]))

    def test_empty_content_document_lifecycle(self):
        prev = [{"doc_id": "empty", "content": ""}]
        nxt = [{"doc_id": "empty", "content": ""},
               {"doc_id": "new-empty", "content": ""}]
        sync = plan_sync(prev, nxt, self.CFG)
        updates = {u["doc_id"]: u for u in sync["doc_updates"]}
        self.assertEqual(updates["empty"]["action"], "unchanged")
        self.assertEqual(updates["new-empty"]["action"], "added")
        self.assertEqual(updates["new-empty"]["chunk_hashes"], [])
        self.assertIn("new-empty", sync["written_doc_ids"])
        self.assertEqual(sync["chunks_to_embed"], [])
        self.assertEqual(sync["chunks_to_delete"], [])


class StrictFixtureGoldenTest(unittest.TestCase):
    """Golden conformance for fixtures/strict_sync.json under the CDC spec."""

    @classmethod
    def setUpClass(cls):
        cls.report = evaluate_case(STRICT_CASE)
        if not cls.report["valid"]:
            raise AssertionError(cls.report.get("error"))
        cls.chunk_op = cls.report["results"][0]
        cls.snap = cls.report["results"][1]
        cls.sync = cls.report["results"][2]

    def test_chunk_operation_golden(self):
        self.assertEqual(self.chunk_op["byte_length"], 757)
        self.assertEqual(self.chunk_op["chunk_count"], 4)
        self.assertEqual(self.chunk_op["unique_chunk_count"], 4)
        self.assertEqual(
            [(c["offset"], c["size"]) for c in self.chunk_op["chunks"]],
            [(0, 320), (320, 157), (477, 247), (724, 33)],
        )
        self.assertEqual(
            [c["hash"] for c in self.chunk_op["chunks"]],
            [
                "db7cdc1c40d6a9cceaa3937f01940279d82d5a8457593ee72fb9d4d1f5a697bf",
                "fc4995ea38fafb1096eaf27324fb8f9207f3da1d8586a9ef66e983397a7dd5f4",
                "cfaefc546ebd057ffd21c0ff778058922f1e2ea9da9718891b149561847f5e88",
                "7ee0d5a10cbda173059cb32f2f45dada5ff730934c3d6a0eee3d652815ccda87",
            ],
        )

    def test_sync_headline_metrics(self):
        s = self.sync
        self.assertEqual(s["prev_doc_count"], 4)
        self.assertEqual(s["next_doc_count"], 5)
        self.assertEqual(s["next_total_bytes"], 5917)
        self.assertEqual(s["next_total_chunks"], 32)
        self.assertEqual(s["next_unique_chunks"], 30)
        self.assertEqual(s["reused_unique_chunks"], 27)
        self.assertEqual(s["reused_bytes"], 4586)
        self.assertEqual(s["byte_reuse_ratio"], 0.775055)
        self.assertEqual(s["embed_savings_ratio"], 0.90625)
        self.assertEqual(s["written_doc_ids"],
                         ["guide", "handbook_a", "new_a", "new_b"])

    def test_deduped_embed_plan(self):
        embed = self.sync["chunks_to_embed"]
        self.assertEqual(len(embed), 3)
        by_hash = {e["hash"]: e for e in embed}
        # The two identical new documents share both blocks; each is embedded
        # exactly once with global ref_count 2 and both doc ids.
        shared_new_1 = "7de2baf9d192cc05fcd6ac471890b76384b1aaea01d1ec5896f67e1f46e5fd03"
        shared_new_2 = "3bba67e2d190603f8e4c2803231e35bb52f12a23549dbe4712777a35f8a7409e"
        guide_new = "bdc359974b0084085b627f8459a24b878da02b0d4bcdf781d719f409c79ab33e"
        self.assertEqual(set(by_hash), {shared_new_1, shared_new_2, guide_new})
        self.assertEqual(by_hash[shared_new_1]["size"], 384)
        self.assertEqual(by_hash[shared_new_1]["ref_count"], 2)
        self.assertEqual(by_hash[shared_new_1]["doc_ids"], ["new_a", "new_b"])
        self.assertEqual(by_hash[shared_new_2]["size"], 208)
        self.assertEqual(by_hash[shared_new_2]["ref_count"], 2)
        self.assertEqual(by_hash[shared_new_2]["doc_ids"], ["new_a", "new_b"])
        self.assertEqual(by_hash[guide_new]["size"], 147)
        self.assertEqual(by_hash[guide_new]["ref_count"], 1)
        self.assertEqual(by_hash[guide_new]["doc_ids"], ["guide"])
        # Sorted ascending by hash.
        self.assertEqual([e["hash"] for e in embed], sorted(by_hash))

    def test_delete_only_zero_reference_hashes(self):
        self.assertEqual(
            self.sync["chunks_to_delete"],
            [
                "63600ec86dfc346a29c166ebd84d24931d1985f14a3374c620c2dd92c84d238e",
                "8fd2a6ce37759eb061fddc175f0c4899c8852f4cfe8f54f2f2583810b1715f38",
            ],
        )
        next_refs = self.sync["next_ref_counts"]
        for digest in self.sync["chunks_to_delete"]:
            self.assertNotIn(digest, next_refs)
        # The three blocks shared by handbook_a (deleted) and handbook_b
        # (surviving) must remain referenced and therefore must not be deleted.
        hb = next(u for u in self.sync["doc_updates"]
                  if u["doc_id"] == "handbook_b")
        for digest in hb["chunk_hashes"][:3]:
            self.assertIn(digest, next_refs)
            self.assertNotIn(digest, self.sync["chunks_to_delete"])

    def test_document_actions(self):
        updates = {u["doc_id"]: u for u in self.sync["doc_updates"]}
        self.assertEqual(updates["guide"]["action"], "modified")
        self.assertEqual(updates["guide"]["reused_chunk_count"], 19)
        self.assertEqual(updates["handbook_a"]["action"], "deleted")
        self.assertEqual(updates["handbook_a"]["chunk_hashes"], [])
        self.assertEqual(updates["handbook_b"]["action"], "unchanged")
        self.assertEqual(updates["stable_cn"]["action"], "unchanged")
        self.assertEqual(updates["new_a"]["action"], "added")
        self.assertEqual(updates["new_b"]["action"], "added")
        # doc_updates covers the sorted union of both sides.
        self.assertEqual(
            [u["doc_id"] for u in self.sync["doc_updates"]],
            ["guide", "handbook_a", "handbook_b", "new_a", "new_b", "stable_cn"],
        )

    def test_next_ref_counts_are_globally_consistent(self):
        flattened = Counter()
        for update in self.sync["doc_updates"]:
            if update["action"] != "deleted":
                flattened.update(update["chunk_hashes"])
        self.assertEqual(dict(flattened), self.sync["next_ref_counts"])
        self.assertEqual(
            sum(self.sync["next_ref_counts"].values()),
            self.sync["next_total_chunks"],
        )


class CliEntryPointTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "cdc_check.py"), *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_strict_fixture_command_exits_zero(self):
        proc = self.run_cli("fixtures/strict_sync.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["name"], "strict_sync")
        self.assertTrue(reports[0]["valid"], reports[0]["error"])
        self.assertEqual(len(reports[0]["results"]), 3)

    def test_both_fixtures_command_exits_zero(self):
        proc = self.run_cli("fixtures/basic_sync.json",
                            "fixtures/strict_sync.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_sync", "strict_sync"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_no_arguments_exits_two(self):
        proc = self.run_cli()
        self.assertEqual(proc.returncode, 2)

    def test_missing_file_reports_invalid_and_exits_one(self):
        proc = self.run_cli("fixtures/does_not_exist.json")
        self.assertEqual(proc.returncode, 1)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertFalse(reports[0]["valid"])
        self.assertIn("read error", reports[0]["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
