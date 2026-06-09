from groq_config import GROQ_API_KEY, GROQ_MODEL
import pika
import json
import psycopg2
import requests
import time
import re
from datetime import datetime
from yaml_builder import build_compliant_yaml
import subprocess
import os
import yaml
from qdrant_service import (
    init_collection,
    check_duplicate,
    get_rag_context,
    store_spec,
    DUP_BLOCK_THRESHOLD,
    DUP_WARN_THRESHOLD,
    RAG_THRESHOLD
)
# ── HITL : import du reward model ──────────────────────────────────────────
from reward_model import apply_weights_to_scores
from database import get_expert_weights

# --- CONFIGURATION ---
RABBITMQ_HOST = 'localhost'
QUEUE_IN      = 'llm.council.request'
N8N_WEBHOOK   = 'http://localhost:5678/webhook/governance-failed'
GROQ_URL      = 'https://api.groq.com/openai/v1/chat/completions'

DB_CONFIG = {
    "dbname": "governance_db", "user": "admin",
    "password": "password", "host": "localhost", "port": "5432"
}


# ─────────────────────────────────────────
# GROQ — unique LLM avec smart retry
# ─────────────────────────────────────────
def call_llm(model: str, prompt: str, timeout: int = 60) -> tuple:
    try:
        time.sleep(2)
        start = time.time()
        r = requests.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
            json={"model": GROQ_MODEL, "messages": [{"role": "user", "content": prompt}],
                  "max_tokens": 4096, "temperature": 0.1},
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
                print(f" [Groq] Limite journaliere — reset dans {wait_min} minutes")
                return "", 0
            wait_match = re.search(r'try again in (\d+(?:\.\d+)?)s', error_msg)
            wait_sec   = float(wait_match.group(1)) + 2 if wait_match else 10
            print(f" [Groq] Retry dans {wait_sec:.0f} secondes...")
            time.sleep(wait_sec)
            r2    = requests.post(
                GROQ_URL,
                headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
                json={"model": GROQ_MODEL, "messages": [{"role": "user", "content": prompt}],
                      "max_tokens": 4096, "temperature": 0.1},
                timeout=timeout
            )
            data2 = r2.json()
            if "choices" not in data2:
                print(f" [Groq] Retry echoue : {data2.get('error',{}).get('message','')[:80]}")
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


# ─────────────────────────────────────────
# DATABASE
# ─────────────────────────────────────────
def update_db_immediate(task_id, status, score, issues):
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute(
            "UPDATE audit_results SET status=%s, score=%s, issues_count=%s, issues_detail=%s WHERE id=%s",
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
        cur.execute("UPDATE audit_results SET ai_analysis=%s WHERE id=%s",
                    (json.dumps(ai_analysis), task_id))
        conn.commit(); cur.close(); conn.close()
        print(f" [DB] ai_analysis sauvegarde #{task_id}")
    except Exception as e:
        print(f" [DB] Erreur ai : {e}")


# ─────────────────────────────────────────
# N8N
# ─────────────────────────────────────────
def notify_n8n(db_id, spec_id, status, score, all_issues, ai_score=None):
    opa_errors      = [i for i in all_issues if i.get('category') == 'security' and i.get('severity', 1) == 0]
    spectral_errors = [i for i in all_issues if i.get('category') == 'design'   and i.get('severity', 1) == 0]
    spectral_warns  = [i for i in all_issues if i.get('category') == 'design'   and i.get('severity', 1) == 1]
    spectral_ok = len(spectral_errors) == 0
    opa_ok      = len(opa_errors) == 0
    score_ok    = score >= 90 and spectral_ok
    try:
        r = requests.post(N8N_WEBHOOK, json={
            "spec_name": spec_id, "task_id": db_id, "status": status,
            "score": score, "score_value": score, "threshold": 90,
            "timestamp": datetime.now().strftime("%d/%m/%Y a %H:%M:%S"),
            "spectral_status": "PASSED" if spectral_ok else "FAILED",
            "spectral_errors": len(spectral_errors), "spectral_warnings": len(spectral_warns),
            "spectral_summary": (f"Aucune erreur de design. {len(spectral_warns)} warning(s)." if spectral_ok
                                 else f"{len(spectral_errors)} erreur(s) de design, {len(spectral_warns)} warning(s)."),
            "opa_status": "PASSED" if opa_ok else "FAILED",
            "opa_violations": len(opa_errors),
            "opa_summary": ("Aucune violation de politique de securite." if opa_ok
                            else f"{len(opa_errors)} violation(s) de politique BIAT detectee(s)."),
            "score_status": "PASSED" if score_ok else "FAILED",
            "score_summary": (f"Score {score}/100 depasse le seuil de 90%." if score_ok
                              else f"Score {score}/100 en dessous du seuil de 90%."),
            "final_summary": (f"API '{spec_id}' validee. Score : {score}/100." if status == "PASSED"
                              else f"API '{spec_id}' rejetee. {len(all_issues)} probleme(s) a corriger."),
            "total_issues": len(all_issues),
            "security_count": len(opa_errors),
            "design_count": len(spectral_errors),
            "warnings_count": len(spectral_warns),
            "ai_score": ai_score,
        }, timeout=10)
        label = f"avec ai_score={ai_score}" if ai_score is not None else "sans ai_score"
        print(f" [n8n] Notification ({label}) -> HTTP {r.status_code}")
    except Exception as e:
        print(f" [n8n] Inaccessible : {e}")


# ═══════════════════════════════════════════════════════
# PROMPTS — STAGE 1
# ═══════════════════════════════════════════════════════
def build_design_prompt(spec_content, spectral_issues, rag_context=None):
    issues_text = "\n".join([f"- [{i.get('code','')}]: {i.get('message','')}" for i in spectral_issues[:15]])
    rag_section = ""
    if rag_context:
        rag_section = "\n\nEXAMPLES OF SIMILAR VALIDATED BIAT APIs (use as reference):\n"
        for ctx in rag_context[:2]:
            rag_section += f"\n--- {ctx['api_name']} (similarity: {ctx['score']}) ---\n{ctx['spec'][:400]}\n"
    return f"""You are an API design expert for BIAT bank.
The OpenAPI spec below FAILED validation (score < 90/100).
Suggest CONCRETE FIXES for each violation.
{rag_section}
DESIGN VIOLATIONS:
{issues_text}

SPEC:
```yaml
{spec_content[:1500]}
```

MANDATORY RULES:
- Every operation MUST have: tags[], operationId, description, security
- If operation path has {{param}} -> declare it in parameters[]
- info MUST have: contact.name, contact.email, description, version
- servers MUST be present with HTTPS URL
- tags MUST be defined globally at root level

For each violation:
VIOLATION: [code]
FIX:
```yaml
[exact yaml snippet]
```
---"""


def build_security_prompt(spec_content, opa_issues, rag_context=None):
    issues_text = "\n".join([f"- [{i.get('code','')}]: {i.get('message','')}" for i in opa_issues[:15]])
    rag_section = ""
    if rag_context:
        rag_section = "\n\nEXAMPLES OF SIMILAR VALIDATED BIAT APIs (use as reference):\n"
        for ctx in rag_context[:2]:
            rag_section += f"\n--- {ctx['api_name']} (similarity: {ctx['score']}) ---\n{ctx['spec'][:400]}\n"
    return f"""You are an API security expert for BIAT bank.
The OpenAPI spec below has security violations.
{rag_section}
SECURITY VIOLATIONS:
{issues_text}

SPEC:
```yaml
{spec_content[:1500]}
```

MANDATORY RULES:
- Use authorizationCode flow ONLY (NOT implicit, NOT password)
- securitySchemes name MUST exactly match security[] reference
- scopes MUST be object {{key: value}} NEVER an array
- flows.authorizationCode MUST have both authorizationUrl AND tokenUrl
- Global security[] MUST be present at root level
- HTTPS enforced in servers

For each violation:
VIOLATION: [code]
FIX:
```yaml
[exact yaml snippet]
```
---"""


# ═══════════════════════════════════════════════════════
# PROMPTS — STAGE 2
# ═══════════════════════════════════════════════════════
def build_design_review_security_prompt(security_response, spec_content):
    return f"""You are an API design expert for BIAT bank.
Another expert (anonymized as "Expert B") analyzed the same OpenAPI spec for security issues.

EXPERT B ANALYSIS:
{security_response[:800]}

ORIGINAL SPEC:
```yaml
{spec_content[:800]}
```

1. Review Expert B's fixes - are they correct and complete?
2. Rate Expert B's response: SCORE: [0-100]
3. Add any missing fixes Expert B missed
Be critical and precise."""


def build_security_review_design_prompt(design_response, spec_content):
    return f"""You are an API security expert for BIAT bank.
Another expert (anonymized as "Expert A") analyzed the same OpenAPI spec for design issues.

EXPERT A ANALYSIS:
{design_response[:800]}

ORIGINAL SPEC:
```yaml
{spec_content[:800]}
```

1. Review Expert A's fixes - are they secure and complete?
2. Rate Expert A's response: SCORE: [0-100]
3. Flag any security risks in Expert A's suggestions
Be critical and precise."""


# ═══════════════════════════════════════════════════════
# PROMPT — STAGE 3 CHAIRMAN
# ═══════════════════════════════════════════════════════
def build_chairman_prompt(spec_content, design_response, security_response,
                           design_review, security_review, all_issues):
    all_violations = "\n".join([f"- [{i.get('code','')}]: {i.get('message','')}" for i in all_issues[:15]])
    return f"""You are the Chairman of an API Governance Council for BIAT bank.

EXPERT DESIGN: {design_response[:500]}
EXPERT SECURITY: {security_response[:500]}
DESIGN REVIEW: {design_review[:400]}
SECURITY REVIEW: {security_review[:400]}

ALL VIOLATIONS:
{all_violations}

ORIGINAL SPEC:
```yaml
{spec_content[:600]}
```

WSO2 STRICT RULES:
1. securitySchemes name MUST match security[] reference exactly
2. flows.authorizationCode MUST have authorizationUrl AND tokenUrl
3. scopes MUST be object (key: value), NEVER array
4. tags MUST be at ROOT level AND in each operation
5. Path params {{id}} MUST be in parameters[]
6. Use authorizationCode ONLY - NEVER implicit or password
7. servers MUST be at ROOT level, NEVER inside info

RESPOND IN THIS EXACT FORMAT:

SCORE: [number]/100

TOP_FIXES:
1. [fix 1]
2. [fix 2]
3. [fix 3]

CORRECTED_YAML:
```yaml
[complete corrected OpenAPI spec - WSO2 valid]
```"""


# ─────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────
def extract_score(text: str) -> int:
    for pattern in [r'SCORE:\s*(\d{1,3})', r'score[:\s]+(\d{1,3})\s*/\s*100', r'(\d{1,3})\s*/\s*100']:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            s = int(m.group(1))
            if 0 <= s <= 100:
                return s
    return 50


def compute_expert_scores(spectral_issues: list, opa_issues: list) -> tuple:
    """
    Calcule les scores Design et Securite programmatiquement
    depuis les vraies violations Spectral et OPA.
    Fiable — ne depend pas du LLM qui retourne toujours 50 par defaut.
    """
    design_errors   = len([i for i in spectral_issues if i.get('severity', 1) == 0])
    design_warnings = len([i for i in spectral_issues if i.get('severity', 1) == 1])
    design_penalty  = (design_errors * 10) + (design_warnings * 5)
    design_score    = max(0, 100 - design_penalty)

    opa_critical     = len([i for i in opa_issues if i.get('severity', 0) == 0])
    opa_major        = len([i for i in opa_issues if i.get('severity', 0) == 1])
    security_penalty = (opa_critical * 15) + (opa_major * 8)
    security_score   = max(0, 100 - security_penalty)

    print(f" [Scores] Design  : {design_errors} erreurs + {design_warnings} warnings -> {design_score}/100")
    print(f" [Scores] Securite: {opa_critical} critiques + {opa_major} majeurs -> {security_score}/100")

    return design_score, security_score


def parse_fixes_from_response(chairman_response: str, all_issues: list) -> list:
    fixes = []
    for i, issue in enumerate(all_issues[:12]):
        code     = issue.get('code', '')
        message  = issue.get('message', '')
        category = issue.get('category', 'design')
        options  = generate_fix_options(code, message, category)
        if options:
            fixes.append({"id": i, "code": code, "message": message,
                          "category": category,
                          "severity": "critical" if category == "security" else "high",
                          "options": options})
    return fixes


def generate_fix_options(code: str, message: str, category: str) -> list:
    code_lower = code.lower()
    msg_lower  = message.lower()
    if 'servers' in code_lower or 'servers' in msg_lower:
        return [
            {"label": "Production BIAT", "yaml": "servers:\n  - url: https://api.biat.com.tn/v1\n    description: Production BIAT"},
            {"label": "Production + Sandbox", "yaml": "servers:\n  - url: https://api.biat.com.tn/v1\n    description: Production BIAT\n  - url: https://sandbox.biat.com.tn/v1\n    description: Sandbox BIAT"},
        ]
    elif 'contact' in code_lower or 'contact' in msg_lower:
        return [
            {"label": "Equipe IT BIAT", "yaml": "contact:\n  name: Equipe IT BIAT\n  email: api-team@biat.com.tn"},
            {"label": "Gouvernance", "yaml": "contact:\n  name: API Governance Team\n  email: governance@biat.com.tn"},
        ]
    elif 'description' in code_lower or 'description' in msg_lower:
        return [
            {"label": "Standard BIAT", "yaml": "description: API bancaire BIAT conforme aux standards de gouvernance IT."},
        ]
    elif 'version' in code_lower or 'version' in msg_lower:
        return [{"label": "Version 1.0.0", "yaml": "version: 1.0.0"}]
    elif 'security' in code_lower or 'security' in msg_lower or category == 'security':
        return [
            {"label": "OAuth2 authorizationCode", "yaml": "security:\n  - OAuth2: []\ncomponents:\n  securitySchemes:\n    OAuth2:\n      type: oauth2\n      flows:\n        authorizationCode:\n          authorizationUrl: https://auth.biat.com.tn/oauth/authorize\n          tokenUrl: https://auth.biat.com.tn/oauth/token\n          scopes:\n            read: Lecture\n            write: Ecriture"},
        ]
    elif 'operationid' in code_lower:
        return [{"label": "Generer automatiquement", "yaml": "operationId: operation_auto_generated"}]
    elif 'tags' in code_lower or 'tags' in msg_lower:
        return [{"label": "Tag BIAT_Services", "yaml": "tags:\n  - BIAT_Services"}]
    elif 'parameter' in code_lower or 'param' in msg_lower:
        param_match = re.search(r'\{(\w+)\}', message)
        param_name  = param_match.group(1) if param_match else 'paramId'
        return [{"label": f"Declarer {param_name}", "yaml": f"parameters:\n  - name: {param_name}\n    in: path\n    required: true\n    schema:\n      type: string"}]
    else:
        return [{"label": "Appliquer suggestion IA", "yaml": f"# Fix for: {message[:50]}"}]


def compute_ia_eval(design_score, security_score, chairman_score, latencies,
                    all_issues, chairman_response,
                    # ── HITL : paramètres optionnels ──
                    rl_result=None):
    """
    Calcule les métriques d'évaluation du Council.
    rl_result : dict retourné par apply_weights_to_scores (optionnel)
    """
    scores    = [s for s in [design_score, security_score, chairman_score] if s > 0]
    avg       = sum(scores) / len(scores) if scores else 50
    std       = (sum((s - avg) ** 2 for s in scores) / len(scores)) ** 0.5 if len(scores) > 1 else 0
    agreement = max(0, 1 - std / 50)
    mentioned = sum(
        1 for issue in all_issues[:15]
        if issue.get('code','').lower() in chairman_response.lower()
        or any(w in chairman_response.lower()
               for w in re.split(r'\W+', issue.get('message','').lower())
               if len(w) > 4 and w not in ('must','have','present','empty','object','string','array'))
    )
    coverage = mentioned / min(len(all_issues), 15) if all_issues else 1.0

    result = {
        "design_score"    : design_score,
        "security_score"  : security_score,
        "chairman_score"  : chairman_score,
        "agreement_ratio" : round(agreement, 2),
        "issues_coverage" : round(coverage, 2),
        "latency_ms"      : {k: latencies.get(k, 0) for k in
                             ["design","security","design_review","security_review","chairman"]},
        "total_ms"        : sum(latencies.values()),
    }

    # ── HITL : ajout du score pondéré par le reward model ──
    if rl_result:
        result["rl_weighted_score"] = rl_result.get("weighted_score")
        result["rl_weights_used"]   = rl_result.get("weights_used")
        result["rl_contribution"]   = rl_result.get("contribution")

    return result


# ─────────────────────────────────────────
# RE-SCORING APRES CORRECTION
# ─────────────────────────────────────────
def rescore_after_correction(corrected_yaml: str) -> tuple:
    """
    Re-score la spec APRES correction yaml_builder
    via Spectral et OPA pour mesurer l amelioration reelle.
    """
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
        if os.path.exists(temp):
            os.remove(temp)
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
        if os.path.exists(input_file):
            os.remove(input_file)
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
# RUN LLM COUNCIL — 3 STAGES + QDRANT + HITL RL
# ═══════════════════════════════════════════════════════
def run_llm_council(db_id, spec_content, spectral_issues, opa_issues, all_issues, spec_id="unknown") -> int:
    latencies   = {}
    start_total = time.time()

    # QDRANT 1 — Blocage (>= 0.98)
    print(f" [Qdrant] Verification doublon strict (>= {DUP_BLOCK_THRESHOLD})...")
    dup_block = check_duplicate(spec_text=spec_content, threshold=DUP_BLOCK_THRESHOLD)
    if dup_block["is_duplicate"]:
        print(f" [Qdrant] BLOQUE : '{dup_block['similar_api']}' ({dup_block['similarity']*100:.0f}%)")
        update_db_ai(db_id, {"status": "duplicate_blocked", "similar_api": dup_block["similar_api"],
                              "similarity": dup_block["similarity"], "ai_score": None,
                              "corrected_yaml": "", "fixes": [],
                              "qdrant": {"level": "BLOCKED", **dup_block}})
        return -1

    # QDRANT 2 — Warning (>= 0.80)
    print(f" [Qdrant] Verification similarite warning (>= {DUP_WARN_THRESHOLD})...")
    dup_warn     = check_duplicate(spec_text=spec_content, threshold=DUP_WARN_THRESHOLD)
    qdrant_level = "NONE"
    if dup_warn["is_duplicate"]:
        print(f" [Qdrant] WARNING : similaire a '{dup_warn['similar_api']}' ({dup_warn['similarity']*100:.0f}%)")
        qdrant_level = "WARNING"
    else:
        print(f" [Qdrant] Pas de similarite detectee")

    # QDRANT 3 — RAG (>= 0.70)
    print(f" [Qdrant] Recuperation contexte RAG (>= {RAG_THRESHOLD})...")
    rag_context = get_rag_context(spec_content)
    if rag_context:
        print(f" [Qdrant] {len(rag_context)} API(s) similaires :")
        for ctx in rag_context:
            print(f"          -> {ctx['api_name']} (score: {ctx['score']})")
        if qdrant_level == "NONE":
            qdrant_level = "RAG_ONLY"
    else:
        print(f" [Qdrant] Aucun contexte RAG")

    # STAGE 1 — Experts
    print(f" [Council] STAGE 1 — Expert Design...")
    design_response, lat = call_llm(GROQ_MODEL, build_design_prompt(spec_content, spectral_issues, rag_context))
    latencies["design"] = lat

    print(f" [Council] STAGE 1 — Expert Securite...")
    security_response, lat = call_llm(GROQ_MODEL, build_security_prompt(spec_content, opa_issues, rag_context))
    latencies["security"] = lat

    # Scores calcules programmatiquement
    design_score, security_score = compute_expert_scores(spectral_issues, opa_issues)
    print(f" [Council] Stage 1 OK -> Design:{design_score} | Securite:{security_score}")

    # STAGE 2 — Peer Review
    print(f" [Council] STAGE 2 — Peer Review")
    design_review, lat = call_llm(GROQ_MODEL, build_design_review_security_prompt(security_response, spec_content))
    latencies["design_review"] = lat

    security_review, lat = call_llm(GROQ_MODEL, build_security_review_design_prompt(design_response, spec_content))
    latencies["security_review"] = lat
    print(f" [Council] Stage 2 OK")

    # STAGE 3 — Chairman
    print(f" [Council] STAGE 3 — Chairman Synthese")
    chairman_response, lat = call_llm(
        GROQ_MODEL,
        build_chairman_prompt(spec_content, design_response, security_response,
                              design_review, security_review, all_issues),
        timeout=60
    )
    latencies["chairman"] = lat
    chairman_score = extract_score(chairman_response)

    total_time = int((time.time() - start_total) * 1000)
    print(f" [Council] Termine en {total_time/1000:.1f}s | Design:{design_score} | Secu:{security_score} | Chairman:{chairman_score}")

    # yaml_builder
    fixes      = parse_fixes_from_response(chairman_response, all_issues)
    yaml_match = re.search(r'```yaml\s*(.*?)```', chairman_response, re.DOTALL)
    raw_yaml   = yaml_match.group(1).strip() if yaml_match else ""

    corrected_yaml, auto_corrections = build_compliant_yaml(raw_yaml, spec_content)
    print(f" [Builder] {len(auto_corrections)} corrections appliquees")
    for c in auto_corrections:
        print(f"   -> {c}")

    builder_boost = min(15, len(auto_corrections) // 3)
    boosted_score = min(98, chairman_score + builder_boost)
    if builder_boost > 0:
        print(f" [Council] Score booste : {chairman_score} + {builder_boost} = {boosted_score}")

    # RE-SCORING APRES CORRECTION
    print(f" [Rescore] Re-evaluation spec corrigee...")
    design_score_after, security_score_after = rescore_after_correction(corrected_yaml)
    print(f" [Rescore] Design  : {design_score} -> {design_score_after}/100 (delta: +{design_score_after - design_score}pts)")
    print(f" [Rescore] Securite: {security_score} -> {security_score_after}/100 (delta: +{security_score_after - security_score}pts)")

    # ── HITL : appliquer les poids dynamiques du reward model ──────────────
    print(f" [RL] Application des poids dynamiques...")
    rl_result = apply_weights_to_scores(design_score, security_score, boosted_score)
    rl_final_score = int(rl_result["weighted_score"])
    print(f" [RL] Score pondéré HITL : {rl_final_score}/100 (avant: {boosted_score})")
    # ───────────────────────────────────────────────────────────────────────

    ia_eval = compute_ia_eval(
        design_score, security_score, boosted_score,
        latencies, all_issues, chairman_response,
        rl_result=rl_result          # ← passé au compute_ia_eval
    )

    update_db_ai(db_id, {
        "chairman_response": chairman_response,
        "design_response"  : design_response,
        "security_response": security_response,
        "design_review"    : design_review,
        "security_review"  : security_review,
        "ai_score"         : boosted_score,
        # ── HITL ──
        "rl_final_score"   : rl_final_score,
        "rl_weights_used"  : rl_result.get("weights_used"),
        # ──────────
        "corrected_yaml"   : corrected_yaml,
        "fixes"            : fixes,
        "ia_eval"          : ia_eval,
        "model"            : GROQ_MODEL,
        "scores_before"    : {"design": design_score, "security": security_score},
        "scores_after"     : {"design": design_score_after, "security": security_score_after},
        "improvement"      : {"design": design_score_after - design_score,
                              "security": security_score_after - security_score},
        "qdrant": {
            "level"      : qdrant_level,
            "warned"     : dup_warn["is_duplicate"],
            "similar_api": dup_warn.get("similar_api") if dup_warn["is_duplicate"] else None,
            "similarity" : dup_warn.get("similarity")  if dup_warn["is_duplicate"] else None,
            "rag_used"   : len(rag_context) > 0,
            "rag_count"  : len(rag_context)
        }
    })
    print(f" [Council] Sauvegarde | agreement={ia_eval['agreement_ratio']} | coverage={ia_eval['issues_coverage']}")

    store_spec(spec_text=corrected_yaml, api_name=spec_id, metadata={
        "db_id": db_id, "chairman_score": boosted_score,
        "rl_final_score": rl_final_score,
        "auto_corrections": len(auto_corrections), "rag_used": len(rag_context) > 0,
        "qdrant_level": qdrant_level, "status": "validated"
    })

    # ── HITL : retourner le score pondéré plutôt que le raw chairman_score ──
    return rl_final_score


# ─────────────────────────────────────────
# CALLBACK
# ─────────────────────────────────────────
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
    print(f"           {status} | {score}/100 | Spectral:{len(spectral_issues)} OPA:{len(opa_issues)}")

    update_db_immediate(db_id, status, score, all_issues)
    notify_n8n(db_id, spec_id, status, score, all_issues)

    if score < 90:
        print(f" [Council] Score < 90 -> LLM Council active")
        ai_score = run_llm_council(db_id, content, spectral_issues, opa_issues, all_issues, spec_id)
        if ai_score == -1:
            print(f" [Council] Process bloque — doublon >= {DUP_BLOCK_THRESHOLD*100:.0f}%")
            return
        notify_n8n(db_id, spec_id, status, score, all_issues, ai_score=ai_score)
    else:
        print(f" [Council] Score >= 90 -> Spec conforme -> Skip")


# ─────────────────────────────────────────
# LANCEMENT
# ─────────────────────────────────────────
if __name__ == "__main__":
    print(f" [Qdrant] Initialisation...")
    init_collection()

    print(f" [Groq] Test connexion...")
    try:
        test_r, _ = call_llm(GROQ_MODEL, "Say OK", timeout=10)
        print(f" [Groq] OK — {GROQ_MODEL}")
    except Exception as e:
        print(f" [Groq] Erreur: {e}")

    try:
        connection = pika.BlockingConnection(
            pika.ConnectionParameters(host=RABBITMQ_HOST, heartbeat=600, blocked_connection_timeout=300)
        )
        channel = connection.channel()
        channel.queue_declare(queue=QUEUE_IN)
        channel.basic_consume(queue=QUEUE_IN, on_message_callback=callback, auto_ack=True)

        print(f'\n [*] LLM Council — {GROQ_MODEL}')
        print(f' [*] Qdrant BLOQUE  : >= {DUP_BLOCK_THRESHOLD*100:.0f}%')
        print(f' [*] Qdrant WARNING : >= {DUP_WARN_THRESHOLD*100:.0f}%')
        print(f' [*] Qdrant RAG     : >= {RAG_THRESHOLD*100:.0f}%')
        print(f' [*] HITL RL        : actif — poids dynamiques chargés depuis DB')
        print(f' [*] En attente de messages... (CTRL+C)\n')
        channel.start_consuming()

    except Exception as e:
        print(f" [!] Erreur RabbitMQ : {e}")