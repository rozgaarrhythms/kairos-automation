"""Local text embeddings (runs offline after the first download) with a database cache."""
import functools
import hashlib

import numpy as np

from engine.core import db

MODEL = "BAAI/bge-small-en-v1.5"


@functools.lru_cache(maxsize=1)
def _model():
    from fastembed import TextEmbedding
    return TextEmbedding(model_name=MODEL, cache_dir=str(db.DATA / "models"))


def embed(texts) -> np.ndarray:
    """Unit-length vectors, one row per text."""
    if not texts:
        return np.zeros((0, 384), dtype=np.float32)
    vecs = np.array(list(_model().embed(list(texts), batch_size=64)), dtype=np.float32)
    return vecs / np.linalg.norm(vecs, axis=1, keepdims=True)


def cached(con, items: dict) -> dict:
    """items: {name: text}. Returns {name: vector}, embedding only what the cache lacks."""
    keys = {name: f"{name}:{hashlib.sha1(text.encode()).hexdigest()[:10]}" for name, text in items.items()}
    have = {}
    wanted = list(keys.values())
    for i in range(0, len(wanted), 500):
        chunk = wanted[i:i + 500]
        for row in con.execute(f"SELECT key, vec FROM embeddings WHERE key IN ({','.join('?' * len(chunk))})", chunk):
            have[row["key"]] = np.frombuffer(row["vec"], dtype=np.float32)
    missing = [name for name, key in keys.items() if key not in have]
    for i in range(0, len(missing), 256):
        batch = missing[i:i + 256]
        for name, vec in zip(batch, embed([items[n] for n in batch])):
            have[keys[name]] = vec
            con.execute("INSERT OR REPLACE INTO embeddings (key, vec) VALUES (?, ?)", (keys[name], vec.tobytes()))
        con.commit()
    return {name: have[key] for name, key in keys.items()}
