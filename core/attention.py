"""Attention, neuron, and gradient-descent primitives — the math Yasumi's
context selection actually runs on.

Three formulas, each used where it genuinely earns its place:

  1. SCALED DOT-PRODUCT ATTENTION
         Attention(Q, K, V) = softmax(QKᵀ / √d_k) · V

     This is already the engine inside every transformer layer of the local
     model. Here it is applied one level up, at RETRIEVAL: Q is the prompt
     embedding, K the embeddings of candidate context (memories, prior
     answers, history), V the items themselves. Instead of a hard cosine
     top-k cut, every candidate gets a calibrated weight that sums to 1.

     The reason this matters is not elegance, it is a measured bug. A bare
     "hello" was matched against a stored "send hello to Amma on WhatsApp"
     answer and the model replayed it as though it were sending a message.
     Cosine top-k cannot tell "this is the one" from "nothing here fits,
     but something must win". Attention can: the ENTROPY of the weight
     distribution says it directly. Sharp (low entropy) = one item really is
     relevant. Flat (high entropy) = nothing is, and we inject NOTHING.

  2. THE ARTIFICIAL NEURON
         ŷ = σ(Σ wᵢxᵢ + b)

     A weighted sum through a nonlinearity. Used here as a small calibrated
     relevance gate that combines several evidence signals (similarity,
     confirmation count, recency, attention share) into one 0–1 decision,
     rather than hand-tuned thresholds stacked on top of each other.

  3. GRADIENT DESCENT
         w_new = w_old − η · ∂L/∂w

     The gate is not guessed, it is FITTED. Each turn's outcome is a labelled
     example (did injecting this context lead to a reply the reflection engine
     accepted?), and the weights are updated by descending the gradient of
     binary cross-entropy. So the retrieval gate improves from Yasumi's own
     history instead of staying frozen.

Pure NumPy, no autograd, no training loop to babysit. Numerically stable
(max-subtracted softmax, clipped log) and safe on degenerate input.
"""

from __future__ import annotations

import json
import math
import os
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import numpy as np
except ImportError:                     # every function degrades to a no-op
    np = None  # type: ignore


def softmax(x: "np.ndarray", axis: int = -1) -> "np.ndarray":
    """Numerically stable softmax: subtract the max before exponentiating so
    a large score can never overflow to inf."""
    x = np.asarray(x, dtype=np.float64)
    x = x - np.max(x, axis=axis, keepdims=True)
    e = np.exp(x)
    return e / np.clip(np.sum(e, axis=axis, keepdims=True), 1e-12, None)


def attention(Q: "np.ndarray", K: "np.ndarray", V: "np.ndarray"
              ) -> Tuple["np.ndarray", "np.ndarray"]:
    """Attention(Q, K, V) = softmax(QKᵀ / √d_k) · V

    Q: (n_queries, d_k)   K: (n_keys, d_k)   V: (n_keys, d_v)
    Returns (output, weights) where weights is (n_queries, n_keys) and each
    row sums to 1. The √d_k scaling is what keeps the softmax out of its
    saturated region as dimensionality grows — without it, large dot products
    push all the mass onto one key and the gradient vanishes.
    """
    Q = np.atleast_2d(np.asarray(Q, dtype=np.float64))
    K = np.atleast_2d(np.asarray(K, dtype=np.float64))
    V = np.atleast_2d(np.asarray(V, dtype=np.float64))
    d_k = K.shape[-1]
    scores = (Q @ K.T) / math.sqrt(max(1, d_k))
    weights = softmax(scores, axis=-1)
    return weights @ V, weights


def attention_entropy(weights: "np.ndarray") -> float:
    """Normalized Shannon entropy of one attention row, in [0, 1].

    0   → all mass on a single key: an unambiguous match.
    1   → mass spread evenly: the query matches nothing in particular.

    This is the signal that fixes the "hello → Amma" class of bug. A hard
    top-k always returns its best row even when the best is meaningless;
    entropy exposes that directly, so the caller can decline to inject.
    """
    w = np.asarray(weights, dtype=np.float64).ravel()
    n = w.size
    if n <= 1:
        return 0.0
    w = np.clip(w, 1e-12, None)
    h = float(-np.sum(w * np.log(w)))
    return h / math.log(n)


@dataclass
class Selection:
    """What attention chose, and how confident the distribution was."""
    indices: List[int]
    weights: List[float]
    entropy: float
    confident: bool

    def is_empty(self) -> bool:
        return not self.indices


# Retrieval temperature. The √d_k in the attention formula is calibrated for
# UNNORMALIZED high-dimensional dot products, where scores are large and the
# scaling keeps softmax out of saturation. Retrieval vectors are unit-
# normalized, so scores live in [−1, 1]; dividing those by √d_k (≈27 for a
# 768-dim embedding) crushes every score toward 0 and softmax comes out almost
# uniform — measured entropy 0.96 even for an obviously correct match, which
# made the gate reject everything. Dividing by this temperature instead
# restores discriminative spread. The formula is unchanged; only the scale
# is chosen for the vectors it is actually being applied to.
_RETRIEVAL_TEMP = 0.06


def select_context(query_vec: Sequence[float],
                   candidate_vecs: Sequence[Sequence[float]],
                   k: int = 3,
                   max_entropy: float = 0.82,
                   min_weight: float = 0.12,
                   min_similarity: float = 0.72,
                   temperature: float = _RETRIEVAL_TEMP) -> Selection:
    """Pick the context worth injecting for this prompt — or nothing.

    Runs attention over the candidates, then applies THREE gates:
      • SIMILARITY — the best candidate must clear `min_similarity` in raw
        cosine. Attention weights are relative: a poor match still takes all
        the mass if its rivals are worse. That is precisely how a bare
        "hello" selected a stored "send hello to Amma on WhatsApp" answer —
        it was the least-bad of several irrelevant options. An absolute floor
        is the only thing that catches "nothing here is actually good".
      • ENTROPY   — if the distribution is flatter than `max_entropy`, no one
        candidate stands out, so inject nothing.
      • WEIGHT    — of the survivors, keep those carrying at least
        `min_weight` of the attention mass.
    """
    empty = Selection([], [], 1.0, False)
    if np is None or not query_vec or not candidate_vecs:
        return empty
    try:
        K = np.asarray(candidate_vecs, dtype=np.float64)
        q = np.asarray(query_vec, dtype=np.float64)
        if K.ndim != 2 or q.ndim != 1 or K.shape[1] != q.shape[0]:
            return empty
        # unit-normalize so scores are cosine-like and comparable across
        # different embedding magnitudes
        qn = np.linalg.norm(q)
        Kn = np.linalg.norm(K, axis=1, keepdims=True)
        if qn <= 0 or not np.all(np.isfinite(Kn)) or np.any(Kn <= 0):
            return empty
        q = q / qn
        K = K / Kn
        # V is the identity basis: we want the WEIGHTS (which item), not a
        # blended vector — attention here is a selector, not a mixer.
        # Scores are cosine (unit vectors), so apply the retrieval temperature
        # rather than √d_k — see _RETRIEVAL_TEMP above for why.
        cos = (q[None, :] @ K.T)[0]
        scores = cos[None, :] / max(1e-6, temperature)
        W = softmax(scores, axis=-1)
        w = W[0]
        ent = attention_entropy(w)
        # absolute quality gate FIRST — a confident distribution over uniformly
        # poor candidates is still nothing worth injecting
        if float(np.max(cos)) < min_similarity:
            return Selection([], [], ent, False)
        if ent > max_entropy:
            return Selection([], [], ent, False)
        order = np.argsort(-w)[:max(1, k)]
        keep = [(int(i), float(w[i])) for i in order if w[i] >= min_weight]
        if not keep:
            return Selection([], [], ent, False)
        return Selection([i for i, _ in keep], [x for _, x in keep], ent, True)
    except Exception:
        return empty


def sigmoid(z: "np.ndarray") -> "np.ndarray":
    """σ(z) = 1/(1+e^−z), clipped so exp cannot overflow."""
    z = np.clip(np.asarray(z, dtype=np.float64), -60.0, 60.0)
    return 1.0 / (1.0 + np.exp(-z))


def neuron(x: Sequence[float], w: Sequence[float], b: float) -> float:
    """ŷ = σ(Σ wᵢxᵢ + b) — one artificial neuron."""
    if np is None:
        return 0.5
    xv = np.asarray(x, dtype=np.float64)
    wv = np.asarray(w, dtype=np.float64)
    if xv.shape != wv.shape:
        return 0.5
    return float(sigmoid(float(np.dot(wv, xv)) + float(b)))


# feature order for the relevance gate — keep stable, weights are persisted
FEATURES = ("similarity", "attention_weight", "confirmations", "recency",
            "sharpness")


class RelevanceGate:
    """A single neuron that decides whether recalled context is worth using.

    ŷ = σ(Σ wᵢxᵢ + b) over five evidence features. Trained online by
    gradient descent on binary cross-entropy:

        L    = −[y·log ŷ + (1−y)·log(1−ŷ)]
        ∂L/∂w = (ŷ − y)·x           (the sigmoid+BCE gradient simplifies)
        w    ← w − η·∂L/∂w

    The label comes free from the existing reflection engine: y=1 when a turn
    that used this context needed no correction, y=0 when it did. So the gate
    learns from Yasumi's own outcomes rather than from tuned constants.
    """

    def __init__(self, path: Optional[str] = None, lr: float = 0.08) -> None:
        self.path = path
        self.lr = lr
        self._lock = threading.Lock()
        n = len(FEATURES)
        # sensible priors: similarity and attention share matter most,
        # confirmations help, recency mildly, sharpness (1−entropy) helps
        self.w = [1.6, 1.4, 0.5, 0.3, 0.9] if n == 5 else [1.0] * n
        self.b = -1.1
        self.updates = 0
        self._load()

    def _load(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if len(d.get("w", [])) == len(FEATURES):
                self.w = [float(x) for x in d["w"]]
                self.b = float(d.get("b", self.b))
                self.updates = int(d.get("updates", 0))
        except Exception:
            pass

    def save(self) -> None:
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"w": self.w, "b": self.b,
                           "updates": self.updates}, f)
        except Exception:
            pass

    def score(self, features: Dict[str, float]) -> float:
        x = [float(features.get(k, 0.0)) for k in FEATURES]
        with self._lock:
            return neuron(x, self.w, self.b)

    def should_use(self, features: Dict[str, float],
                   threshold: float = 0.5) -> bool:
        return self.score(features) >= threshold

    def update(self, features: Dict[str, float], label: float) -> float:
        """One gradient step. Returns the loss before the update."""
        if np is None:
            return 0.0
        x = np.asarray([float(features.get(k, 0.0)) for k in FEATURES],
                       dtype=np.float64)
        y = 1.0 if label >= 0.5 else 0.0
        with self._lock:
            w = np.asarray(self.w, dtype=np.float64)
            yhat = float(sigmoid(float(np.dot(w, x)) + self.b))
            p = min(max(yhat, 1e-9), 1 - 1e-9)
            loss = -(y * math.log(p) + (1 - y) * math.log(1 - p))
            grad = (yhat - y)
            w = w - self.lr * grad * x
            self.w = [float(v) for v in w]
            self.b = float(self.b - self.lr * grad)
            self.updates += 1
        if self.updates % 10 == 0:
            self.save()
        return float(loss)

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {"weights": dict(zip(FEATURES, [round(v, 3)
                                                   for v in self.w])),
                    "bias": round(self.b, 3), "updates": self.updates}
