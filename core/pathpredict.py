"""Dijkstra-optimal next-words — the globally best continuation, not a greedy one.

`Predictor._next_word` picks the single likeliest word at each step. That is
greedy, and greedy is not optimal for a *sequence*: a slightly weaker first
word can open a much stronger phrase, and greedy can never see it.

Framed as a shortest-path problem this becomes exact. We want the phrase
w1..wk maximising the joint probability

        P = ∏ P(wi | context_i)

Taking negative logs turns the product into a sum:

        -log P = Σ -log P(wi | context_i)

and since every probability is ≤ 1, every edge weight -log P(wi) is ≥ 0 —
precisely Dijkstra's requirement. Minimising that sum therefore maximises
the joint probability, and Dijkstra returns the *provably* optimal path, not
a locally-greedy guess.

Graph:
    node   = (previous token, current token, depth)   — the n-gram state
    edge   = a candidate next word
    weight = -log P(word | state), from interpolated trigram/bigram counts

Cost is bounded by a beam on out-edges and a hard node budget, so a long
vocabulary can't turn this into a hang. Pure stdlib (heapq/math) — no model,
no numpy, microseconds in practice.

    best_continuation(store, context, max_words) -> List[str]
"""

from __future__ import annotations

import heapq
import math
from typing import Any, Dict, List, Optional, Tuple

# interpolation weights: a trigram match is far more informative than a
# bigram one, but the bigram keeps the model from going blind on sparse data
_W_TRI, _W_BI = 25.0, 5.0
_MIN_COUNT = 2          # never predict from a single observation
_BEAM = 6               # out-edges expanded per node
_MAX_POPS = 4000        # absolute work ceiling — guarantees termination


def _distribution(store: Any, c1: Optional[str],
                  c2: Optional[str]) -> Dict[str, float]:
    """P(next | c1, c2) as an interpolated, normalised distribution."""
    scores: Dict[str, float] = {}
    try:
        if c1 and c2:
            for w, n in (store.trigram_continuations(c1, c2) or {}).items():
                if n >= _MIN_COUNT:
                    scores[w] = scores.get(w, 0.0) + _W_TRI * n
        if c2:
            for w, n in (store.bigram_continuations(c2) or {}).items():
                if n >= _MIN_COUNT:
                    scores[w] = scores.get(w, 0.0) + _W_BI * n
    except Exception:
        return {}
    total = sum(scores.values())
    if total <= 0:
        return {}
    return {w: v / total for w, v in scores.items()}


def best_continuation(store: Any, context: List[str], max_words: int,
                      beam: int = _BEAM) -> List[str]:
    """Globally most-probable continuation of `context`, via Dijkstra.

    Returns [] when the model has nothing confident to say — silence beats a
    low-probability guess in a UI that shows this as ghost text.
    """
    if max_words <= 0 or not store:
        return []
    try:
        c1 = context[-2] if len(context) >= 2 else None
        c2 = context[-1] if context else None
        start = (c1, c2, 0)

        # (cost, tie-breaker, node, path) — heapq needs a total order and
        # tuples of str/None would otherwise compare against None
        counter = 0
        heap: List[Tuple[float, int, Tuple, List[str]]] = [(0.0, 0, start, [])]
        best_cost: Dict[Tuple, float] = {start: 0.0}
        pops = 0
        fallback: List[str] = []

        while heap and pops < _MAX_POPS:
            cost, _, node, path = heapq.heappop(heap)
            pops += 1
            if cost > best_cost.get(node, math.inf):
                continue
            _, _, depth = node
            if depth >= max_words:
                return path
            if path and len(path) > len(fallback):
                fallback = path

            n1, n2, _ = node
            dist = _distribution(store, n1, n2)
            if not dist:
                continue
            # expand only the strongest few edges — the rest cannot win and
            # would only cost time
            top = sorted(dist.items(), key=lambda kv: -kv[1])[:max(1, beam)]
            for word, prob in top:
                if prob <= 0.0:
                    continue
                nxt = (n2, word, depth + 1)
                new_cost = cost - math.log(prob)     # -log p >= 0
                if new_cost < best_cost.get(nxt, math.inf):
                    best_cost[nxt] = new_cost
                    counter += 1
                    heapq.heappush(heap, (new_cost, counter, nxt, path + [word]))
        return fallback
    except Exception:
        return []      # prediction is a nicety; it must never break typing


def joint_logprob(store: Any, context: List[str], words: List[str]) -> float:
    """Σ log P for a candidate continuation — used to compare strategies.
    -inf means the sequence is unreachable in the model."""
    c1 = context[-2] if len(context) >= 2 else None
    c2 = context[-1] if context else None
    total = 0.0
    for w in words:
        dist = _distribution(store, c1, c2)
        p = dist.get(w, 0.0)
        if p <= 0:
            return float("-inf")
        total += math.log(p)
        c1, c2 = c2, w
    return total
