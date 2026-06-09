"""
qdrant_router.py
────────────────
Endpoints FastAPI pour exposer le Qdrant ameliore.
A inclure dans main.py :
    from qdrant_router import router as qdrant_router
    app.include_router(qdrant_router)
"""

from fastapi import APIRouter, HTTPException, UploadFile, File
from pydantic import BaseModel
from typing import Optional
from qdrant_service import (
    get_collection_info, delete_collection, delete_point_by_api_name,
    check_duplicate, search_similar, get_audit_logs, store_spec,
    DUP_BLOCK_THRESHOLD, DUP_WARN_THRESHOLD, RAG_THRESHOLD
)

router = APIRouter(prefix="/qdrant", tags=["Qdrant — Gestion vectorielle"])


# ─────────────────────────────────────────────────────────────────────────────
# Collection
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/info", summary="Stats de la collection Qdrant")
async def collection_info():
    """Retourne nb vecteurs, status, seuils configurés."""
    return get_collection_info()


@router.delete("/reset", summary="Reset complet de la collection")
async def reset_collection():
    """Supprime et recrée la collection. IRREVERSIBLE."""
    delete_collection()
    return {"status": "reset", "message": f"Collection réinitialisée"}


@router.delete("/api/{api_name}", summary="Supprimer une API de Qdrant")
async def delete_api(api_name: str):
    success = delete_point_by_api_name(api_name)
    if not success:
        raise HTTPException(status_code=404, detail=f"'{api_name}' non trouvée dans Qdrant")
    return {"status": "deleted", "api_name": api_name}


# ─────────────────────────────────────────────────────────────────────────────
# Recherche & déduplication
# ─────────────────────────────────────────────────────────────────────────────

class SearchPayload(BaseModel):
    spec_text : str
    limit     : Optional[int] = 5

class CheckDupPayload(BaseModel):
    spec_text : str
    threshold : Optional[float] = None


@router.post("/search", summary="Chercher les specs similaires")
async def search(payload: SearchPayload):
    """Retourne les N specs les plus proches sans seuil."""
    results = search_similar(payload.spec_text, limit=payload.limit)
    return {"results": results, "count": len(results)}


@router.post("/check-duplicate", summary="Vérifier si une spec est un doublon")
async def check_dup(payload: CheckDupPayload):
    """
    Vérifie avec le score composite (vectoriel + hash structurel).
    Teste les 3 niveaux : BLOCK, WARN, RAG.
    """
    threshold = payload.threshold or DUP_BLOCK_THRESHOLD

    block = check_duplicate(payload.spec_text, DUP_BLOCK_THRESHOLD)
    warn  = check_duplicate(payload.spec_text, DUP_WARN_THRESHOLD)
    rag   = check_duplicate(payload.spec_text, RAG_THRESHOLD)

    level = "NONE"
    if block["is_duplicate"]: level = "BLOCKED"
    elif warn["is_duplicate"]: level = "WARNING"
    elif rag["is_duplicate"]:  level = "RAG_MATCH"

    return {
        "level"       : level,
        "block"       : block,
        "warn"        : warn,
        "rag"         : rag,
        "thresholds"  : {
            "block": DUP_BLOCK_THRESHOLD,
            "warn" : DUP_WARN_THRESHOLD,
            "rag"  : RAG_THRESHOLD
        }
    }


# ─────────────────────────────────────────────────────────────────────────────
# Logs d'audit
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/audit-logs", summary="Logs d'audit des opérations Qdrant")
async def audit_logs(limit: int = 50):
    """Retourne les dernières opérations Qdrant (check, store, RAG)."""
    logs = get_audit_logs(limit=limit)
    return {"logs": logs, "count": len(logs)}


@router.get("/audit-stats", summary="Statistiques des opérations Qdrant")
async def audit_stats():
    """Compte par type de résultat sur les 30 derniers jours."""
    import psycopg2
    DB_CONFIG = {
        "dbname": "governance_db", "user": "admin",
        "password": "password", "host": "localhost", "port": "5432"
    }
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute("""
            SELECT result, COUNT(*) as count
            FROM qdrant_audit_log
            WHERE created_at >= NOW() - INTERVAL '30 days'
            GROUP BY result
            ORDER BY count DESC
        """)
        rows = cur.fetchall()
        cur.execute("SELECT COUNT(*) FROM qdrant_audit_log")
        total = cur.fetchone()[0]
        cur.close(); conn.close()
        return {
            "stats"       : [{"result": r[0], "count": r[1]} for r in rows],
            "total_logs"  : total,
            "collection"  : get_collection_info()
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
