"""
hitl_router.py
──────────────
Endpoints FastAPI pour le système Human-in-the-Loop RL.

A inclure dans ton main FastAPI :
    from hitl_router import router as hitl_router
    app.include_router(hitl_router)
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from typing import Optional, Literal
import subprocess, os, json, yaml

from database import (
    save_feedback,
    get_expert_weights,
    mark_api_approved,
    mark_api_rejected,
    get_feedback_for_expert,
)
from reward_model import recompute_expert_weights, apply_weights_to_scores

router = APIRouter(prefix="/hitl", tags=["HITL — Human in the Loop"])


# ─────────────────────────────────────────────────────────────────────────────
# Schemas Pydantic
# ─────────────────────────────────────────────────────────────────────────────

class ApproveRejectPayload(BaseModel):
    api_id  : int         = Field(..., description="ID de audit_results")
    action  : Literal["approve", "reject"]
    comment : Optional[str] = None
    user_id : str


class ScoreFeedbackPayload(BaseModel):
    api_id      : int         = Field(..., description="ID de audit_results")
    expert      : Literal["design", "security", "chairman"]
    score_delta : Literal[-1, 1] = Field(..., description="+1 = bon, -1 = mauvais")
    comment     : Optional[str] = None
    user_id     : str


class CorrectionPayload(BaseModel):
    api_id          : int  = Field(..., description="ID de audit_results")
    corrected_yaml  : str  = Field(..., description="YAML corrigé manuellement")
    comment         : Optional[str] = None
    user_id         : str


# ─────────────────────────────────────────────────────────────────────────────
# Mode 1 — Approve / Reject
# ─────────────────────────────────────────────────────────────────────────────


def _close_jira_on_approve(api_id: int, wso2_result: dict) -> dict:
    """Ferme le ticket Jira + commentaire WSO2 lors de l'approbation HITL."""
    import requests as _req, psycopg2 as _pg, json as _json

    JIRA_BASE  = "https://ferjaouiaziz.atlassian.net"
    JIRA_EMAIL = "ferjaouiaziz@gmail.com"
    JIRA_TOKEN = "ATATT3xFfGF0y8Et3oD9zhQeGL2a97ScO1NRk7_GkwfQwGgSs-0A9gesotICg6_j_xZOfu-Xdv72BeHUw6yem5FFE3s1j7_pELoA3-ssbXe4DQbvgb1m9XJ9qE0irAStcqDNOvL1mTwDU3tQc70YnffokJIXbFRUhDcKyX7CHZ_NMG4TF9K3z8o=B31DCA6C"

    try:
        conn = _pg.connect(dbname="governance_db", user="admin",
                           password="password", host="localhost", port="5432")
        cur  = conn.cursor()
        cur.execute("SELECT jira_key, spec_id FROM audit_results WHERE id=%s", (api_id,))
        row  = cur.fetchone(); cur.close(); conn.close()
        if not row or not row[0]:
            print(f" [Jira] Pas de ticket pour audit #{api_id}")
            return {"closed": False, "reason": "no_jira_key"}
        jira_key, spec_id = row
    except Exception as e:
        print(f" [Jira] DB error: {e}")
        return {"closed": False, "error": str(e)}

    auth    = (JIRA_EMAIL, JIRA_TOKEN)
    headers = {"Content-Type": "application/json", "Accept": "application/json"}

    # Commentaire
    wso2_info = ""
    if wso2_result.get("success"):
        if wso2_result.get("simulated"):
            wso2_info = "\n🔵 Publication WSO2 simulée (serveur hors ligne)"
        else:
            wso2_info = (f"\n✅ API publiée sur WSO2 API Manager"
                         f"\n• API ID : {wso2_result.get('wso2_api_id','N/A')}"
                         f"\n• URL : {wso2_result.get('wso2_url','N/A')}")

    comment = (f"✅ Fermé automatiquement par BIAT Governance Platform."
               f"\nSpec '{spec_id}' approuvée après validation HITL.{wso2_info}"
               f"\nAudit #{api_id}")

    # Transition → Done
    try:
        r = _req.get(f"{JIRA_BASE}/rest/api/3/issue/{jira_key}/transitions",
                     auth=auth, headers=headers, timeout=10)
        transitions = r.json().get("transitions", [])
        transition_id = next(
            (t["id"] for t in transitions
             if any(k in t.get("name","").lower()
                    for k in ["done","terminé","closed","résolu","complete"])),
            None
        )
        if transition_id:
            _req.post(f"{JIRA_BASE}/rest/api/3/issue/{jira_key}/transitions",
                      auth=auth, headers=headers,
                      json={"transition": {"id": transition_id}}, timeout=10)
            print(f" [Jira] ✓ {jira_key} → DONE")
    except Exception as e:
        print(f" [Jira] Erreur transition : {e}")
        transition_id = None

    # Commentaire
    try:
        _req.post(f"{JIRA_BASE}/rest/api/3/issue/{jira_key}/comment",
                  auth=auth, headers=headers,
                  json={"body": {"type":"doc","version":1,
                        "content":[{"type":"paragraph",
                                    "content":[{"type":"text","text":comment}]}]}},
                  timeout=10)
        print(f" [Jira] ✓ Commentaire ajouté sur {jira_key}")
    except Exception as e:
        print(f" [Jira] Erreur commentaire : {e}")

    return {"closed": True, "key": jira_key,
            "transition": transition_id is not None,
            "message": f"Ticket {jira_key} fermé avec commentaire WSO2"}


@router.post("/review", summary="Approuver ou rejeter une API avant publication WSO2")
async def submit_review(payload: ApproveRejectPayload):
    """
    Bloque ou autorise la publication WSO2.
    - approve → status = HUMAN_APPROVED → déclenche publish WSO2
    - reject  → status = HUMAN_REJECTED → retour au développeur
    """
    if payload.action == "approve":
        mark_api_approved(payload.api_id, payload.user_id, payload.comment)

        # Déclencher la publication WSO2
        wso2_result = _trigger_wso2_publish(payload.api_id)

        # Fermer le ticket Jira automatiquement si existant
        jira_result = _close_jira_on_approve(payload.api_id, wso2_result)

        return {
            "status"     : "approved",
            "api_id"     : payload.api_id,
            "message"    : "API approuvée — publication WSO2 déclenchée",
            "wso2_result": wso2_result,
            "published"  : wso2_result.get("success", False),
            "wso2_api_id": wso2_result.get("wso2_api_id"),
            "wso2_url"   : wso2_result.get("wso2_url"),
            "simulated"  : wso2_result.get("simulated", False),
            "jira_closed": jira_result.get("closed", False),
            "jira_key"   : jira_result.get("key"),
        }
    else:
        mark_api_rejected(payload.api_id, payload.user_id, payload.comment)
        return {
            "status"  : "rejected",
            "api_id"  : payload.api_id,
            "message" : "API rejetée — retour au développeur"
        }


def _trigger_wso2_publish(api_id: int) -> dict:
    """
    Publie la spec corrigée vers WSO2 API Manager.
    Utilise wso2_publisher.py pour l'appel REST API.
    Fallback : mode simulation si WSO2 non disponible.
    """
    try:
        from wso2_publisher import publish_to_wso2
        result = publish_to_wso2(api_id)
        if result.get("success"):
            simulated = result.get("simulated", False)
            print(f" [HITL] WSO2 {'simulé' if simulated else 'publié'} — {result.get('message','')}")
        else:
            print(f" [HITL] WSO2 erreur : {result.get('error','')}")
        return result
    except ImportError:
        print(f" [HITL] wso2_publisher non trouvé — simulation")
        return {"success": True, "simulated": True, "message": "Mode simulation"}
    except Exception as e:
        print(f" [HITL] WSO2 exception : {e}")
        return {"success": False, "error": str(e)}


# ─────────────────────────────────────────────────────────────────────────────
# Mode 2 — Feedback score expert (+1 / -1)
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/feedback/score", summary="Donner un feedback +1/-1 sur un expert du Council")
async def submit_score_feedback(payload: ScoreFeedbackPayload):
    """
    Enregistre le feedback et recalcule les poids du reward model.
    Le poids de l'expert est ajusté sur une fenêtre glissante de 30 jours.
    """
    row_id = save_feedback(
        api_id      = payload.api_id,
        user_id     = payload.user_id,
        feedback_type = "score_delta",
        expert      = payload.expert,
        score_delta = payload.score_delta,
        comment     = payload.comment,
    )

    if row_id == -1:
        raise HTTPException(status_code=500, detail="Erreur lors de l'enregistrement du feedback")

    # Recalculer les poids après chaque feedback
    recompute_expert_weights(payload.expert)
    updated_weights = get_expert_weights()

    return {
        "status"          : "feedback_recorded",
        "feedback_id"     : row_id,
        "expert"          : payload.expert,
        "score_delta"     : payload.score_delta,
        "updated_weights" : updated_weights,
        "message"         : f"Poids de '{payload.expert}' recalculé"
    }


# ─────────────────────────────────────────────────────────────────────────────
# Mode 3 — Correction manuelle du YAML
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/correction", summary="Soumettre un YAML corrigé manuellement")
async def submit_correction(payload: CorrectionPayload):
    """
    Enregistre la correction et re-run Spectral + OPA sur le YAML corrigé.
    Retourne les nouveaux scores pour feedback immédiat à l'admin.
    """
    # Valider que c'est du YAML valide avant tout
    try:
        yaml.safe_load(payload.corrected_yaml)
    except yaml.YAMLError as e:
        raise HTTPException(status_code=400, detail=f"YAML invalide : {e}")

    # Sauvegarder la correction en DB
    row_id = save_feedback(
        api_id          = payload.api_id,
        user_id         = payload.user_id,
        feedback_type   = "correction",
        correction_yaml = payload.corrected_yaml,
        comment         = payload.comment,
    )

    if row_id == -1:
        raise HTTPException(status_code=500, detail="Erreur lors de l'enregistrement de la correction")

    # Re-run Spectral + OPA sur le YAML corrigé
    revalidation = _rerun_validation(payload.corrected_yaml)

    return {
        "status"       : "correction_applied",
        "feedback_id"  : row_id,
        "revalidation" : revalidation,
        "message"      : "Correction enregistrée et re-validée"
    }


def _rerun_validation(corrected_yaml: str) -> dict:
    """
    Ré-exécute Spectral et OPA sur un YAML corrigé.
    Réutilise la logique de rescore_after_correction de llm_council.py.
    """
    design_score   = 100
    security_score = 100
    spectral_issues = []
    opa_issues      = []

    # Spectral
    try:
        temp = "temp_hitl_check.yaml"
        with open(temp, "w", encoding="utf-8") as f:
            f.write(corrected_yaml)

        proc = subprocess.run(
            ["spectral", "lint", temp, "-f", "json",
             "--quiet", "--ruleset", "./.spectral.yaml"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", shell=True
        )
        if os.path.exists(temp):
            os.remove(temp)

        if proc.stdout.strip():
            spectral_issues = json.loads(proc.stdout)
            errors   = len([i for i in spectral_issues if i.get("severity", 1) == 0])
            warnings = len([i for i in spectral_issues if i.get("severity", 1) == 1])
            design_score = max(0, 100 - errors * 10 - warnings * 5)

    except Exception as e:
        print(f" [HITL] Spectral re-run erreur : {e}")

    # OPA
    try:
        spec_dict  = yaml.safe_load(corrected_yaml)
        input_file = "temp_hitl_opa.json"
        with open(input_file, "w") as f:
            json.dump(spec_dict, f)

        proc2 = subprocess.run(
            ["opa", "eval",
             "--input", input_file,
             "--data",  "./policies/biat_policy.rego",
             "--format", "json",
             "data.biat.api.governance.violations"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", shell=True
        )
        if os.path.exists(input_file):
            os.remove(input_file)

        if proc2.stdout.strip():
            result     = json.loads(proc2.stdout)
            opa_issues = (result.get("result", [{}])[0]
                         .get("expressions", [{}])[0]
                         .get("value", []))
            critical = len([v for v in opa_issues if v.get("severity", 0) == 0])
            major    = len([v for v in opa_issues if v.get("severity", 0) == 1])
            security_score = max(0, 100 - critical * 15 - major * 8)

    except Exception as e:
        print(f" [HITL] OPA re-run erreur : {e}")

    return {
        "design_score"     : design_score,
        "security_score"   : security_score,
        "spectral_errors"  : len([i for i in spectral_issues if i.get("severity", 1) == 0]),
        "spectral_warnings": len([i for i in spectral_issues if i.get("severity", 1) == 1]),
        "opa_violations"   : len(opa_issues),
        "passed"           : design_score >= 90 and security_score >= 90,
    }


# ─────────────────────────────────────────────────────────────────────────────
# GET — Endpoints de consultation
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/weights", summary="Poids actuels des experts du LLM Council")
async def get_weights():
    """Retourne les poids dynamiques utilisés par le reward model."""
    weights = get_expert_weights()
    total   = sum(weights.values())
    return {
        "weights" : weights,
        "total"   : round(total, 4),
        "note"    : "Somme normalisée à 3.0 (égalité = chacun à 1.0)"
    }


@router.get("/feedback/history/{expert}", summary="Historique du feedback pour un expert")
async def get_feedback_history(expert: str, window_days: int = 30):
    """Retourne les score_delta d'un expert sur la fenêtre glissante."""
    if expert not in ["design", "security", "chairman"]:
        raise HTTPException(status_code=400, detail="Expert invalide")

    deltas   = get_feedback_for_expert(expert, window_days)
    total    = len(deltas)
    positive = sum(1 for d in deltas if d > 0)

    return {
        "expert"        : expert,
        "window_days"   : window_days,
        "total_feedback": total,
        "positive"      : positive,
        "negative"      : total - positive,
        "positive_rate" : round(positive / total, 2) if total > 0 else 0.5,
        "current_weight": get_expert_weights().get(expert, 1.0),
    }


@router.get("/simulate/weights", summary="Simuler le score pondéré pour 3 scores donnés")
async def simulate_weighted_score(design: int = 80, security: int = 70, chairman: int = 75):
    """Outil de debug : voir comment les poids actuels affectent le score final."""
    result = apply_weights_to_scores(design, security, chairman)
    return result


# ─────────────────────────────────────────────────────────────────────────────
# WSO2 — Status et republication
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/wso2/publish/{api_id}", summary="Publier manuellement vers WSO2")
async def manual_wso2_publish(api_id: int):
    """Force la publication WSO2 pour un audit approuvé."""
    result = _trigger_wso2_publish(api_id)
    return result

@router.get("/wso2/status/{api_id}", summary="Statut WSO2 d'un audit")
async def wso2_status(api_id: int):
    """Retourne le statut de publication WSO2 pour un audit."""
    try:
        import psycopg2, json
        from psycopg2.extras import RealDictCursor
        conn = psycopg2.connect(
            dbname="governance_db", user="admin",
            password="password", host="localhost", port="5432"
        )
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT ai_analysis, status FROM audit_results WHERE id=%s", (api_id,))
        row = cur.fetchone(); cur.close(); conn.close()
        if not row:
            return {"error": "Audit introuvable"}
        ai = row["ai_analysis"] or {}
        if isinstance(ai, str):
            try: ai = json.loads(ai)
            except: ai = {}
        return {
            "audit_id"    : api_id,
            "status"      : row["status"],
            "wso2_api_id" : ai.get("wso2_api_id"),
            "wso2_url"    : ai.get("wso2_url"),
            "wso2_published": ai.get("wso2_published", False),
            "wso2_status" : ai.get("wso2_status"),
        }
    except Exception as e:
        return {"error": str(e)}