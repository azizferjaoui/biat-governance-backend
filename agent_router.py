"""
agent_router.py — Agent IA BIAT Governance
Jira : 2 modes — direct REST API ou via n8n webhook
"""
from fastapi import APIRouter
from pydantic import BaseModel
import requests, os, json, psycopg2
from psycopg2.extras import RealDictCursor

router = APIRouter(prefix="/agent", tags=["AI Agent"])

try:
    from groq_config import GROQ_API_KEY, GROQ_MODEL
except ImportError:
    GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
    GROQ_MODEL   = "llama-3.3-70b-versatile"

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

# ── Jira config ────────────────────────────────────────────────────────────
JIRA_BASE  = os.getenv("JIRA_BASE_URL", "https://ferjaouiaziz.atlassian.net")   # https://ton-org.atlassian.net
JIRA_EMAIL = os.getenv("JIRA_EMAIL",    "ferjaouiaziz@gmail.com")   # email@biat.com.tn
JIRA_TOKEN = os.getenv("JIRA_TOKEN",    "ATATT3xFfGF0vT40vadnc2qJK4QisVuV8rRMsy__kjKqjJPVf2Ih_gf7ZNn6sU5LQoI7uY_SZoHq-ucqrWi-s--qEPJFyXs3g8xcBp3yHWmAinF7b8vXvG2v7HvfJy_mle_ZecnIqmqpKCehPOxiYzy2HLqoar8RgMw-ypa0oMaPFPUEJtmznqU=521E19FC")   # ATATT3xFf...
JIRA_PROJ  = os.getenv("JIRA_PROJECT",  "SCRUM")

# ── n8n webhook config ─────────────────────────────────────────────────────
N8N_WEBHOOK = os.getenv("N8N_WEBHOOK", "http://localhost:5678/webhook/biat-governance")

DB_CONFIG = {
    "dbname": "governance_db", "user": "admin",
    "password": "password", "host": "localhost", "port": "5432"
}


# ── Modèles ────────────────────────────────────────────────────────────────
class ChatRequest(BaseModel):
    message : str
    context : str
    history : list = []
    audit   : dict | None = None
    mode    : str  = "chat"

class JiraRequest(BaseModel):
    audit_id   : int | None = None
    title      : str
    priority   : str = "High"
    description: str
    via_n8n    : bool = False   # True = passer par n8n, False = API directe


# ── DB helpers ─────────────────────────────────────────────────────────────
def get_audit_by_id(audit_id: int):
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("""
            SELECT id, spec_id, status, score, issues_count,
                   issues_detail, ai_analysis, timestamp
            FROM audit_results WHERE id = %s
        """, (audit_id,))
        row = cur.fetchone()
        cur.close(); conn.close()
        if not row: return None
        r = dict(row)
        for f in ['issues_detail','ai_analysis']:
            if isinstance(r.get(f), str):
                try: r[f] = json.loads(r[f])
                except: pass
        return r
    except Exception as e:
        print(f" [Agent] DB error: {e}")
        return None

def get_recent_audits(limit=50):
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("""SELECT id, spec_id, status, score, issues_count, timestamp
                       FROM audit_results ORDER BY timestamp DESC LIMIT %s""", (limit,))
        rows = cur.fetchall()
        cur.close(); conn.close()
        return [dict(r) for r in rows]
    except: return []

def get_previous_audit(spec_id, exclude_id):
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("""SELECT id, spec_id, status, score, issues_count,
                              issues_detail, ai_analysis, timestamp
                       FROM audit_results WHERE spec_id=%s AND id!=%s
                       ORDER BY timestamp DESC LIMIT 1""", (spec_id, exclude_id))
        row = cur.fetchone()
        cur.close(); conn.close()
        if not row: return None
        r = dict(row)
        for f in ['issues_detail','ai_analysis']:
            if isinstance(r.get(f), str):
                try: r[f] = json.loads(r[f])
                except: pass
        return r
    except: return None


# ── Groq call ──────────────────────────────────────────────────────────────
def groq_call(messages, max_tokens=1000):
    try:
        r = requests.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {GROQ_API_KEY}",
                     "Content-Type": "application/json"},
            json={"model": GROQ_MODEL, "messages": messages,
                  "max_tokens": max_tokens, "temperature": 0.3},
            timeout=30
        )
        data = r.json()
        if "choices" not in data:
            return f"Erreur Groq : {data.get('error',{}).get('message','Inconnue')}"
        return data["choices"][0]["message"]["content"]
    except Exception as e:
        return f"Erreur agent : {str(e)}"


# ── System context ─────────────────────────────────────────────────────────
def build_context(base_ctx, audit, mode):
    ctx = base_ctx + "\n\n"
    if audit:
        issues = audit.get('issues_detail', [])
        if isinstance(issues, list) and issues:
            ctx += f"VIOLATIONS ({len(issues)}) :\n"
            for i in issues[:15]:
                ctx += f"  [{i.get('severity',1)==0 and 'ERROR' or 'WARN'}] [{i.get('code','')}] {i.get('message','')}\n"
        ai = audit.get('ai_analysis', {})
        if ai:
            ctx += f"\nMoE : RL={ai.get('rl_final_score','N/A')} | "
            ia = ai.get('ia_eval', {})
            if ia:
                ctx += f"Design={ia.get('design_score')} Security={ia.get('security_score')} BIAT={ia.get('chairman_score')}\n"

    if mode == "fix":
        ctx += "\nRetourne UNIQUEMENT ce JSON : {\"fixes\":[{\"line\":N,\"violation\":\"...\",\"before\":\"...\",\"after\":\"...\",\"reason\":\"...\"}]}"
    elif mode == "explain":
        ctx += "\nExplique chaque violation : pourquoi c'est un problème + comment corriger (Microsoft REST / BIAT guideline)."
    elif mode == "compare":
        ctx += "\nAnalyse les différences : score delta, violations nouvelles vs résolues, recommandation."
    elif mode == "report":
        ctx += "\nGénère un rapport : Résumé | Scores | Violations critiques | Corrections | Recommandation."
    else:
        ctx += """
ACTIONS DISPONIBLES (réponds UNIQUEMENT avec le JSON exact, rien d'autre) :
- Créer ticket Jira  → {"action":"create_jira","title":"[BIAT-GOV] spec — Score X%","priority":"High","description":"..."}
- Fermer ticket Jira → {"action":"close_jira","jira_key":"SCRUM-X"}
- Approuver audit    → {"action":"approve"}
- Rejeter audit      → {"action":"reject"}
- Voir YAML corrigé  → {"action":"show_yaml"}
Pour toute autre question, réponds normalement en texte français."""
    return ctx


# ══ ENDPOINTS ════════════════════════════════════════════════════════════════



@router.get("/result/{audit_id}", summary="Récupérer un audit par ID")
async def get_audit_result(audit_id: int):
    """Retourne les données complètes d'un audit."""
    audit = get_audit_by_id(audit_id)
    if not audit:
        return {"error": "Audit non trouvé"}
    return audit

@router.post("/chat")
async def agent_chat(req: ChatRequest):
    messages = [{"role": "system", "content": build_context(req.context, req.audit, req.mode)}]
    for msg in req.history[-8:]:
        messages.append({"role": msg["role"], "content": msg["content"]})
    messages.append({"role": "user", "content": req.message})
    response = groq_call(messages, 1200)
    actions = []
    try:
        import re
        m = re.search(r'\{.*"action".*\}', response, re.DOTALL)
        if m: actions = [json.loads(m.group())]
    except: pass
    return {"response": response, "type": "actions" if actions else "text", "actions": actions}


@router.get("/explain/{audit_id}")
async def explain_violations(audit_id: int):
    audit = get_audit_by_id(audit_id)
    if not audit: return {"response": "Audit introuvable.", "type": "text"}
    issues = audit.get('issues_detail', [])
    violations_text = "\n".join([
        f"L{i.get('range',{}).get('start',{}).get('line','?')} [{i.get('code','')}] {i.get('message','')}"
        for i in (issues or [])[:20]
    ])
    messages = [
        {"role": "system", "content": f"Expert API BIAT. Spec: {audit.get('spec_id')} | Score: {audit.get('score')}/100"},
        {"role": "user",   "content": f"Explique ces violations selon Microsoft REST et BIAT WSO2 :\n{violations_text}"}
    ]
    return {"response": groq_call(messages, 1500), "type": "explanation"}


@router.get("/fix/{audit_id}")
async def fix_violations(audit_id: int):
    audit = get_audit_by_id(audit_id)
    if not audit: return {"error": "Audit introuvable"}
    issues = audit.get('issues_detail', []) or []
    issues_text = "\n".join([
        f"Line {i.get('range',{}).get('start',{}).get('line','?')}: [{i.get('code','')}] {i.get('message','')}"
        for i in issues[:10]
    ])
    messages = [
        {"role": "system", "content": 'Retourne UNIQUEMENT JSON valide : {"fixes":[{"line":N,"violation":"...","before":"...","after":"...","reason":"..."}]}'},
        {"role": "user",   "content": f"Corrections ligne par ligne :\n{issues_text}"}
    ]
    raw = groq_call(messages, 1200)
    try:
        import re
        m = re.search(r'\{.*\}', raw, re.DOTALL)
        data = json.loads(m.group()) if m else {"fixes": []}
        return {"fixes": data.get("fixes", []), "type": "fixes"}
    except:
        return {"fixes": [], "type": "fixes", "raw": raw}


@router.get("/compare/{audit_id}")
async def compare_with_previous(audit_id: int):
    current = get_audit_by_id(audit_id)
    if not current: return {"response": "Audit introuvable.", "type": "text"}
    previous = get_previous_audit(current['spec_id'], audit_id)
    if not previous:
        return {"response": f"Aucune version précédente pour {current['spec_id']}.", "type": "text"}
    delta = (current.get('score') or 0) - (previous.get('score') or 0)
    curr_codes = set(i.get('code','') for i in (current.get('issues_detail') or []))
    prev_codes = set(i.get('code','') for i in (previous.get('issues_detail') or []))
    messages = [
        {"role": "system", "content": "Expert BIAT Governance. Analyse la comparaison."},
        {"role": "user",   "content": f"Version actuelle #{current['id']} : score={current.get('score')} violations={current.get('issues_count')}\nVersion précédente #{previous['id']} : score={previous.get('score')} violations={previous.get('issues_count')}\nDelta: {delta:+d} pts\nNouvelles violations: {list(curr_codes-prev_codes)[:5]}\nCorrigées: {list(prev_codes-curr_codes)[:5]}\nDonne une analyse claire."}
    ]
    return {
        "response": groq_call(messages, 800),
        "type": "compare",
        "score_delta": delta,
        "current_score": current.get('score'),
        "previous_score": previous.get('score'),
        "current_id": audit_id,
        "previous_id": previous['id'],
        "new_violations": list(curr_codes - prev_codes),
        "fixed_violations": list(prev_codes - curr_codes),
    }


@router.get("/report-text/{audit_id}")
async def generate_report(audit_id: int):
    audit = get_audit_by_id(audit_id)
    if not audit: return {"response": "Audit introuvable.", "type": "text"}
    ai    = audit.get('ai_analysis', {}) or {}
    ia    = ai.get('ia_eval', {}) or {}
    issues= audit.get('issues_detail', []) or []
    critical = [i for i in issues if i.get('severity',1) == 0]
    messages = [
        {"role": "system", "content": "Expert BIAT Governance. Génère un rapport professionnel."},
        {"role": "user",   "content": f"Rapport pour {audit.get('spec_id')} :\nStatut: {audit.get('status')} | Score Spectral: {audit.get('score')}/100 | Score RL: {ai.get('rl_final_score','N/A')}/100\nDesign: {ia.get('design_score','N/A')} | Security: {ia.get('security_score','N/A')} | BIAT: {ia.get('chairman_score','N/A')}\nViolations critiques: {len(critical)} | Total: {audit.get('issues_count',0)}\nStructure: Résumé | Scores | Violations critiques | Corrections | Recommandation"}
    ]
    return {"response": groq_call(messages, 1500), "type": "report"}


@router.get("/alerts")
async def get_alerts(threshold: int = 60):
    results = get_recent_audits(50)
    alerts  = []
    for r in results:
        score  = r.get('score') or 0
        status = r.get('status', '')
        if score < threshold and status == 'FAILED':
            alerts.append({
                "type": "low_score", "severity": "high" if score < 40 else "medium",
                "audit_id": r['id'], "spec_id": r['spec_id'], "score": score,
                "message": f"Score critique {score}% — correction requise",
                "action": "review"
            })
        elif status in ('FAILED', 'PENDING'):
            alerts.append({
                "type": "pending_hitl", "severity": "medium",
                "audit_id": r['id'], "spec_id": r['spec_id'], "score": score,
                "message": "En attente de validation HITL",
                "action": "approve_or_reject"
            })
    summary = ""
    if alerts:
        messages = [
            {"role": "system", "content": "Assistant BIAT. Résume les alertes en 2 phrases."},
            {"role": "user",   "content": f"{len(alerts)} alertes : {json.dumps(alerts[:5])}"}
        ]
        summary = groq_call(messages, 300)
    return {"alerts": alerts[:20], "count": len(alerts), "summary": summary, "type": "alerts"}


# ══ JIRA — 2 modes ══════════════════════════════════════════════════════════

@router.post("/jira/create")
async def create_jira_ticket(req: JiraRequest):
    """
    2 modes :
    - via_n8n=False (défaut) : appel direct Jira REST API
    - via_n8n=True           : envoie au webhook n8n qui crée le ticket
    """

    # ── Mode n8n ──────────────────────────────────────────────────────────
    if req.via_n8n:
        try:
            payload = {
                "spec_id"    : req.title,
                "score"      : 0,
                "issues_count": 0,
                "status"     : "FAILED",
                "priority"   : req.priority,
                "description": req.description,
                "audit_id"   : req.audit_id,
                "source"     : "agent_ia"
            }
            # Enrichir avec les données de l'audit si disponible
            if req.audit_id:
                audit = get_audit_by_id(req.audit_id)
                if audit:
                    payload.update({
                        "spec_id"    : audit.get('spec_id', req.title),
                        "score"      : audit.get('score', 0),
                        "issues_count": audit.get('issues_count', 0),
                        "status"     : audit.get('status', 'FAILED'),
                    })

            r = requests.post(N8N_WEBHOOK, json=payload, timeout=10)
            print(f" [Jira/n8n] Webhook appelé → HTTP {r.status_code}")
            return {"status": "sent_to_n8n", "webhook": N8N_WEBHOOK,
                    "message": "Ticket envoyé à n8n pour traitement"}
        except Exception as e:
            return {"error": str(e), "status": "n8n_failed"}

    # ── Mode direct Jira REST API ─────────────────────────────────────────
    if not JIRA_BASE or not JIRA_TOKEN:
        return {
            "error"  : "Jira non configuré",
            "status" : "skipped",
            "message": "Configurer JIRA_BASE_URL, JIRA_EMAIL, JIRA_TOKEN dans agent_router.py"
        }

    priority_map = {"Critical":"Highest","High":"High","Medium":"Medium","Low":"Low"}
    payload = {
        "fields": {
            "project"    : {"key": JIRA_PROJ},
            "summary"    : req.title,
            "description": {
                "type": "doc", "version": 1,
                "content": [{"type":"paragraph",
                             "content":[{"type":"text","text":req.description}]}]
            },
            "issuetype": {"name": "Task"},
        }
    }
    try:
        r    = requests.post(f"{JIRA_BASE}/rest/api/3/issue",
                             auth=(JIRA_EMAIL, JIRA_TOKEN),
                             headers={"Content-Type":"application/json"},
                             json=payload, timeout=15)
        data = r.json()
        print(f" [Jira] Response: {data}")

        # Vérifier les erreurs Jira
        if "errors" in data or "errorMessages" in data:
            return {"error": str(data), "status": "jira_error",
                    "detail": data.get("errors", data.get("errorMessages", {}))}

        key = data.get("key", "")
        if not key:
            return {"error": "Jira n'a pas retourné de clé", "raw": data, "status": "failed"}

        url = f"{JIRA_BASE}/browse/{key}"
        print(f" [Jira] Ticket créé : {key}")
        return {"key": key, "url": url, "status": "created",
                "message": f"Ticket {key} créé avec succès"}
    except Exception as e:
        return {"error": str(e), "status": "failed"}


# ══ JIRA — Fermeture intelligente ═══════════════════════════════════════════

class JiraCloseRequest(BaseModel):
    jira_key   : str          # ex: SCRUM-5
    audit_id   : int | None = None
    action     : str = "done"  # done | in_progress | reject
    comment    : str = ""


@router.post("/jira/close")
async def close_jira_ticket(req: JiraCloseRequest):
    """
    Ferme ou met à jour un ticket Jira depuis l'admin ou l'agent IA.
    action : done        → transition vers DONE
             in_progress → transition vers IN PROGRESS
             reject      → ajouter un commentaire + rester ouvert
    """
    if not JIRA_BASE or not JIRA_TOKEN:
        return {"error": "Jira non configuré", "status": "skipped"}

    headers = {"Content-Type": "application/json"}
    auth    = (JIRA_EMAIL, JIRA_TOKEN)

    # 1. Récupérer les transitions disponibles
    try:
        r = requests.get(
            f"{JIRA_BASE}/rest/api/3/issue/{req.jira_key}/transitions",
            auth=auth, headers=headers, timeout=10
        )
        transitions = r.json().get("transitions", [])
    except Exception as e:
        return {"error": str(e), "status": "failed"}

    # 2. Trouver la transition cible
    target_names = {
        "done"       : ["done", "terminé", "closed", "résolu", "complete"],
        "in_progress": ["in progress", "en cours", "progress"],
        "reject"     : []  # pas de transition — juste un commentaire
    }

    transition_id = None
    for t in transitions:
        t_name = t.get("name", "").lower()
        for keyword in target_names.get(req.action, []):
            if keyword in t_name:
                transition_id = t.get("id")
                break
        if transition_id: break

    # 3. Appliquer la transition si trouvée
    if transition_id and req.action != "reject":
        try:
            requests.post(
                f"{JIRA_BASE}/rest/api/3/issue/{req.jira_key}/transitions",
                auth=auth, headers=headers,
                json={"transition": {"id": transition_id}},
                timeout=10
            )
            print(f" [Jira] {req.jira_key} → {req.action}")
        except Exception as e:
            return {"error": str(e), "status": "failed"}

    # 4. Ajouter un commentaire si fourni
    comment_text = req.comment or {
        "done"       : "Ticket fermé automatiquement — API approuvée par l'admin BIAT et publiée sur WSO2.",
        "in_progress": "Ticket en cours — corrections appliquées par le MoE Council BIAT.",
        "reject"     : f"Ticket maintenu ouvert — spec rejetée par l'admin BIAT. {req.comment}"
    }.get(req.action, req.comment)

    if comment_text:
        try:
            requests.post(
                f"{JIRA_BASE}/rest/api/3/issue/{req.jira_key}/comment",
                auth=auth, headers=headers,
                json={"body": {
                    "type": "doc", "version": 1,
                    "content": [{"type": "paragraph",
                                 "content": [{"type": "text", "text": comment_text}]}]
                }},
                timeout=10
            )
        except: pass

    return {
        "key"   : req.jira_key,
        "action": req.action,
        "status": "updated",
        "url"   : f"{JIRA_BASE}/browse/{req.jira_key}",
        "message": f"Ticket {req.jira_key} → {req.action}"
    }


@router.get("/jira/status/{jira_key}")
async def get_jira_ticket_status(jira_key: str):
    """Récupère le statut actuel d'un ticket Jira."""
    if not JIRA_BASE or not JIRA_TOKEN:
        return {"error": "Jira non configuré"}
    try:
        r    = requests.get(
            f"{JIRA_BASE}/rest/api/3/issue/{jira_key}",
            auth=(JIRA_EMAIL, JIRA_TOKEN),
            headers={"Content-Type": "application/json"},
            timeout=10
        )
        data = r.json()
        fields = data.get("fields", {})
        return {
            "key"    : jira_key,
            "summary": fields.get("summary", ""),
            "status" : fields.get("status", {}).get("name", ""),
            "priority": fields.get("priority", {}).get("name", ""),
            "url"    : f"{JIRA_BASE}/browse/{jira_key}"
        }
    except Exception as e:
        return {"error": str(e)}


class JiraFindCloseRequest(BaseModel):
    audit_id : int | None = None
    spec_id  : str
    action   : str = "done"
    comment  : str = ""


@router.post("/jira/find-and-close")
async def find_and_close_jira(req: JiraFindCloseRequest):
    """Cherche le ticket Jira le plus récent pour ce spec_id et le ferme."""
    if not JIRA_BASE or not JIRA_TOKEN:
        return {"error": "Jira non configuré", "status": "skipped"}

    headers = {"Content-Type": "application/json",
               "Accept": "application/json"}
    auth    = (JIRA_EMAIL, JIRA_TOKEN)

    # Chercher les tickets avec ce spec_id dans le summary
    search_query = f'project = {JIRA_PROJ} AND summary ~ "{req.spec_id}" ORDER BY created DESC'
    try:
        r = requests.get(
            f"{JIRA_BASE}/rest/api/3/search",
            auth=auth,
            params={"jql": search_query, "maxResults": 1,
                    "fields": "summary,status,key"},
            timeout=10
        )
        data   = r.json()
        issues = data.get("issues", [])
        if not issues:
            return {"status": "not_found",
                    "message": f"Aucun ticket trouvé pour {req.spec_id}"}

        jira_key = issues[0]["key"]
        print(f" [Jira] Ticket trouvé : {jira_key}")

        # Récupérer les transitions
        r2 = requests.get(
            f"{JIRA_BASE}/rest/api/3/issue/{jira_key}/transitions",
            auth=auth, timeout=10
        )
        transitions = r2.json().get("transitions", [])
        transition_id = None
        for t in transitions:
            if any(k in t.get("name","").lower()
                   for k in ["done","terminé","closed","résolu","complete"]):
                transition_id = t.get("id")
                break

        # Appliquer la transition
        if transition_id:
            requests.post(
                f"{JIRA_BASE}/rest/api/3/issue/{jira_key}/transitions",
                auth=auth, headers=headers,
                json={"transition": {"id": transition_id}},
                timeout=10
            )

        # Ajouter un commentaire
        comment = req.comment or f"Ticket fermé par l'admin BIAT depuis l'interface Governance."
        requests.post(
            f"{JIRA_BASE}/rest/api/3/issue/{jira_key}/comment",
            auth=auth, headers=headers,
            json={"body": {
                "type": "doc", "version": 1,
                "content": [{"type": "paragraph",
                             "content": [{"type": "text", "text": comment}]}]
            }}, timeout=10
        )

        return {
            "key"    : jira_key,
            "status" : "updated",
            "action" : req.action,
            "url"    : f"{JIRA_BASE}/browse/{jira_key}",
            "message": f"Ticket {jira_key} fermé avec succès"
        }
    except Exception as e:
        return {"error": str(e), "status": "failed"}


# ══ TESTING — Dredd + Schemathesis results ════════════════════════════════════

@router.get("/testing/{audit_id}")
async def get_testing_results(audit_id: int):
    """Retourne les résultats Dredd + Schemathesis pour un audit."""
    audit = get_audit_by_id(audit_id)
    if not audit:
        return {"error": "Audit introuvable"}

    ai = audit.get('ai_analysis', {}) or {}
    testing = ai.get('testing_pipeline', {})

    if not testing:
        return {
            "audit_id": audit_id,
            "status"  : "not_tested",
            "message" : "Aucun test exécuté pour cet audit"
        }

    return {
        "audit_id"   : audit_id,
        "spec_id"    : audit.get('spec_id'),
        "status"     : testing.get('status'),
        "summary"    : testing.get('summary', {}),
        "dredd"      : testing.get('dredd', {}),
        "schemathesis": testing.get('schemathesis', {}),
    }


@router.post("/testing/run/{audit_id}")
async def run_tests_for_audit(audit_id: int):
    """Relance les tests Dredd + Schemathesis pour un audit existant."""
    from testing_engine import run_test_pipeline
    audit = get_audit_by_id(audit_id)
    if not audit:
        return {"error": "Audit introuvable"}

    ai = audit.get('ai_analysis', {}) or {}
    yaml_content = ai.get('corrected_yaml', '')

    if not yaml_content:
        return {"error": "Pas de YAML corrigé disponible pour cet audit"}

    results = run_test_pipeline(yaml_content, audit.get('spec_id', 'unknown'))

    # Sauvegarder en DB
    if ai:
        ai['testing_pipeline'] = results.get('testing_pipeline', {})
        ai['tests_status']     = results.get('testing_pipeline', {}).get('status')
        try:
            conn = psycopg2.connect(**DB_CONFIG)
            cur  = conn.cursor()
            cur.execute("UPDATE audit_results SET ai_analysis=%s WHERE id=%s",
                        (json.dumps(ai), audit_id))
            conn.commit(); cur.close(); conn.close()
        except Exception as e:
            print(f" [Testing] DB error: {e}")

    return results


# ── LLM Discovery — Benchmark et modèle actif ──────────────────────────────

@router.get("/llm/models", summary="Modèles LLM disponibles et benchmarkés")
async def get_llm_models():
    """Retourne tous les modèles benchmarkés avec leurs scores."""
    try:
        import psycopg2
        from psycopg2.extras import RealDictCursor
        conn = psycopg2.connect(
            dbname="governance_db", user="admin",
            password="password", host="localhost", port="5432"
        )
        cur = conn.cursor(cursor_factory=RealDictCursor)
        # Ajouter colonnes throughput si elles existent
        try:
            cur.execute("""
                SELECT model_id, score, response_ms, yaml_quality,
                       is_active, is_new, tested_at, notes,
                       COALESCE(throughput_tps, 0) as throughput_tps,
                       COALESCE(completion_tokens, 0) as completion_tokens
                FROM llm_benchmark
                ORDER BY score DESC, response_ms ASC
            """)
        except Exception:
            cur.execute("""
                SELECT model_id, score, response_ms, yaml_quality,
                       is_active, is_new, tested_at, notes,
                       0 as throughput_tps, 0 as completion_tokens
                FROM llm_benchmark
                ORDER BY score DESC
            """)
        models = [dict(r) for r in cur.fetchall()]

        cur.execute("""
            SELECT event, model_id, details, created_at
            FROM llm_discovery_log
            ORDER BY created_at DESC LIMIT 10
        """)
        logs = [dict(r) for r in cur.fetchall()]
        cur.close(); conn.close()
        return {"models": models, "recent_events": logs}
    except Exception as e:
        return {"models": [], "recent_events": [], "error": str(e)}


@router.post("/llm/discover", summary="Lancer un cycle de découverte maintenant")
async def trigger_discovery():
    """Force un cycle de découverte et benchmark immédiat."""
    import subprocess, sys
    try:
        subprocess.Popen(
            [sys.executable, "llm_discovery.py", "--now"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        return {"status": "started", "message": "Cycle de découverte lancé en arrière-plan"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.get("/llm/active", summary="Modèle LLM actuellement actif")
async def get_active_model():
    """Retourne le modèle LLM actuellement utilisé."""
    import json, os
    config_path = os.path.join(os.path.dirname(__file__), "llm_config.json")
    try:
        if os.path.exists(config_path):
            with open(config_path) as f:
                cfg = json.load(f)
            return {"model": cfg.get("active_model"), "auto_selected": cfg.get("auto_selected"), "updated_at": cfg.get("updated_at")}
    except:
        pass
    return {"model": "openai/gpt-oss-120b", "auto_selected": False}


@router.post("/recorrect/{audit_id}", summary="Recorriger le YAML avec les violations Schemathesis")
async def recorrect_yaml(audit_id: int):
    """
    Renvoie le YAML corrigé au MoE en injectant les violations
    Schemathesis comme contexte pour une correction plus précise.
    """
    import psycopg2, json, requests as _req
    from psycopg2.extras import RealDictCursor

    GROQ_API_KEY = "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"
    GROQ_BASE    = "https://api.groq.com/openai/v1"

    try:
        conn = psycopg2.connect(
            dbname="governance_db", user="admin",
            password="password", host="localhost", port="5432"
        )
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT * FROM audit_results WHERE id = %s", (audit_id,))
        audit = cur.fetchone()
        cur.close(); conn.close()

        if not audit:
            return {"error": "Audit non trouvé"}

        ai = audit.get("ai_analysis") or {}
        if isinstance(ai, str):
            try: ai = json.loads(ai)
            except: ai = {}

        corrected_yaml = ai.get("corrected_yaml", "")
        testing        = ai.get("testing_pipeline", {}) or {}
        summary        = testing.get("summary", {}) or {}

        # Chercher les violations dans tous les emplacements possibles
        failures = (
            summary.get("all_failures") or
            testing.get("schemathesis", {}).get("failures") or
            []
        )

        # Si pas de failures explicites, construire depuis les données disponibles
        if not failures and testing.get("schemathesis", {}).get("failed_count", 0) > 0:
            failures = [{"endpoint": "Schema validation", "message": "Contraintes manquantes détectées par Schemathesis"}]

        print(f" [Recorrect] audit={audit_id} yaml={'OK' if corrected_yaml else 'MANQUANT'} failures={len(failures)}")

        if not corrected_yaml:
            return {"error": "Pas de YAML corrigé disponible"}

        # Construire le contexte des violations
        violations_text = ""
        if failures:
            violations_text = "\n\nVIOLATIONS SCHEMATHESIS DÉTECTÉES (à corriger) :\n"
            for f in failures[:10]:
                ep  = f.get("endpoint") or f.get("schema", "?")
                msg = f.get("message", "")
                violations_text += f"- {ep} : {msg}\n"

        prompt = f"""Tu es un expert API bancaire BIAT.
Le YAML suivant a été corrigé mais des violations Schemathesis subsistent.
Corrige UNIQUEMENT ces violations en ajoutant les contraintes manquantes.
Retourne UNIQUEMENT le YAML complet corrigé, rien d'autre.
{violations_text}

YAML à améliorer :
{corrected_yaml}

Instructions :
- Ajouter maxLength sur toutes les propriétés string (ex: maxLength: 255)
- Ajouter minimum: 0 et maximum approprié sur tous les numbers/integers
- Ne pas modifier la structure existante
- Retourner le YAML complet"""

        # Appeler Groq
        import os
        config_path = os.path.join(os.path.dirname(__file__), "llm_config.json")
        model = "openai/gpt-oss-120b"
        try:
            with open(config_path) as f:
                model = json.load(f).get("active_model", model)
        except: pass

        # Utiliser le système de fallback automatique
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(__file__))
        from llm_fallback import groq_call_with_fallback

        fallback_result = groq_call_with_fallback(
            messages     = [{"role":"user","content":prompt}],
            max_tokens   = 2000,
            temperature  = 0.1,
            spec_content = corrected_yaml,
            preferred_model = model
        )

        if fallback_result["error"]:
            return {
                "error"       : fallback_result["error"],
                "attempts"    : fallback_result["attempts"],
                "fallback_used": fallback_result["fallback"]
            }

        model    = fallback_result["model_used"]  # modèle réellement utilisé
        new_yaml = fallback_result["content"]
        print(f" [Recorrect] Modèle utilisé: {model} | Fallback: {fallback_result['fallback']} | Tentatives: {fallback_result['attempts']}")

        # Nettoyer le YAML
        if "```yaml" in new_yaml:
            new_yaml = new_yaml.split("```yaml")[1].split("```")[0].strip()
        elif "```" in new_yaml:
            new_yaml = new_yaml.split("```")[1].split("```")[0].strip()

        # Relancer les tests sur le nouveau YAML
        import sys, os
        sys.path.insert(0, os.path.dirname(__file__))
        from testing_engine import run_test_pipeline
        test_result = run_test_pipeline(new_yaml, f"recorrected_#{audit_id}")

        # Sauvegarder en DB
        conn = psycopg2.connect(
            dbname="governance_db", user="admin",
            password="password", host="localhost", port="5432"
        )
        cur = conn.cursor()
        ai["corrected_yaml"]    = new_yaml
        ai["testing_pipeline"]  = test_result.get("testing_pipeline")
        ai["recorrected"]       = True
        ai["recorrect_cycles"]  = ai.get("recorrect_cycles", 0) + 1
        cur.execute(
            "UPDATE audit_results SET ai_analysis = %s WHERE id = %s",
            (json.dumps(ai), audit_id)
        )
        conn.commit(); cur.close(); conn.close()

        tp = test_result.get("testing_pipeline", {})
        return {
            "status"    : "recorrected",
            "audit_id"  : audit_id,
            "model"     : model,
            "violations_fixed": len(failures),
            "new_yaml"  : new_yaml,
            "testing"   : tp,
            "tests_passed": tp.get("status") == "TESTS_PASSED",
            "pass_rate" : tp.get("summary", {}).get("pass_rate", 0),
        }

    except Exception as e:
        return {"error": str(e)}


# ── Rapport PDF ────────────────────────────────────────────────────────────

@router.get("/report/{audit_id}", summary="Télécharger le rapport PDF d'un audit")
async def download_pdf_report(audit_id: int):
    """Génère et retourne un rapport PDF complet pour un audit."""
    from fastapi.responses import Response
    import psycopg2, json
    from psycopg2.extras import RealDictCursor

    try:
        conn = psycopg2.connect(
            dbname="governance_db", user="admin",
            password="password", host="localhost", port="5432"
        )
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT * FROM audit_results WHERE id = %s", (audit_id,))
        audit = cur.fetchone()
        cur.close(); conn.close()

        if not audit:
            return {"error": "Audit non trouvé"}

        audit_dict = dict(audit)
        # Parser ai_analysis si c'est une string
        ai = audit_dict.get('ai_analysis')
        if isinstance(ai, str):
            try: audit_dict['ai_analysis'] = json.loads(ai)
            except: audit_dict['ai_analysis'] = {}

        from pdf_report import generate_audit_pdf
        pdf_bytes = generate_audit_pdf(audit_dict)

        filename = f"rapport_audit_{audit_id}_{audit_dict.get('spec_id','?').replace('.yaml','').replace(' ','_')}.pdf"

        return Response(
            content     = pdf_bytes,
            media_type  = "application/pdf",
            headers     = {"Content-Disposition": f'attachment; filename="{filename}"'}
        )

    except Exception as e:
        return {"error": str(e)}


@router.get("/llm/fallback-status", summary="Statut du système de fallback LLM")
async def get_fallback_status():
    """Retourne le statut de disponibilité de chaque modèle."""
    try:
        from llm_fallback import get_fallback_status
        return get_fallback_status()
    except Exception as e:
        return {"error": str(e)}


@router.post("/llm/test-fallback", summary="Tester le fallback LLM")
async def test_fallback():
    """Lance un test rapide du système de fallback."""
    from llm_fallback import groq_call_with_fallback
    result = groq_call_with_fallback(
        messages=[{"role":"user","content":"Réponds juste: OK"}],
        max_tokens=10
    )
    return {
        "model_used"  : result["model_used"],
        "fallback_used": result["fallback"],
        "attempts"    : result["attempts"],
        "success"     : not bool(result["error"]),
        "error"       : result["error"]
    }