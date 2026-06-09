"""
qdrant_service.py — Version amelioree
────────────────────────────────────
Ameliorations vs version initiale :
  1. Normalisation YAML avant embedding (hash + texte)
  2. MMR (Maximal Marginal Relevance) pour le RAG — evite resultats redondants
  3. Score composite : similarite vectorielle + hash structurel
  4. Logs d audit dans PostgreSQL (table qdrant_audit_log)
  5. Payload allegee — le YAML complet n est plus stocke dans Qdrant
  6. Gestion CRUD des collections
"""

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams, PointStruct, Filter
from sentence_transformers import SentenceTransformer
import uuid, hashlib, re, yaml, json, psycopg2
from datetime import datetime

# ── Config ──────────────────────────────────────────────────────────────────
QDRANT_URL          = "http://localhost:6333"
COLLECTION          = "banking_apis"
MODEL_NAME          = "all-MiniLM-L6-v2"
DIMENSION           = 384
DUP_BLOCK_THRESHOLD = 0.98
DUP_WARN_THRESHOLD  = 0.80
RAG_THRESHOLD       = 0.70
MMR_LAMBDA          = 0.6    # balance pertinence vs diversite (0=div, 1=pertinence)
MMR_CANDIDATES      = 10     # nb candidats avant filtre MMR

DB_CONFIG = {
    "dbname": "governance_db", "user": "admin",
    "password": "password", "host": "localhost", "port": "5432"
}

# ── Init ─────────────────────────────────────────────────────────────────────
client = QdrantClient(url=QDRANT_URL)
model  = SentenceTransformer(MODEL_NAME)


# ─────────────────────────────────────────────────────────────────────────────
# NORMALISATION — cle du score composite
# ─────────────────────────────────────────────────────────────────────────────

def normalize_yaml_text(spec_text: str) -> str:
    """
    Normalise un YAML avant embedding pour que deux specs semantiquement
    identiques mais formatees differemment donnent le meme vecteur.

    Operations :
      - Parse YAML -> re-serialise avec tri des cles (deterministe)
      - Supprime commentaires, lignes vides, espaces superflus
      - Remplace valeurs dynamiques (timestamps, UUIDs) par des placeholders
    """
    try:
        parsed = yaml.safe_load(spec_text)
        if parsed:
            # Re-serialisation avec cles triees = representation canonique
            canonical = yaml.dump(parsed, sort_keys=True, allow_unicode=True,
                                  default_flow_style=False)
            # Remplacer patterns dynamiques
            canonical = re.sub(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}', 'TIMESTAMP', canonical)
            canonical = re.sub(
                r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}',
                'UUID', canonical, flags=re.IGNORECASE
            )
            return canonical.strip()
    except Exception:
        pass

    # Fallback : nettoyage basique si YAML invalide
    lines = []
    for line in spec_text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith('#'):
            lines.append(stripped)
    return '\n'.join(lines)


def structural_hash(spec_text: str) -> str:
    """
    Hash structurel d une spec OpenAPI.
    Capture : paths, methodes HTTP, operationIds — pas les valeurs.
    Deux specs avec les memes endpoints = hash identique.
    """
    try:
        parsed = yaml.safe_load(spec_text)
        if not parsed:
            return ""

        structure = {
            "paths"   : sorted(parsed.get("paths", {}).keys()),
            "methods" : sorted(set(
                method
                for path_item in parsed.get("paths", {}).values()
                if isinstance(path_item, dict)
                for method in path_item.keys()
                if method in ("get","post","put","delete","patch","head","options")
            )),
            "schemas" : sorted(
                parsed.get("components", {}).get("schemas", {}).keys()
            ),
            "tags"    : sorted(parsed.get("tags", []) or [])
        }
        return hashlib.sha256(json.dumps(structure, sort_keys=True).encode()).hexdigest()[:16]

    except Exception:
        return hashlib.md5(spec_text.encode()).hexdigest()[:16]


def embed(text: str) -> list:
    normalized = normalize_yaml_text(text)
    return model.encode(normalized).tolist()


# ─────────────────────────────────────────────────────────────────────────────
# AUDIT LOG — PostgreSQL
# ─────────────────────────────────────────────────────────────────────────────

def init_audit_table():
    """Cree la table qdrant_audit_log si elle n existe pas."""
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS qdrant_audit_log (
                id            SERIAL PRIMARY KEY,
                operation     VARCHAR(30) NOT NULL,
                api_name      VARCHAR(200),
                similarity    FLOAT,
                threshold     FLOAT,
                result        VARCHAR(20),
                similar_to    VARCHAR(200),
                struct_hash   VARCHAR(20),
                rag_count     INTEGER,
                created_at    TIMESTAMPTZ DEFAULT NOW()
            );
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_qdrant_log_op ON qdrant_audit_log(operation, created_at DESC);")
        conn.commit(); cur.close(); conn.close()
        print(" [Qdrant] Table qdrant_audit_log verifiee")
    except Exception as e:
        print(f" [Qdrant] Erreur init_audit_table: {e}")


def _log_audit(operation: str, api_name: str = None, similarity: float = None,
               threshold: float = None, result: str = None,
               similar_to: str = None, struct_hash: str = None, rag_count: int = None):
    """Insere une ligne dans qdrant_audit_log."""
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute("""
            INSERT INTO qdrant_audit_log
                (operation, api_name, similarity, threshold, result, similar_to, struct_hash, rag_count)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """, (operation, api_name, similarity, threshold, result, similar_to, struct_hash, rag_count))
        conn.commit(); cur.close(); conn.close()
    except Exception as e:
        print(f" [Qdrant] Erreur audit log: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# COLLECTION MANAGEMENT
# ─────────────────────────────────────────────────────────────────────────────

def init_collection():
    init_audit_table()
    existing = [c.name for c in client.get_collections().collections]
    if COLLECTION not in existing:
        client.create_collection(
            collection_name=COLLECTION,
            vectors_config=VectorParams(size=DIMENSION, distance=Distance.COSINE)
        )
        print(f" [Qdrant] Collection '{COLLECTION}' creee")
    else:
        print(f" [Qdrant] Collection '{COLLECTION}' existe deja")


def get_collection_info() -> dict:
    """Retourne les stats de la collection (nb vecteurs, status)."""
    try:
        info = client.get_collection(COLLECTION)
        return {
            "name"          : COLLECTION,
            "vectors_count" : info.vectors_count,
            "points_count"  : info.points_count,
            "status"        : str(info.status),
            "dimension"     : DIMENSION,
            "thresholds"    : {
                "block"   : DUP_BLOCK_THRESHOLD,
                "warn"    : DUP_WARN_THRESHOLD,
                "rag"     : RAG_THRESHOLD
            }
        }
    except Exception as e:
        return {"error": str(e)}


def delete_collection():
    """Supprime et recrée la collection (reset complet)."""
    try:
        client.delete_collection(COLLECTION)
        print(f" [Qdrant] Collection '{COLLECTION}' supprimee")
        init_collection()
    except Exception as e:
        print(f" [Qdrant] Erreur delete_collection: {e}")


def delete_point_by_api_name(api_name: str) -> bool:
    """Supprime un point specifique par son api_name."""
    try:
        results = client.scroll(
            collection_name=COLLECTION,
            scroll_filter=Filter(
                must=[{"key": "api_name", "match": {"value": api_name}}]
            ),
            limit=10
        )[0]
        if results:
            ids = [str(r.id) for r in results]
            client.delete(collection_name=COLLECTION, points_selector=ids)
            print(f" [Qdrant] '{api_name}' supprime ({len(ids)} point(s))")
            return True
        return False
    except Exception as e:
        print(f" [Qdrant] Erreur delete_point: {e}")
        return False


# ─────────────────────────────────────────────────────────────────────────────
# DEDUPLICATION — Score composite vectoriel + structurel
# ─────────────────────────────────────────────────────────────────────────────

def check_duplicate(spec_text: str, threshold: float = DUP_BLOCK_THRESHOLD) -> dict:
    """
    Verifie si une spec similaire existe.
    Score composite = 0.7 * similarite_vecteur + 0.3 * match_hash_structurel

    threshold=0.98 -> blocage total
    threshold=0.80 -> warning seulement
    """
    try:
        vector      = embed(spec_text)
        spec_hash   = structural_hash(spec_text)

        # Recuperer les N premiers candidats (avant seuil strict)
        raw_results = client.query_points(
            collection_name=COLLECTION,
            query=vector,
            limit=5,
            score_threshold=threshold - 0.15   # filet large pour le composite
        ).points

        if not raw_results:
            _log_audit("check_duplicate", similarity=0.0, threshold=threshold,
                       result="NO_MATCH", struct_hash=spec_hash)
            return {"is_duplicate": False}

        best = None
        best_composite = 0.0

        for r in raw_results:
            vec_score    = r.score
            stored_hash  = r.payload.get("struct_hash", "")
            hash_bonus   = 0.15 if stored_hash and stored_hash == spec_hash else 0.0
            composite    = min(1.0, vec_score + hash_bonus)

            if composite > best_composite:
                best_composite = composite
                best           = r

        if best_composite >= threshold:
            api_name = best.payload.get("api_name", "Unknown")
            print(f" [Qdrant] Composite={best_composite:.3f} "
                  f"(vec={best.score:.3f} + hash_bonus) >= {threshold}")
            _log_audit("check_duplicate",
                       api_name   = api_name,
                       similarity = best_composite,
                       threshold  = threshold,
                       result     = "BLOCKED" if threshold >= DUP_BLOCK_THRESHOLD else "WARNED",
                       similar_to = api_name,
                       struct_hash= spec_hash)
            return {
                "is_duplicate"     : True,
                "similar_api"      : api_name,
                "similarity"       : round(best_composite, 3),
                "vec_similarity"   : round(best.score, 3),
                "hash_match"       : best.payload.get("struct_hash") == spec_hash,
            }

        _log_audit("check_duplicate", similarity=best_composite,
                   threshold=threshold, result="NO_MATCH", struct_hash=spec_hash)
        return {"is_duplicate": False, "best_score": round(best_composite, 3)}

    except Exception as e:
        print(f" [Qdrant] Erreur check_duplicate: {e}")
        return {"is_duplicate": False}


# ─────────────────────────────────────────────────────────────────────────────
# RAG AVEC MMR — Maximal Marginal Relevance
# ─────────────────────────────────────────────────────────────────────────────

def _cosine_similarity(v1: list, v2: list) -> float:
    """Similarite cosinus entre deux vecteurs."""
    import math
    dot   = sum(a * b for a, b in zip(v1, v2))
    norm1 = math.sqrt(sum(a * a for a in v1))
    norm2 = math.sqrt(sum(b * b for b in v2))
    if norm1 == 0 or norm2 == 0:
        return 0.0
    return dot / (norm1 * norm2)


def _mmr_select(query_vec: list, candidates: list, k: int, lambda_: float) -> list:
    """
    Maximal Marginal Relevance :
    Selectionne k points parmi les candidats en equilibrant
    pertinence (similarite avec la requete) et
    diversite (dissimilarite avec les points deja selectionnes).

    lambda_=1.0 -> pure pertinence (comme la recherche classique)
    lambda_=0.0 -> pure diversite
    lambda_=0.6 -> equilibre recommande
    """
    if not candidates:
        return []

    selected  = []
    remaining = list(candidates)

    while len(selected) < k and remaining:
        scores = []
        for cand in remaining:
            relevance  = cand["vec_score"]

            if not selected:
                redundancy = 0.0
            else:
                redundancy = max(
                    _cosine_similarity(cand["vector"], s["vector"])
                    for s in selected
                )

            mmr_score = lambda_ * relevance - (1 - lambda_) * redundancy
            scores.append((mmr_score, cand))

        scores.sort(key=lambda x: x[0], reverse=True)
        best_cand = scores[0][1]
        selected.append(best_cand)
        remaining.remove(best_cand)

    return selected


def get_rag_context(spec_text: str, limit: int = 3) -> list:
    """
    Recupere les APIs similaires pour enrichir le LLM (RAG).
    Utilise MMR pour eviter les resultats redondants.
    """
    try:
        query_vec = embed(spec_text)

        # Recuperer plus de candidats qu on en veut (pour MMR)
        raw_results = client.query_points(
            collection_name=COLLECTION,
            query=query_vec,
            limit=MMR_CANDIDATES,
            score_threshold=RAG_THRESHOLD,
            with_vectors=True
        ).points

        if not raw_results:
            _log_audit("get_rag_context", rag_count=0, result="NO_CONTEXT")
            return []

        # Preparer les candidats pour MMR
        candidates = [
            {
                "vec_score" : r.score,
                "vector"    : r.vector if r.vector else [],
                "api_name"  : r.payload.get("api_name", "Unknown"),
                "spec_yaml" : r.payload.get("spec_summary", ""),   # summary, pas full YAML
                "struct_hash": r.payload.get("struct_hash", ""),
                "db_id"     : r.payload.get("db_id"),
            }
            for r in raw_results
            if r.vector
        ]

        # Appliquer MMR
        selected = _mmr_select(query_vec, candidates, k=limit, lambda_=MMR_LAMBDA)

        results = [
            {
                "api_name" : c["api_name"],
                "spec"     : c["spec_yaml"],
                "score"    : round(c["vec_score"], 3),
                "hash"     : c["struct_hash"],
            }
            for c in selected
        ]

        print(f" [Qdrant] MMR: {len(raw_results)} candidats -> {len(results)} selectionnes")
        _log_audit("get_rag_context", rag_count=len(results), result="RAG_ENRICHED")
        return results

    except Exception as e:
        print(f" [Qdrant] Erreur get_rag_context: {e}")
        return []


# ─────────────────────────────────────────────────────────────────────────────
# STOCKAGE — Payload allegee
# ─────────────────────────────────────────────────────────────────────────────

def _make_spec_summary(spec_text: str, max_chars: int = 800) -> str:
    """
    Genere un resume de la spec pour le payload Qdrant.
    On garde les sections cles (info, paths, securitySchemes)
    mais pas les schemas complets — economise ~80% d espace.
    """
    try:
        parsed = yaml.safe_load(spec_text)
        if not parsed:
            return spec_text[:max_chars]

        summary = {}
        if "info"    in parsed: summary["info"]    = parsed["info"]
        if "servers" in parsed: summary["servers"] = parsed["servers"]
        if "tags"    in parsed: summary["tags"]    = parsed["tags"]

        # Paths : garder seulement les operationIds et descriptions courtes
        if "paths" in parsed:
            summary["paths"] = {}
            for path, item in (parsed["paths"] or {}).items():
                if isinstance(item, dict):
                    summary["paths"][path] = {
                        method: {"operationId": op.get("operationId"), "summary": op.get("summary")}
                        for method, op in item.items()
                        if method in ("get","post","put","delete","patch") and isinstance(op, dict)
                    }

        serialized = yaml.dump(summary, sort_keys=True, allow_unicode=True)
        return serialized[:max_chars]

    except Exception:
        return spec_text[:max_chars]


def store_spec(spec_text: str, api_name: str, metadata: dict = {}):
    """
    Sauvegarde une spec validee dans Qdrant.
    Payload allegee : summary + hash structurel, pas le YAML complet.
    """
    try:
        vector       = embed(spec_text)
        s_hash       = structural_hash(spec_text)
        spec_summary = _make_spec_summary(spec_text)

        client.upsert(
            collection_name=COLLECTION,
            points=[PointStruct(
                id      = str(uuid.uuid4()),
                vector  = vector,
                payload = {
                    "api_name"    : api_name,
                    "spec_summary": spec_summary,    # resume, pas le YAML complet
                    "struct_hash" : s_hash,
                    "stored_at"   : datetime.utcnow().isoformat(),
                    **{k: v for k, v in metadata.items() if k != "spec_yaml"}
                }
            )]
        )
        print(f" [Qdrant] '{api_name}' stockee (hash={s_hash})")
        _log_audit("store_spec", api_name=api_name, struct_hash=s_hash, result="STORED")

    except Exception as e:
        print(f" [Qdrant] Erreur store_spec: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# RECHERCHE — Pour l admin UI
# ─────────────────────────────────────────────────────────────────────────────

def search_similar(spec_text: str, limit: int = 5) -> list:
    """
    Recherche les N specs les plus similaires — pour l admin UI.
    Retourne tous les resultats sans seuil minimum.
    """
    try:
        vector  = embed(spec_text)
        results = client.query_points(
            collection_name=COLLECTION,
            query=vector,
            limit=limit,
            score_threshold=0.0
        ).points
        return [
            {
                "api_name"  : r.payload.get("api_name", "Unknown"),
                "similarity": round(r.score, 3),
                "hash"      : r.payload.get("struct_hash", ""),
                "stored_at" : r.payload.get("stored_at", ""),
                "db_id"     : r.payload.get("db_id"),
            }
            for r in results
        ]
    except Exception as e:
        print(f" [Qdrant] Erreur search_similar: {e}")
        return []


def get_audit_logs(limit: int = 50) -> list:
    """Recupere les derniers logs d audit Qdrant depuis PostgreSQL."""
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute("""
            SELECT operation, api_name, similarity, threshold,
                   result, similar_to, struct_hash, rag_count, created_at
            FROM qdrant_audit_log
            ORDER BY created_at DESC
            LIMIT %s
        """, (limit,))
        rows = cur.fetchall()
        cur.close(); conn.close()
        return [
            {
                "operation" : r[0], "api_name": r[1], "similarity": r[2],
                "threshold" : r[3], "result"  : r[4], "similar_to": r[5],
                "hash"      : r[6], "rag_count": r[7],
                "created_at": r[8].isoformat() if r[8] else None
            }
            for r in rows
        ]
    except Exception as e:
        print(f" [Qdrant] Erreur get_audit_logs: {e}")
        return []