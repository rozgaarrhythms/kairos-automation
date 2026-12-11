"""The title map: which job titles match the user's target roles, grouped into families."""
import yaml

from engine.core import db
from engine.core.text import core_title

SEED = db.PROFILE_DIR / "title_map.seed.yaml"
DEFAULT_SEED = db.CODE / "templates" / "profile" / "title_map.example.yaml"
FAMILY_NAMES = {"ai_design": "AI design", "ai_creative": "AI creative", "creative_tech": "Creative technology",
                "product_design": "Product design", "motion": "Motion and video"}


def _seed_path():
    return SEED if SEED.exists() else DEFAULT_SEED


def family_labels() -> dict[str, str]:
    path = _seed_path()
    if not path.exists():
        return dict(FAMILY_NAMES)
    data = yaml.safe_load(path.read_text()) or {}
    out = {}
    for fam, spec in data.items():
        if isinstance(spec, dict):
            out[fam] = spec.get("label") or FAMILY_NAMES.get(fam) or fam.replace("_", " ").title()
    return out or dict(FAMILY_NAMES)


def family_weights() -> dict:
    path = _seed_path()
    if not path.exists():
        return {}
    return {family: float(spec.get("weight", 0.7)) for family, spec in (yaml.safe_load(path.read_text()) or {}).items()
            if isinstance(spec, dict)}


def seed(con) -> int:
    path = _seed_path()
    if not path.exists():
        return 0
    added = 0
    for family, spec in (yaml.safe_load(path.read_text()) or {}).items():
        if not isinstance(spec, dict):
            continue
        for title in spec.get("titles", []):
            added += con.execute(
                "INSERT OR IGNORE INTO title_map (title_key, title, family, origin, added_at) VALUES (?,?,?,?,?)",
                (core_title(title), title, family, "seed", db.now())).rowcount
    con.commit()
    return added


def add(con, title, family, origin="manual", evidence_job=None, enabled=1) -> bool:
    done = con.execute("INSERT OR IGNORE INTO title_map (title_key, title, family, origin, added_at, evidence_job,"
                       " enabled) VALUES (?,?,?,?,?,?,?)",
                       (core_title(title), title, family, origin, db.now(), evidence_job, enabled)).rowcount
    con.commit()
    return bool(done)


def entries(con) -> list[dict]:
    weights = family_weights()
    return [{"key": r["title_key"], "title": r["title"], "family": r["family"], "origin": r["origin"],
             "weight": weights.get(r["family"], 0.7), "tokens": frozenset(r["title_key"].split())}
            for r in con.execute("SELECT * FROM title_map WHERE enabled=1")]
