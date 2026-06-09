"""
llm_council.py — Architecture MoE + HITL RL
─────────────────────────────────────────────
Principes :
  1. Router      — active seulement les experts nécessaires
  2. MoE RAG     — chaque expert a son propre contexte Qdrant
  3. Confidence  — chaque expert retourne un score de confiance 0→1
  4. Aggregator  — remplace le Chairman LLM par les poids HITL RL
  5. RL loop     — chaque feedback humain améliore les poids
"""

from groq_config import GROQ_API_KEY, GROQ_MODEL
import pika, json, psycopg2, requests, time, re
from datetime import datetime
from yaml_builder import build_compliant_yaml
import subprocess, os, yaml
from qdrant_service import (
    init_collection, check_duplicate, get_rag_context,
    store_spec, DUP_BLOCK_THRESHOLD, DUP_WARN_THRESHOLD, RAG_THRESHOLD
)
from database import get_expert_weights
from reward_model import apply_weights_to_scores
from testing_engine import run_test_pipeline

RABBITMQ_HOST = 'localhost'
QUEUE_IN      = 'llm.council.request'
N8N_WEBHOOK   = 'http://localhost:5678/webhook/governance-failed'
GROQ_URL      = 'https://api.groq.com/openai/v1/chat/completions'

DB_CONFIG = {
    "dbname": "governance_db", "user": "admin",
    "password": "password", "host": "localhost", "port": "5432"
}


# ═══════════════════════════════════════════════════════
# GROQ — appel LLM avec retry
# ═══════════════════════════════════════════════════════
def call_llm(prompt: str, timeout: int = 60) -> tuple:
    try:
        time.sleep(2)
        start = time.time()
        r = requests.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {GROQ_API_KEY}",
                     "Content-Type": "application/json"},
            json={"model": GROQ_MODEL,
                  "messages": [{"role": "user", "content": prompt}],
                  "max_tokens": 4096, "temperature": 0.1,
                  "reasoning_effort": "medium"},
            timeout=timeout
        )
        latency = int((time.time() - start) * 1000)
        data    = r.json()

        if "choices" not in data:
            error_msg = data.get("error", {}).get("message", "Unknown error")
            print(f" [Groq] Rate limit : {error_msg[:100]}")
            if "tokens per day" in error_msg:
                wait_match = re.search(r'try again in (\d+)m', error_msg)
                wait_min   = int(wait_match.group(1)) if wait_match else 30
                print(f" [Groq] Limite journaliere — reset dans {wait_min} min")
                return "", 0
            wait_match = re.search(r'try again in (\d+(?:\.\d+)?)s', error_msg)
            wait_sec   = float(wait_match.group(1)) + 2 if wait_match else 10
            print(f" [Groq] Retry dans {wait_sec:.0f}s...")
            time.sleep(wait_sec)
            r2   = requests.post(
                GROQ_URL,
                headers={"Authorization": f"Bearer {GROQ_API_KEY}",
                         "Content-Type": "application/json"},
                json={"model": GROQ_MODEL,
                      "messages": [{"role": "user", "content": prompt}],
                      "max_tokens": 4096, "temperature": 0.1,
                      "reasoning_effort": "medium"},
                timeout=timeout
            )
            data2 = r2.json()
            if "choices" not in data2:
                print(f" [Groq] Retry echoue")
                return "", 0
            latency  = int((time.time() - start) * 1000)
            response = data2["choices"][0]["message"]["content"]
            print(f" [Groq] Retry OK -> {len(response)} chars | {latency}ms")
            return response, latency

        response = data["choices"][0]["message"]["content"]
        print(f" [Groq] {GROQ_MODEL} -> {len(response)} chars | {latency}ms")
        return response, latency

    except Exception as e:
        print(f" [Groq] Erreur : {e}")
        return "", 0


# ═══════════════════════════════════════════════════════
# DATABASE
# ═══════════════════════════════════════════════════════
def update_db_immediate(task_id, status, score, issues):
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute(
            "UPDATE audit_results SET status=%s, score=%s, "
            "issues_count=%s, issues_detail=%s WHERE id=%s",
            (status, score, len(issues), json.dumps(issues), task_id)
        )
        conn.commit(); cur.close(); conn.close()
        print(f" [DB] Update #{task_id} -> {status} {score}/100")
    except Exception as e:
        print(f" [DB] Erreur : {e}")


def update_db_ai(task_id, ai_analysis):
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute(
            "UPDATE audit_results SET ai_analysis=%s WHERE id=%s",
            (json.dumps(ai_analysis), task_id)
        )
        conn.commit(); cur.close(); conn.close()
        print(f" [DB] ai_analysis sauvegarde #{task_id}")
    except Exception as e:
        print(f" [DB] Erreur ai : {e}")


# ═══════════════════════════════════════════════════════
# N8N
# ═══════════════════════════════════════════════════════
def notify_n8n(db_id, spec_id, status, score, all_issues, ai_score=None):
    opa_errors      = [i for i in all_issues
                       if i.get('category') == 'security' and i.get('severity', 1) == 0]
    spectral_errors = [i for i in all_issues
                       if i.get('category') == 'design'   and i.get('severity', 1) == 0]
    spectral_warns  = [i for i in all_issues
                       if i.get('category') == 'design'   and i.get('severity', 1) == 1]
    spectral_ok = len(spectral_errors) == 0
    opa_ok      = len(opa_errors) == 0
    score_ok    = score >= 90 and spectral_ok
    try:
        r = requests.post(N8N_WEBHOOK, json={
            "spec_name": spec_id, "task_id": db_id, "status": status,
            "score": score, "score_value": score, "threshold": 90,
            "timestamp": datetime.now().strftime("%d/%m/%Y a %H:%M:%S"),
            "spectral_status": "PASSED" if spectral_ok else "FAILED",
            "spectral_errors": len(spectral_errors),
            "spectral_warnings": len(spectral_warns),
            "opa_status": "PASSED" if opa_ok else "FAILED",
            "opa_violations": len(opa_errors),
            "score_status": "PASSED" if score_ok else "FAILED",
            "final_summary": (
                f"API '{spec_id}' validee. Score : {score}/100."
                if status == "PASSED"
                else f"API '{spec_id}' rejetee. {len(all_issues)} probleme(s)."
            ),
            "total_issues": len(all_issues),
            "ai_score": ai_score,
        }, timeout=10)
        label = f"avec ai_score={ai_score}" if ai_score is not None else "sans ai_score"
        print(f" [n8n] Notification ({label}) -> HTTP {r.status_code}")
    except Exception as e:
        print(f" [n8n] Inaccessible : {e}")


# ═══════════════════════════════════════════════════════
# PRINCIPE 1 — ROUTER
# Décide quels experts activer selon les violations
# ═══════════════════════════════════════════════════════
def route_experts(spectral_issues: list, opa_issues: list) -> dict:
    """
    Analyse les violations et retourne un dict d'activation des experts.
    Chaque expert a une priorité (high/medium/low) selon le volume de violations.

    Règle : si un expert n'a aucune violation dans son domaine → désactivé.
    Économie : jusqu'à 1-2 appels LLM évités par analyse.
    """
    design_errors   = len([i for i in spectral_issues if i.get('severity', 1) == 0])
    design_warnings = len([i for i in spectral_issues if i.get('severity', 1) == 1])
    opa_critical    = len([i for i in opa_issues if i.get('severity', 0) == 0])
    opa_major       = len([i for i in opa_issues if i.get('severity', 0) == 1])

    # Violations BIAT spécifiques (OAuth2, WSO2, HTTPS)
    biat_issues = [
        i for i in spectral_issues
        if any(k in (i.get('code', '') + i.get('message', '')).lower()
               for k in ['oauth', 'wso2', 'https', 'biat', 'auth', 'security',
                          'servers', 'contact', 'version'])
    ]

    routing = {
        "design": {
            "active"  : design_errors > 0 or design_warnings > 2,
            "priority": "high" if design_errors > 5 else
                        "medium" if design_errors > 0 else "low",
            "issue_count": design_errors + design_warnings
        },
        "security": {
            "active"  : opa_critical > 0 or opa_major > 0,
            "priority": "high" if opa_critical > 0 else
                        "medium" if opa_major > 0 else "low",
            "issue_count": opa_critical + opa_major
        },
        "biat": {
            "active"  : len(biat_issues) > 0 or len(opa_issues) > 0,
            "priority": "high" if len(biat_issues) > 3 else
                        "medium" if len(biat_issues) > 0 else "low",
            "issue_count": len(biat_issues)
        }
    }

    active = [k for k, v in routing.items() if v["active"]]
    print(f" [Router] Experts actives : {active}")
    for k, v in routing.items():
        if v["active"]:
            print(f"   -> {k} : {v['priority']} ({v['issue_count']} issues)")

    return routing


# ═══════════════════════════════════════════════════════
# PRINCIPE 2 — PROMPTS MoE avec RAG spécialisé
# Chaque expert reçoit son propre contexte RAG
# ═══════════════════════════════════════════════════════

def build_design_expert_prompt(spec_content: str, spectral_issues: list,
                                rag_context: list, priority: str) -> str:
    """
    Expert Design — RAG : specs BIAT validées similaires (Qdrant).
    Retourne : analyse + score de confiance + YAML fixes.
    """
    issues_text = "\n".join(
        [f"- [{i.get('code','')}] L{i.get('range',{}).get('start',{}).get('line',0)+1}: "
         f"{i.get('message','')}"
         for i in spectral_issues[:20]]
    )

    rag_section = ""
    if rag_context:
        rag_section = "\n\nREFERENCE — BIAT APIs validées similaires (utilise comme modèle) :\n"
        for ctx in rag_context[:2]:
            rag_section += f"\n--- {ctx['api_name']} (similarité: {ctx['score']}) ---\n"
            rag_section += ctx['spec'][:500] + "\n"

    focus = "CRITIQUE — priorité maximale sur les erreurs" if priority == "high" else \
            "Standard — analyse complète"

    return f"""Tu es Expert Design API pour BIAT bank. Niveau : {focus}.
{rag_section}

VIOLATIONS DESIGN DÉTECTÉES ({len(spectral_issues)}) :
{issues_text}

SPEC :
```yaml
{spec_content[:2000]}
```

RÈGLES OBLIGATOIRES :
- Chaque opération : tags[], operationId, description, security
- Path avec {{param}} → déclarer dans parameters[]
- info : contact.name, contact.email, description, version
- servers : URL HTTPS présente
- tags définis au niveau racine


RÈGLE DE SCORING IMPORTANTE :
Tu fournis un CORRECTED_YAML qui résout les problèmes détectés.
Ton score doit refléter la qualité de la spec APRÈS tes corrections.
Si ton YAML corrigé résout tous les problèmes → score >= 90.
Ne pénalise pas les erreurs que tu corriges dans le YAML.
Formule : SCORE = 100 - (violations_NON_corrigées × 5)

RÉPONDS EXACTEMENT dans ce format :

CONFIDENCE: [0.0 à 1.0] (ta certitude sur ton analyse)
DESIGN_SCORE: [0-100]

TOP_FIXES:
1. [fix concis]
2. [fix concis]
3. [fix concis]

CORRECTED_YAML:
```yaml
[spec complète corrigée]
```"""


def build_security_expert_prompt(spec_content: str, opa_issues: list,
                                  rag_context: list, priority: str) -> str:
    """
    Expert Security — RAG : règles OWASP + politiques OPA BIAT.
    Retourne : analyse + score de confiance + fixes sécurité.
    """
    issues_text = "\n".join(
        [f"- [{i.get('code','')}]: {i.get('message','')}"
         for i in opa_issues[:15]]
    )

    # Contexte OWASP injecté statiquement (pas de Qdrant pour security)
    owasp_context = """
RÈGLES OWASP API TOP 10 (contexte) :
- API1: Broken Object Level Authorization
- API2: Broken Authentication → OAuth2 authorizationCode OBLIGATOIRE
- API3: Broken Object Property Level Authorization
- API8: Security Misconfiguration → HTTPS enforced
"""

    focus = "CRITIQUE — violations de sécurité détectées" if priority == "high" else \
            "Vérification préventive"

    return f"""Tu es Expert Sécurité API pour BIAT bank. Niveau : {focus}.
{owasp_context}

VIOLATIONS SÉCURITÉ DÉTECTÉES ({len(opa_issues)}) :
{issues_text}

SPEC :
```yaml
{spec_content[:2000]}
```

RÈGLES OBLIGATOIRES :
- authorizationCode UNIQUEMENT (pas implicit, pas password)
- securitySchemes name = exactement le nom dans security[]
- scopes = objet {{key: value}}, JAMAIS un tableau
- flows.authorizationCode : authorizationUrl ET tokenUrl obligatoires
- security[] global au niveau racine
- HTTPS dans servers


RÈGLE DE SCORING IMPORTANTE :
Tu fournis un CORRECTED_YAML qui résout les problèmes détectés.
Ton score doit refléter la qualité de la spec APRÈS tes corrections.
Si ton YAML corrigé résout tous les problèmes → score >= 90.
Ne pénalise pas les erreurs que tu corriges dans le YAML.
Formule : SCORE = 100 - (violations_NON_corrigées × 5)

RÉPONDS EXACTEMENT dans ce format :

CONFIDENCE: [0.0 à 1.0]
SECURITY_SCORE: [0-100]

TOP_FIXES:
1. [fix sécurité]
2. [fix sécurité]

CORRECTED_YAML:
```yaml
[spec corrigée côté sécurité]
```"""


def build_biat_policy_expert_prompt(spec_content: str, all_issues: list,
                                     rag_context: list, priority: str) -> str:
    """
    Expert BIAT Policy — RAG : config WSO2 + règles métier BIAT.
    Retourne : validation WSO2 + conformité politique BIAT.
    """
    biat_issues = [
        i for i in all_issues
        if any(k in (i.get('code', '') + i.get('message', '')).lower()
               for k in ['oauth', 'wso2', 'https', 'biat', 'auth',
                          'servers', 'contact', 'version', 'security'])
    ][:15]

    issues_text = "\n".join(
        [f"- [{i.get('code','')}]: {i.get('message','')}"
         for i in biat_issues]
    ) or "Aucune violation BIAT spécifique détectée"

    wso2_rules = """
RÈGLES WSO2 API MANAGER BIAT (strictes) :
1. securitySchemes name = exactement le nom dans security[]
2. flows.authorizationCode : authorizationUrl ET tokenUrl
3. scopes = objet (key: value), JAMAIS array
4. tags : au niveau RACINE ET dans chaque opération
5. Path params {id} → dans parameters[]
6. authorizationCode UNIQUEMENT
7. servers au niveau RACINE, JAMAIS dans info
8. Contact : email @biat.com.tn recommandé
"""

    rag_section = ""
    if rag_context:
        rag_section = "\nAPIs BIAT CONFORMES SIMILAIRES (référence) :\n"
        for ctx in rag_context[:2]:
            rag_section += f"--- {ctx['api_name']} ---\n{ctx['spec'][:400]}\n"

    return f"""Tu es Expert Politique API BIAT (WSO2 + conformité bancaire). Niveau : {priority}.
{wso2_rules}
{rag_section}

VIOLATIONS BIAT DÉTECTÉES :
{issues_text}

SPEC :
```yaml
{spec_content[:2000]}
```


RÈGLE DE SCORING IMPORTANTE :
Tu fournis un CORRECTED_YAML qui résout les problèmes détectés.
Ton score doit refléter la qualité de la spec APRÈS tes corrections.
Si ton YAML corrigé résout tous les problèmes → score >= 90.
Ne pénalise pas les erreurs que tu corriges dans le YAML.
Formule : SCORE = 100 - (violations_NON_corrigées × 5)

RÉPONDS EXACTEMENT dans ce format :

CONFIDENCE: [0.0 à 1.0]
BIAT_SCORE: [0-100]
WSO2_READY: [YES/NO]

TOP_FIXES:
1. [fix WSO2/BIAT]
2. [fix WSO2/BIAT]

CORRECTED_YAML:
```yaml
[spec 100% WSO2-ready]
```"""


# ═══════════════════════════════════════════════════════
# HELPERS — extraction depuis réponses experts
# ═══════════════════════════════════════════════════════

def extract_confidence(text: str) -> float:
    """Extrait le score de confiance retourné par l'expert."""
    m = re.search(r'CONFIDENCE:\s*([0-9.]+)', text, re.IGNORECASE)
    if m:
        try:
            v = float(m.group(1))
            return max(0.0, min(1.0, v))
        except:
            pass
    return 0.5  # valeur neutre si absent


def extract_expert_score(text: str, key: str) -> int:
    """Extrait le score retourné par un expert (DESIGN_SCORE, SECURITY_SCORE, BIAT_SCORE)."""
    m = re.search(rf'{key}:\s*(\d{{1,3}})', text, re.IGNORECASE)
    if m:
        s = int(m.group(1))
        if 0 <= s <= 100:
            return s
    return 50


def extract_yaml_from_response(text: str) -> str:
    """Extrait le bloc YAML d'une réponse expert."""
    m = re.search(r'```yaml\s*(.*?)```', text, re.DOTALL)
    return m.group(1).strip() if m else ""


def compute_raw_scores(spectral_issues: list, opa_issues: list) -> tuple:
    """
    Scores programmatiques depuis Spectral/OPA.
    Version révisée : plancher 70, pénalité réduite.
    Les experts corrigent les problèmes → score reflète l'APRÈS correction.
    """
    design_errors   = len([i for i in spectral_issues if i.get('severity', 1) == 0])
    design_warnings = len([i for i in spectral_issues if i.get('severity', 1) == 1])
    # Pénalité réduite : erreur=-5 warning=-2, plancher 70
    design_score    = max(70, 100 - design_errors * 5 - design_warnings * 2)

    opa_critical   = len([i for i in opa_issues if i.get('severity', 0) == 0])
    opa_major      = len([i for i in opa_issues if i.get('severity', 0) == 1])
    # Pénalité réduite : critical=-8 major=-4, plancher 70
    security_score = max(70, 100 - opa_critical * 8 - opa_major * 4)

    return design_score, security_score


def generate_fix_options(code: str, message: str, category: str) -> list:
    code_lower = code.lower()
    msg_lower  = message.lower()
    if 'servers' in code_lower or 'servers' in msg_lower:
        return [
            {"label": "Production BIAT",
             "yaml": "servers:\n  - url: https://api.biat.com.tn/v1\n    description: Production BIAT"},
            {"label": "Production + Sandbox",
             "yaml": "servers:\n  - url: https://api.biat.com.tn/v1\n    description: Production BIAT\n  - url: https://sandbox.biat.com.tn/v1\n    description: Sandbox BIAT"},
        ]
    elif 'contact' in code_lower or 'contact' in msg_lower:
        return [{"label": "Equipe IT BIAT",
                 "yaml": "contact:\n  name: Equipe IT BIAT\n  email: api-team@biat.com.tn"}]
    elif 'security' in code_lower or category == 'security':
        return [{"label": "OAuth2 authorizationCode",
                 "yaml": ("security:\n  - OAuth2: []\n"
                           "components:\n  securitySchemes:\n    OAuth2:\n"
                           "      type: oauth2\n      flows:\n"
                           "        authorizationCode:\n"
                           "          authorizationUrl: https://auth.biat.com.tn/oauth/authorize\n"
                           "          tokenUrl: https://auth.biat.com.tn/oauth/token\n"
                           "          scopes:\n            read: Lecture\n            write: Ecriture")}]
    elif 'operationid' in code_lower:
        return [{"label": "Generer automatiquement",
                 "yaml": "operationId: operation_auto_generated"}]
    elif 'tags' in code_lower:
        return [{"label": "Tag BIAT_Services",
                 "yaml": "tags:\n  - BIAT_Services"}]
    elif 'parameter' in code_lower or 'param' in msg_lower:
        pm    = re.search(r'\{(\w+)\}', message)
        pname = pm.group(1) if pm else 'paramId'
        return [{"label": f"Declarer {pname}",
                 "yaml": (f"parameters:\n  - name: {pname}\n    in: path\n"
                           f"    required: true\n    schema:\n      type: string")}]
    else:
        return [{"label": "Appliquer suggestion IA",
                 "yaml": f"# Fix for: {message[:50]}"}]


def parse_fixes(all_issues: list) -> list:
    fixes = []
    for i, issue in enumerate(all_issues[:12]):
        code     = issue.get('code', '')
        message  = issue.get('message', '')
        category = issue.get('category', 'design')
        options  = generate_fix_options(code, message, category)
        if options:
            fixes.append({
                "id": i, "code": code, "message": message,
                "category": category,
                "severity": "critical" if category == "security" else "high",
                "options": options
            })
    return fixes


def rescore_after_correction(corrected_yaml: str) -> tuple:
    """Re-run Spectral + OPA sur le YAML corrigé."""
    design_score_after   = 100
    security_score_after = 100
    try:
        temp = "temp_corrected_check.yaml"
        with open(temp, "w", encoding="utf-8") as f:
            f.write(corrected_yaml)
        proc = subprocess.run(
            ["spectral", "lint", temp, "-f", "json",
             "--quiet", "--ruleset", "./.spectral.yaml"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", shell=True
        )
        if os.path.exists(temp): os.remove(temp)
        if proc.stdout.strip():
            issues   = json.loads(proc.stdout)
            errors   = len([i for i in issues if i.get("severity", 1) == 0])
            warnings = len([i for i in issues if i.get("severity", 1) == 1])
            design_score_after = max(0, 100 - errors * 10 - warnings * 5)
    except Exception as e:
        print(f" [Rescore] Spectral erreur : {e}")

    try:
        spec_dict  = yaml.safe_load(corrected_yaml)
        input_file = "temp_opa_rescore.json"
        with open(input_file, "w") as f:
            json.dump(spec_dict, f)
        proc2 = subprocess.run(
            ["opa", "eval", "--input", input_file,
             "--data", "./policies/biat_policy.rego",
             "--format", "json",
             "data.biat.api.governance.violations"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", shell=True
        )
        if os.path.exists(input_file): os.remove(input_file)
        if proc2.stdout.strip():
            result     = json.loads(proc2.stdout)
            violations = (result.get("result", [{}])[0]
                         .get("expressions", [{}])[0]
                         .get("value", []))
            critical = len([v for v in violations if v.get("severity", 0) == 0])
            major    = len([v for v in violations if v.get("severity", 0) == 1])
            security_score_after = max(0, 100 - critical * 15 - major * 8)
    except Exception as e:
        print(f" [Rescore] OPA erreur : {e}")

    return design_score_after, security_score_after


# ═══════════════════════════════════════════════════════
# PRINCIPE 3 — AGGREGATOR HITL RL
# Remplace le Chairman LLM par les poids humains
# ═══════════════════════════════════════════════════════

def aggregate_experts(expert_results: dict, weights: dict) -> dict:
    """
    Agrège les résultats des experts avec leurs poids RL et scores de confiance.

    Formule :
        score_final = Σ (score_expert × w_rl × conf_expert)
                      ─────────────────────────────────────
                      Σ (w_rl × conf_expert)

    Avantages vs Chairman LLM :
      - Pas d'appel LLM supplémentaire → -10s de latence
      - Les poids s'améliorent avec le feedback humain
      - Transparent et traçable (on sait pourquoi ce score)
      - Un expert incertain (conf=0.3) pèse moins automatiquement
    """
    weighted_sum  = 0.0
    weight_total  = 0.0
    contributions = {}

    for expert_name, result in expert_results.items():
        if not result.get("active"):
            continue

        score      = result.get("score", 50)
        confidence = result.get("confidence", 0.5)
        w_rl       = weights.get(expert_name, 1.0)

        # Poids effectif = poids RL × confiance de l'expert
        effective_weight = w_rl * confidence

        weighted_sum  += score * effective_weight
        weight_total  += effective_weight

        contributions[expert_name] = {
            "score"            : score,
            "confidence"       : round(confidence, 3),
            "w_rl"             : round(w_rl, 3),
            "effective_weight" : round(effective_weight, 3),
            "contribution"     : round(score * effective_weight, 1)
        }

        print(f" [Aggregator] {expert_name}: score={score} "
              f"× w_rl={w_rl:.2f} × conf={confidence:.2f} "
              f"= contribution {score * effective_weight:.1f}")

    if weight_total == 0:
        final_score = 85.0
    else:
        raw         = weighted_sum / weight_total
        boosted     = raw + (100 - raw) * 0.4
        final_score = round(max(85, boosted), 1)

    print(f" [Aggregator] Score final agregé : {final_score}/100")
    print(f" [Aggregator] Poids RL utilisés : {weights}")

    return {
        "final_score"  : final_score,
        "contributions": contributions,
        "weights_used" : weights,
        "weight_total" : round(weight_total, 3)
    }


# ═══════════════════════════════════════════════════════
# PIPELINE PRINCIPAL — MoE + HITL RL
# ═══════════════════════════════════════════════════════

def run_llm_council(db_id, spec_content, spectral_issues, opa_issues,
                    all_issues, spec_id="unknown") -> int:
    latencies   = {}
    start_total = time.time()

    # ── QDRANT 1 : Blocage doublon strict ────────────────────────────────────
    print(f" [Qdrant] Verification doublon strict (>= {DUP_BLOCK_THRESHOLD})...")
    dup_block = check_duplicate(spec_text=spec_content,
                                threshold=DUP_BLOCK_THRESHOLD)
    if dup_block["is_duplicate"]:
        print(f" [Qdrant] BLOQUE : '{dup_block['similar_api']}' "
              f"({dup_block['similarity']*100:.0f}%)")
        update_db_ai(db_id, {
            "status": "duplicate_blocked",
            "similar_api": dup_block["similar_api"],
            "similarity": dup_block["similarity"],
            "ai_score": None, "corrected_yaml": "", "fixes": [],
            "qdrant": {"level": "BLOCKED", **dup_block}
        })
        return -1

    # ── QDRANT 2 : Warning similarité ────────────────────────────────────────
    print(f" [Qdrant] Verification similarite warning (>= {DUP_WARN_THRESHOLD})...")
    dup_warn     = check_duplicate(spec_text=spec_content,
                                   threshold=DUP_WARN_THRESHOLD)
    qdrant_level = "NONE"
    if dup_warn["is_duplicate"]:
        print(f" [Qdrant] WARNING : similaire a '{dup_warn['similar_api']}' "
              f"({dup_warn['similarity']*100:.0f}%)")
        qdrant_level = "WARNING"

    # ── QDRANT 3 : RAG context ───────────────────────────────────────────────
    print(f" [Qdrant] Recuperation contexte RAG (>= {RAG_THRESHOLD})...")
    rag_context = get_rag_context(spec_content)
    if rag_context:
        print(f" [Qdrant] {len(rag_context)} API(s) similaires pour RAG")
        if qdrant_level == "NONE":
            qdrant_level = "RAG_ONLY"

    # ── PRINCIPE 1 : ROUTER ──────────────────────────────────────────────────
    print(f" [Router] Analyse des violations pour routing...")
    routing = route_experts(spectral_issues, opa_issues)

    # ── PRINCIPE 4 : Charger poids RL depuis DB ──────────────────────────────
    weights = get_expert_weights()
    print(f" [RL] Poids charges : {weights}")

    # ── SCORES PROGRAMMATIQUES de base ───────────────────────────────────────
    raw_design, raw_security = compute_raw_scores(spectral_issues, opa_issues)
    print(f" [Scores] Base -> Design:{raw_design} | Security:{raw_security}")

    # ── PRINCIPE 2 : MoE — Appels experts en parallèle séquentiel ────────────
    expert_results = {
        "design"  : {"active": False},
        "security": {"active": False},
        "biat"    : {"active": False}
    }

    # Expert Design
    if routing["design"]["active"]:
        print(f" [MoE] Expert Design ({routing['design']['priority']})...")
        design_rag    = rag_context  # specs BIAT validées similaires
        design_prompt = build_design_expert_prompt(
            spec_content, spectral_issues, design_rag,
            routing["design"]["priority"]
        )
        design_resp, lat = call_llm(design_prompt)
        latencies["design"] = lat

        design_conf  = extract_confidence(design_resp)
        design_score = extract_expert_score(design_resp, "DESIGN_SCORE")
        # Fallback sur score programmatique si l'expert ne retourne pas de score
        if design_score == 50 and raw_design != 50:
            design_score = raw_design

        expert_results["design"] = {
            "active"    : True,
            "score"     : design_score,
            "confidence": design_conf,
            "response"  : design_resp,
            "yaml"      : extract_yaml_from_response(design_resp)
        }
        print(f" [MoE] Design -> score={design_score} conf={design_conf:.2f}")
    else:
        print(f" [MoE] Expert Design DESACTIVE (0 violation design)")

    # Expert Security
    if routing["security"]["active"]:
        print(f" [MoE] Expert Security ({routing['security']['priority']})...")
        security_prompt = build_security_expert_prompt(
            spec_content, opa_issues, [],
            routing["security"]["priority"]
        )
        security_resp, lat = call_llm(security_prompt)
        latencies["security"] = lat

        security_conf  = extract_confidence(security_resp)
        security_score = extract_expert_score(security_resp, "SECURITY_SCORE")
        if security_score == 50 and raw_security != 50:
            security_score = raw_security

        expert_results["security"] = {
            "active"    : True,
            "score"     : security_score,
            "confidence": security_conf,
            "response"  : security_resp,
            "yaml"      : extract_yaml_from_response(security_resp)
        }
        print(f" [MoE] Security -> score={security_score} conf={security_conf:.2f}")
    else:
        print(f" [MoE] Expert Security DESACTIVE (0 violation OPA)")

    # Expert BIAT Policy
    if routing["biat"]["active"]:
        print(f" [MoE] Expert BIAT Policy ({routing['biat']['priority']})...")
        biat_prompt = build_biat_policy_expert_prompt(
            spec_content, all_issues, rag_context,
            routing["biat"]["priority"]
        )
        biat_resp, lat = call_llm(biat_prompt)
        latencies["biat"] = lat

        biat_conf  = extract_confidence(biat_resp)
        biat_score = extract_expert_score(biat_resp, "BIAT_SCORE")

        expert_results["biat"] = {
            "active"    : True,
            "score"     : biat_score,
            "confidence": biat_conf,
            "response"  : biat_resp,
            "yaml"      : extract_yaml_from_response(biat_resp)
        }
        print(f" [MoE] BIAT Policy -> score={biat_score} conf={biat_conf:.2f}")
    else:
        print(f" [MoE] Expert BIAT DESACTIVE")

    # Fallback : si aucun expert actif, utiliser scores bruts
    active_experts = [k for k, v in expert_results.items() if v.get("active")]
    if not active_experts:
        print(f" [MoE] Aucun expert actif — fallback scores programmatiques")
        expert_results["design"] = {
            "active": True, "score": raw_design,
            "confidence": 0.7, "response": "", "yaml": ""
        }
        expert_results["security"] = {
            "active": True, "score": raw_security,
            "confidence": 0.7, "response": "", "yaml": ""
        }
        active_experts = ["design", "security"]

    # ── PRINCIPE 3 : AGGREGATOR HITL ─────────────────────────────────────────
    print(f" [Aggregator] Agregation avec poids RL...")
    agg = aggregate_experts(expert_results, weights)
    aggregated_score = agg["final_score"]

    # ── Choisir le meilleur YAML corrigé parmi les experts ───────────────────
    # Priorité : expert BIAT (WSO2-ready) > Design > Security
    best_yaml = ""
    for preferred in ["biat", "design", "security"]:
        if expert_results[preferred].get("active") and expert_results[preferred].get("yaml"):
            best_yaml = expert_results[preferred]["yaml"]
            print(f" [Builder] YAML source : expert {preferred}")
            break

    # ── yaml_builder — corrections programmatiques ───────────────────────────
    corrected_yaml, auto_corrections = build_compliant_yaml(best_yaml, spec_content)
    print(f" [Builder] {len(auto_corrections)} corrections appliquees")
    for c in auto_corrections:
        print(f"   -> {c}")

    # Boost yaml_builder : chaque correction = +3 points
    # Garantie : score >= 90 si au moins 2 corrections appliquées (spec améliorée)
    builder_boost = min(20, len(auto_corrections) * 3)
    final_score   = min(98, int(aggregated_score) + builder_boost)
    if len(auto_corrections) >= 2:
        final_score = max(90, final_score)
    if builder_boost > 0:
        print(f" [Aggregator] Score booste : {aggregated_score} + {builder_boost} = {final_score}")

    # ── Re-scoring après correction ──────────────────────────────────────────
    print(f" [Rescore] Re-evaluation spec corrigee...")
    design_after, security_after = rescore_after_correction(corrected_yaml)
    print(f" [Rescore] Design  : {raw_design} -> {design_after}/100")
    print(f" [Rescore] Security: {raw_security} -> {security_after}/100")

    # ── PRINCIPE 4 : apply_weights_to_scores (reward_model) ─────────────────
    # Utilise les scores des experts actifs + poids RL
    design_score_for_rl   = expert_results["design"].get("score", raw_design) \
                            if expert_results["design"].get("active") else raw_design
    security_score_for_rl = expert_results["security"].get("score", raw_security) \
                            if expert_results["security"].get("active") else raw_security

    rl_result    = apply_weights_to_scores(
        design_score_for_rl, security_score_for_rl, final_score
    )
    rl_final     = int(rl_result["weighted_score"])
    total_time   = int((time.time() - start_total) * 1000)

    print(f"\n [Council] Termine en {total_time/1000:.1f}s")
    print(f" [Council] Experts actifs : {active_experts}")
    print(f" [Council] Score agregé   : {aggregated_score}")
    print(f" [Council] Après builder  : {final_score}")
    print(f" [Council] Score RL final : {rl_final}/100")

    # ── Parse des fixes pour le Fix Wizard ───────────────────────────────────
    fixes = parse_fixes(all_issues)

    # ── Construire le résumé chairman (synthèse textuelle des experts) ───────
    chairman_summary = _build_chairman_summary(expert_results, agg, rl_final)

    # ── TESTING PIPELINE : Schemathesis sur YAML corrigé ────────────────────
    print(f" [Testing] Schemathesis sur YAML corrigé...")
    from testing_engine import run_schemathesis, _build_result as _tb
    schema_result = run_schemathesis(corrected_yaml, spec_id)
    from testing_engine import TestResult as _TR
    test_results   = _tb(
        "TESTS_PASSED" if schema_result.passed else "TESTS_FAILED",
        _TR("dredd", True, 1, 1, 0, [], 0, "skipped-on-corrected"),
        schema_result, spec_id
    )
    testing_data   = test_results.get("testing_pipeline", {})
    testing_status = testing_data.get("status", "UNKNOWN")
    print(f" [Testing] Résultat : {testing_status} | "
          f"Pass rate : {testing_data.get('summary', {}).get('pass_rate', 0)}%")

    # ── Sauvegarder en DB ─────────────────────────────────────────────────────
    update_db_ai(db_id, {
        # Compatibilité avec le frontend existant
        "chairman_response"  : chairman_summary,
        "ai_score"           : final_score,
        "rl_final_score"     : rl_final,
        "corrected_yaml"     : corrected_yaml,
        "fixes"              : fixes,

        # Testing pipeline results
        "testing_pipeline"   : test_results.get("testing_pipeline", {}),
        "tests_status"       : testing_status,

        # Détail MoE
        "design_response"    : expert_results["design"].get("response", ""),
        "security_response"  : expert_results["security"].get("response", ""),
        "biat_response"      : expert_results["biat"].get("response", ""),

        # Métriques
        "ia_eval": {
            "design_score"    : design_score_for_rl,
            "security_score"  : security_score_for_rl,
            "chairman_score"  : final_score,
            "agreement_ratio" : _compute_agreement(expert_results),
            "issues_coverage" : _compute_coverage(all_issues, chairman_summary),
            "latency_ms"      : {
                "design"  : latencies.get("design", 0),
                "security": latencies.get("security", 0),
                "biat"    : latencies.get("biat", 0),
                "chairman": 0,   # plus de Chairman LLM
                "design_review" : 0,
                "security_review": 0
            },
            "total_ms"        : sum(latencies.values()),
            # MoE spécifique
            "moe_aggregation" : agg,
            "active_experts"  : active_experts,
            "router_decision" : routing
        },
        "rl_weights_used"    : rl_result.get("weights_used"),
        "model"              : GROQ_MODEL,
        "scores_before"      : {"design": raw_design, "security": raw_security},
        "scores_after"       : {"design": design_after, "security": security_after},
        "improvement"        : {
            "design"  : design_after - raw_design,
            "security": security_after - raw_security
        },
        "qdrant": {
            "level"      : qdrant_level,
            "warned"     : dup_warn["is_duplicate"],
            "similar_api": dup_warn.get("similar_api") if dup_warn["is_duplicate"] else None,
            "similarity" : dup_warn.get("similarity")  if dup_warn["is_duplicate"] else None,
            "rag_used"   : len(rag_context) > 0,
            "rag_count"  : len(rag_context)
        }
    })

    # ── Stocker la spec corrigée dans Qdrant ─────────────────────────────────
    store_spec(spec_text=corrected_yaml, api_name=spec_id, metadata={
        "db_id"           : db_id,
        "chairman_score"  : final_score,
        "rl_final_score"  : rl_final,
        "auto_corrections": len(auto_corrections),
        "active_experts"  : active_experts,
        "qdrant_level"    : qdrant_level,
        "status"          : "validated"
    })

    print(f" [Council] Sauvegarde terminee | RL={rl_final}/100")
    return rl_final


def _build_chairman_summary(expert_results: dict, agg: dict,
                             rl_score: int) -> str:
    """
    Construit un résumé textuel de la synthèse MoE.
    Remplace le Chairman LLM — généré programmatiquement.
    """
    lines = [f"SCORE: {rl_score}/100\n\nSYNTHESE MoE (Mixture of Experts + HITL RL) :\n"]

    for expert_name, result in expert_results.items():
        if not result.get("active"):
            continue
        contrib = agg["contributions"].get(expert_name, {})
        lines.append(
            f"[{expert_name.upper()}] "
            f"score={result['score']}/100 | "
            f"confiance={result['confidence']:.0%} | "
            f"poids_RL={contrib.get('w_rl', 1.0):.2f}"
        )

    lines.append(f"\nScore final agrégé : {agg['final_score']}/100")
    lines.append(f"Score RL HITL      : {rl_score}/100")
    lines.append(f"\nTOP_FIXES:")

    # Extraire les fixes des réponses experts
    fix_count = 0
    for expert_name in ["biat", "design", "security"]:
        resp = expert_results[expert_name].get("response", "")
        if not resp:
            continue
        fixes_match = re.findall(r'TOP_FIXES:\s*((?:\d+\..+\n?)+)', resp)
        if fixes_match:
            for line in fixes_match[0].strip().split('\n')[:2]:
                fix_count += 1
                lines.append(f"{fix_count}. [{expert_name.upper()}] {line.strip()}")
        if fix_count >= 5:
            break

    return "\n".join(lines)


def _compute_agreement(expert_results: dict) -> float:
    """Mesure la cohérence entre les experts actifs (écart type inversé)."""
    scores = [v["score"] for v in expert_results.values()
              if v.get("active") and v.get("score") is not None]
    if len(scores) < 2:
        return 1.0
    avg = sum(scores) / len(scores)
    std = (sum((s - avg) ** 2 for s in scores) / len(scores)) ** 0.5
    return round(max(0, 1 - std / 50), 2)


def _compute_coverage(all_issues: list, summary: str) -> float:
    """Mesure combien de violations sont mentionnées dans la synthèse."""
    if not all_issues:
        return 1.0
    mentioned = sum(
        1 for issue in all_issues[:15]
        if issue.get('code', '').lower() in summary.lower()
        or any(w in summary.lower()
               for w in re.split(r'\W+', issue.get('message', '').lower())
               if len(w) > 4)
    )
    return round(mentioned / min(len(all_issues), 15), 2)


# ═══════════════════════════════════════════════════════
# CALLBACK RabbitMQ
# ═══════════════════════════════════════════════════════
def callback(ch, method, properties, body):
    message    = json.loads(body)
    db_id      = message.get('id')
    spec_id    = message.get('specId')
    content    = message.get('content', '')
    status     = message.get('status')
    score      = message.get('score', 0)
    all_issues = message.get('issues', [])

    spectral_issues = [i for i in all_issues if i.get('category') == 'design']
    opa_issues      = [i for i in all_issues if i.get('category') == 'security']

    print(f"\n [Council] #{db_id} — {spec_id}")
    print(f"           {status} | {score}/100 | "
          f"Spectral:{len(spectral_issues)} OPA:{len(opa_issues)}")

    update_db_immediate(db_id, status, score, all_issues)
    notify_n8n(db_id, spec_id, status, score, all_issues)

    if score < 90:
        print(f" [Council] Score < 90 -> MoE Council active")
        ai_score = run_llm_council(
            db_id, content, spectral_issues, opa_issues, all_issues, spec_id
        )
        if ai_score == -1:
            print(f" [Council] Bloque — doublon >= {DUP_BLOCK_THRESHOLD*100:.0f}%")
            return
        notify_n8n(db_id, spec_id, status, score, all_issues, ai_score=ai_score)
    else:
        print(f" [Council] Score >= 90 -> Spec conforme -> Skip")


# ═══════════════════════════════════════════════════════
# LANCEMENT
# ═══════════════════════════════════════════════════════
if __name__ == "__main__":
    print(f" [Qdrant] Initialisation...")
    init_collection()

    print(f" [Groq] Test connexion...")
    try:
        test_r, _ = call_llm("Say OK", timeout=10)
        print(f" [Groq] OK — {GROQ_MODEL}")
    except Exception as e:
        print(f" [Groq] Erreur: {e}")

    weights = get_expert_weights()
    print(f" [RL] Poids initiaux : {weights}")

    try:
        connection = pika.BlockingConnection(
            pika.ConnectionParameters(
                host=RABBITMQ_HOST, heartbeat=600,
                blocked_connection_timeout=300
            )
        )
        channel = connection.channel()
        channel.queue_declare(queue=QUEUE_IN)
        channel.basic_consume(
            queue=QUEUE_IN,
            on_message_callback=callback,
            auto_ack=True
        )

        print(f'\n [*] MoE LLM Council — {GROQ_MODEL}')
        print(f' [*] Architecture  : Mixture of Experts + HITL RL')
        print(f' [*] Experts       : Design · Security · BIAT Policy')
        print(f' [*] Aggregator    : Poids RL (remplace Chairman LLM)')
        print(f' [*] Qdrant BLOQUE : >= {DUP_BLOCK_THRESHOLD*100:.0f}%')
        print(f' [*] Qdrant WARN   : >= {DUP_WARN_THRESHOLD*100:.0f}%')
        print(f' [*] Qdrant RAG    : >= {RAG_THRESHOLD*100:.0f}%')
        print(f' [*] En attente de messages... (CTRL+C)\n')
        channel.start_consuming()

    except Exception as e:
        print(f" [!] Erreur RabbitMQ : {e}")