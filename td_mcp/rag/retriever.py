"""Hybrid retrieval over a local TouchDesigner knowledge base.

Two scorers, fused:
  * BM25  (lexical)        - exact param/operator-name matches
  * Dense (MiniLM vectors) - semantic paraphrase matches (optional; needs
    sentence-transformers + embeddings.jsonl, else falls back to TF-IDF cosine)

Plus a title-overlap boost and a version resolver (POPs need build>=2023.10000).

Pure standard library is enough for BM25 + TF-IDF. Real vectors are
opt-in so the package runs with zero install.
"""

import heapq
import json
import math
import os
import re
from collections import Counter, defaultdict

TOKEN_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")

DEFAULT_CHUNKS = os.path.join(os.path.dirname(os.path.dirname(__file__)), "kb", "chunks.jsonl")
DEFAULT_EMBED = os.path.join(os.path.dirname(os.path.dirname(__file__)), "kb", "embeddings.jsonl")
DEFAULT_RECEIPT = os.path.join(os.path.dirname(os.path.dirname(__file__)), "kb", "kb_receipt.json")


def _sha256_file(path):
    """Return the hex SHA-256 of a file, or None when missing/unreadable."""
    import hashlib
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(65536), b""):
                h.update(block)
        return h.hexdigest()
    except Exception:  # noqa: BLE001
        return None


def load_receipt(path=DEFAULT_RECEIPT):
    """Load the KB integrity receipt, or None when missing."""
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return None


def verify_receipt(receipt, chunks_path=DEFAULT_CHUNKS, embed_path=DEFAULT_EMBED):
    """Verify ``chunks.jsonl`` and ``embeddings.jsonl`` against a receipt.

    Returns ``(ok, issues)`` where ``issues`` lists loud degradation messages.
    An empty receipt (no expected hashes) is treated as "no integrity data" and
    does not fail the check.
    """
    if not receipt:
        return True, []
    issues = []
    for key, path in (("chunks", chunks_path), ("embeddings", embed_path)):
        expected = receipt.get(key)
        if not expected:
            continue
        actual = _sha256_file(path)
        if actual != expected:
            issues.append(
                f"integrity mismatch for {key}: expected {expected[:12]}…, "
                f"got {actual[:12] if actual else 'missing'} — refusing to load")
    return not issues, issues


def tokenize(text):
    return TOKEN_RE.findall((text or "").lower())


def version_tuple(v):
    if not v or v == "all":
        return (0,)
    parts = re.findall(r"\d+", str(v))
    return tuple(int(p) for p in parts[:4]) + (0,) * (4 - min(4, len(parts)))


def load_chunks(path):
    chunks = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                chunks.append(json.loads(line))
    return chunks


def load_embeddings(path):
    vecs = {}
    if not os.path.exists(path):
        return vecs
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            vecs[row["id"]] = row["vec"]
    return vecs


class Index:
    def __init__(self, chunks, encode=None, vectors=None, title_w=0.3):
        self.chunks = chunks
        self.encode = encode
        self.vectors = vectors or {}
        self.title_w = title_w
        self.doc_tokens = []
        self.doc_tf = []
        self.doc_len = []
        self.df = Counter()
        postings = defaultdict(list)
        total_len = 0
        for i, c in enumerate(chunks):
            toks = tokenize(c.get("text", ""))
            tf_map = Counter(toks)
            dl = len(toks)
            total_len += dl
            self.doc_tokens.append(toks)
            self.doc_tf.append(tf_map)
            self.doc_len.append(dl)
            for tok, f in tf_map.items():
                self.df[tok] += 1
                postings[tok].append((i, f))
        self.N = len(self.doc_tokens)
        self.avgdl = total_len / self.N if self.N else 0.0
        self.k1 = 1.5
        self.b = 0.75
        self.idf = {
            t: math.log((self.N - c + 0.5) / (c + 0.5) + 1)
            for t, c in self.df.items()
        }
        self.postings = dict(postings)
        if self.N and self.avgdl > 0.0:
            k1, b, avgdl = self.k1, self.b, self.avgdl
            self._dl_norm = [k1 * (1.0 - b + b * dl / avgdl) for dl in self.doc_len]
        else:
            self._dl_norm = [self.k1] * self.N
        # Title + aliases are strong relevance signal and the most
        # reliable "nickname" recall path (e.g. "movie" -> Movie File In TOP).
        self.title_tokens = []
        title_postings = defaultdict(list)
        for i, c in enumerate(chunks):
            toks = set(tokenize(c.get("title", "")))
            for a in c.get("aliases", []) or []:
                toks |= set(tokenize(a))
            self.title_tokens.append(toks)
            for tok in toks:
                title_postings[tok].append(i)
        self.title_postings = dict(title_postings)

    def bm25_sparse(self, qt):
        """Sparse BM25 scores: ``{doc_idx: score}`` for matching docs only."""
        if self.N == 0:
            return {}
        scores = {}
        k1_plus_1 = self.k1 + 1.0
        dl_norm = self._dl_norm
        postings = self.postings
        idf_map = self.idf
        for q in set(qt):
            idf = idf_map.get(q)
            if not idf:
                continue
            for i, f in postings.get(q, ()):
                scores[i] = scores.get(i, 0.0) + idf * (f * k1_plus_1 / (f + dl_norm[i]))
        return scores

    def bm25(self, qt):
        if self.N == 0:
            return []
        scores = [0.0] * self.N
        for i, sc in self.bm25_sparse(qt).items():
            scores[i] = sc
        return scores

    def tfidf_dense(self, qt):
        if self.N == 0:
            return []
        qtf = Counter(qt)
        idf_map = self.idf
        postings = self.postings
        dots = {}
        norms = {}
        for t, c in qtf.items():
            idf = idf_map.get(t)
            if not idf:
                continue
            w = idf * c
            for i, dtf in postings.get(t, ()):
                dw = idf * dtf
                dots[i] = dots.get(i, 0.0) + w * dw
                norms[i] = norms.get(i, 0.0) + dw * dw
        scores = [0.0] * self.N
        for i, dot in dots.items():
            scores[i] = dot / (math.sqrt(norms[i]) or 1.0)
        return scores

    def dense(self, query, query_vec=None):
        if not (self.encode and self.vectors):
            return self.tfidf_dense(tokenize(query))
        qv = query_vec if query_vec is not None else self.encode([query])[0]
        scores = [0.0] * self.N
        for i, c in enumerate(self.chunks):
            v = self.vectors.get(c["id"])
            if v is None:
                continue
            denom = math.sqrt(sum(a * a for a in v)) or 1.0
            num = sum(a * b for a, b in zip(qv, v))
            scores[i] = num / denom
        return scores

    def title_scores_sparse(self, qt):
        """Sparse title/alias overlap scores: ``{doc_idx: score}``."""
        if self.N == 0:
            return {}
        s = set(qt)
        if not s:
            return {}
        step = self.title_w / len(s)
        tp = self.title_postings
        counts = {}
        for tok in s:
            for i in tp.get(tok, ()):
                counts[i] = counts.get(i, 0.0) + step
        return counts

    def title_scores(self, qt):
        if self.N == 0:
            return []
        scores = [0.0] * self.N
        for i, sc in self.title_scores_sparse(qt).items():
            scores[i] = sc
        return scores

    def rank(self, scores, k):
        if k <= 0 or self.N == 0:
            return []
        return heapq.nlargest(k, range(self.N), key=lambda i: scores[i])


class Retriever:
    def __init__(self, chunks, encode=None, vectors=None, index=None, integrity_issues=None):
        self.index = index if index is not None else Index(chunks, encode=encode, vectors=vectors)
        self.chunks = chunks
        self.integrity_issues = list(integrity_issues or [])

    def search(self, query, family=None, category=None, version=None,
               source=None, k=5, bm25_w=0.5, dense_w=0.5):
        qt = tokenize(query)
        if not qt:
            return []
        bs = self._norm(self.index.bm25(qt))
        ds = self._norm(self.index.dense(query))
        fused = [bs[i] * bm25_w + ds[i] * dense_w for i in range(self.index.N)]
        for i, ts in enumerate(self.index.title_scores(qt)):
            fused[i] += ts
        return self._finalize(fused, query, family, category, version, source, k)

    def _finalize(self, fused, query, family, category, version, source, k):
        qt = set(tokenize(query))
        vt = version_tuple(version) if version else None
        out = []
        for i, sc in enumerate(fused):
            c = self.chunks[i]
            if family and c.get("family") and c["family"].lower() != family.lower():
                continue
            if category and c.get("category") and c["category"] != category:
                continue
            if source and c.get("source") and c["source"] != source:
                continue
            mv = c.get("min_version") or c.get("version")
            if vt and mv and mv != "all" and version_tuple(mv) > vt:
                continue
            out.append((c, round(sc, 4)))
        out.sort(key=lambda x: -x[1])
        return out[:k]

    @staticmethod
    def _norm(vec):
        mx = max(vec) if vec else 0.0
        return vec if mx <= 0 else [x / mx for x in vec]

    # --- catalog / discovery helpers -------------------------------------
    def families(self):
        """Distinct operator families present in the KB (TOP, CHOP, ...)."""
        fams = []
        for c in self.chunks:
            f = c.get("family")
            if f and f not in fams:
                fams.append(f)
        return fams

    def operators_in(self, family, version=None):
        """All operator chunks of a family, version-filtered."""
        vt = version_tuple(version) if version else None
        out = []
        for c in self.chunks:
            if c.get("family") != family:
                continue
            mv = c.get("min_version")
            if vt and mv and mv != "all" and version_tuple(mv) > vt:
                continue
            out.append(c)
        return out

    def glossary(self, limit=200):
        """Compact title list of every chunk for exploration / autocomplete."""
        seen = set()
        rows = []
        for c in self.chunks:
            key = (c.get("family") or c.get("category"), c.get("title"))
            if key in seen:
                continue
            seen.add(key)
            rows.append((c.get("title"), c.get("family") or c.get("category"),
                         c.get("min_version")))
            if len(rows) >= limit:
                break
        return rows

    def parameter_doc(self, op_name):
        """Best doc chunk for an operator's parameters (category=operator)."""
        res = self.search(op_name, category="operator", k=1)
        return res[0][0] if res else None


_INDEX_CACHE = {}


def _file_sig(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def clear_retriever_cache():
    """Clear the cached Index map (useful in tests)."""
    _INDEX_CACHE.clear()


def build_retriever(path=DEFAULT_CHUNKS):
    # KB integrity trust boundary (TrueFiasco, MIT-safe reimpl): when a
    # kb_receipt.json is present, verify chunks/embeddings before loading and
    # degrade to an empty index with a loud error on mismatch.
    dense_on = os.environ.get("TD_MCP_DENSE") == "1"
    # Receipt sits next to chunks when a custom path is tested? Only use DEFAULT_RECEIPT
    # to match prior behavior.
    cache_key = (
        os.path.abspath(path), _file_sig(path),
        os.path.abspath(DEFAULT_RECEIPT), _file_sig(DEFAULT_RECEIPT),
        os.path.abspath(DEFAULT_EMBED), _file_sig(DEFAULT_EMBED),
        dense_on,
    )
    cached = _INDEX_CACHE.get(cache_key)
    if cached is not None:
        chunks, index, integrity_issues = cached
        return Retriever(chunks, encode=index.encode, vectors=index.vectors,
                         index=index, integrity_issues=integrity_issues)

    integrity_issues = []
    receipt = load_receipt()
    if receipt:
        ok, issues = verify_receipt(receipt, chunks_path=path, embed_path=DEFAULT_EMBED)
        if not ok:
            integrity_issues = issues
            index = Index([], encode=None, vectors=None)
            _INDEX_CACHE[cache_key] = ([], index, integrity_issues)
            return Retriever([], index=index, integrity_issues=integrity_issues)

    try:
        chunks = load_chunks(path)
    except FileNotFoundError:
        # Fresh clone / KB not built yet: degrade to an empty index so the
        # server still boots and tools return "no docs" instead of crashing.
        chunks = []
    encode = None
    vectors = None
    if dense_on:
        try:
            from sentence_transformers import SentenceTransformer
            model = SentenceTransformer("all-MiniLM-L6-v2")
            encode = lambda texts: model.encode(texts, show_progress_bar=False)
            vectors = load_embeddings(DEFAULT_EMBED)
        except Exception:  # noqa: BLE001
            encode = None
            vectors = None
    index = Index(chunks, encode=encode, vectors=vectors)
    _INDEX_CACHE[cache_key] = (chunks, index, integrity_issues)
    return Retriever(chunks, encode=encode, vectors=vectors, index=index,
                     integrity_issues=integrity_issues)


if __name__ == "__main__":
    import sys

    q = " ".join(sys.argv[1:]) or "blur top parameters"
    for c, sc in build_retriever().search(q, k=3):
        print(f"[{sc}] {c.get('title')} ({c.get('family') or c.get('category')})")
        print("   ", c.get("text", "")[:140].replace("\n", " "))
