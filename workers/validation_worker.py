import pika
import subprocess
import json
import os
import sys
import requests
import yaml
import psycopg2
import math

# Ajouter le dossier parent au PATH pour trouver testing_engine
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from testing_engine import run_test_pipeline

RABBITMQ_HOST   = 'localhost'
QUEUE_IN        = 'spec.submitted'
QUEUE_OUT       = 'llm.council.request'
OPA_EXECUTABLE  = 'opa'
OPA_POLICY_PATH = './policies/biat_policy.rego'

DB_CONFIG = {
    "dbname": "governance_db", "user": "admin",
    "password": "password", "host": "localhost", "port": "5432"
}

# ── Jira auto-ticket config ──────────────────────────────────────────────────
JIRA_AUTO   = True
JIRA_BASE   = "https://ferjaouiaziz.atlassian.net"
JIRA_EMAIL  = "ferjaouiaziz@gmail.com"
JIRA_TOKEN  = "ATATT3xFfGF0y8Et3oD9zhQeGL2a97ScO1NRk7_GkwfQwGgSs-0A9gesotICg6_j_xZOfu-Xdv72BeHUw6yem5FFE3s1j7_pELoA3-ssbXe4DQbvgb1m9XJ9qE0irAStcqDNOvL1mTwDU3tQc70YnffokJIXbFRUhDcKyX7CHZ_NMG4TF9K3z8o=B31DCA6C"
JIRA_PROJ   = "SCRUM"
JIRA_THRESH = 90


def _get_or_create_epic(auth, headers) -> str | None:
    """Récupère ou crée l'epic BIAT Governance."""
    try:
        # Chercher l'epic existant
        r = requests.get(
            f"{JIRA_BASE}/rest/api/3/search",
            auth=auth, headers=headers,
            params={"jql": f'project={JIRA_PROJ} AND issuetype=Epic AND summary~"BIAT Governance"',
                    "maxResults": 1},
            timeout=10
        )
        issues = r.json().get("issues", [])
        if issues:
            epic_key = issues[0]["key"]
            print(f" [Jira] Epic existant : {epic_key}")
            return epic_key

        # Créer l'epic s'il n'existe pas
        r2 = requests.post(
            f"{JIRA_BASE}/rest/api/3/issue",
            auth=auth, headers=headers,
            json={"fields": {
                "project"  : {"key": JIRA_PROJ},
                "summary"  : "BIAT Governance — API Quality Control",
                "issuetype": {"name": "Epic"},
                "priority" : {"name": "High"},
                "description": {
                    "type": "doc", "version": 1,
                    "content": [{"type": "paragraph",
                                 "content": [{"type": "text",
                                              "text": "Epic regroupant tous les tickets de gouvernance API BIAT détectés automatiquement par la plateforme IA."}]}]
                }
            }},
            timeout=10
        )
        epic_key = r2.json().get("key")
        if epic_key:
            print(f" [Jira] Epic créé : {epic_key}")
        return epic_key
    except Exception as e:
        print(f" [Jira] Epic error : {e}")
        return None


def create_jira_ticket_auto(task_id, spec_id, score, issues_count, rl_score=None):
    if not JIRA_AUTO or not JIRA_TOKEN:
        return None
    if score >= JIRA_THRESH:
        print(f" [Jira] Score {score}% >= {JIRA_THRESH}% -> pas de ticket")
        return None

    # Priorité basée sur le score
    if score < 30:
        priority = "Highest"
        label    = "CRITIQUE"
    elif score < 50:
        priority = "High"
        label    = "ÉLEVÉ"
    elif score < 70:
        priority = "Medium"
        label    = "MOYEN"
    else:
        priority = "Low"
        label    = "FAIBLE"

    auth    = (JIRA_EMAIL, JIRA_TOKEN)
    headers = {"Content-Type": "application/json", "Accept": "application/json"}

    rl_info = f"\n• Score RL (après correction IA) : {rl_score}/100" if rl_score else ""

    summary = f"[BIAT-GOV] #{task_id} {spec_id} — Score {score:.0f}% [{label}]"

    desc = (
        f"🤖 Audit #{task_id} détecté automatiquement par BIAT Governance Platform.\n\n"
        f"📄 Spec soumise   : {spec_id}\n"
        f"📊 Score Spectral : {score:.0f}/100\n"
        f"⚠️  Violations    : {issues_count} règles non conformes\n"
        f"🎯 Seuil BIAT     : 90% minimum requis\n"
        f"🚦 Priorité       : {label}{rl_info}\n\n"
        f"✅ Action requise  : Révision et correction de la spec OpenAPI.\n"
        f"💡 Le Conseil IA (MoE) va proposer automatiquement un YAML corrigé."
    )

    # Récupérer/créer l'epic
    epic_key = _get_or_create_epic(auth, headers)

    # Construire le payload
    fields = {
        "project"    : {"key": JIRA_PROJ},
        "summary"    : summary,
        "description": {
            "type": "doc", "version": 1,
            "content": [{"type": "paragraph",
                         "content": [{"type": "text", "text": desc}]}]
        },
        "issuetype"  : {"name": "Story"},
        "priority"   : {"name": priority},
        "labels"     : ["biat-governance", "api-quality", "automated"],
    }

    # Ajouter parent epic si disponible
    if epic_key:
        fields["parent"] = {"key": epic_key}

    payload = {"fields": fields}

    try:
        r    = requests.post(f"{JIRA_BASE}/rest/api/3/issue",
                             auth=auth, headers=headers,
                             json=payload, timeout=10)
        data = r.json()
        key  = data.get("key", "")
        if key:
            print(f" [Jira] Ticket créé : {key} | Priorité: {priority} | Epic: {epic_key}")
            return {"key": key, "url": f"{JIRA_BASE}/browse/{key}", "epic": epic_key}
        else:
            print(f" [Jira] Erreur : {data}")
            return None
    except Exception as e:
        print(f" [Jira] Exception : {e}")
        return None


def clean_content(content):
    lines   = content.splitlines()
    cleaned = [line.strip('`') for line in lines]
    result  = '\n'.join(cleaned)
    result  = result.lstrip('\ufeff')
    result  = result.replace('```yaml','').replace('```json','').replace('```','')
    return result.strip()


def save_score_to_db(task_id, status, score, issues_count, issues_detail):
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute(
            """UPDATE audit_results
               SET status=%s, score=%s, issues_count=%s, issues_detail=%s
               WHERE id=%s""",
            (status, score, issues_count, json.dumps(issues_detail), task_id)
        )
        conn.commit(); cur.close(); conn.close()
        print(f" [DB] Score sauvegarde : #{task_id} -> {score:.1f}/100 ({status})")
    except Exception as e:
        print(f" [DB] Erreur : {e}")


def run_spectral(file_content):
    temp_file = "temp_spec.yaml"
    try:
        with open(temp_file, "w", encoding="utf-8") as f:
            f.write(file_content)
        process = subprocess.run(
            ['spectral','lint',temp_file,'-f','json','--quiet','--ruleset','./.spectral.yaml'],
            capture_output=True, text=True, encoding='utf-8', errors='replace', shell=True
        )
        if os.path.exists(temp_file): os.remove(temp_file)
        if not process.stdout.strip(): return []
        issues = json.loads(process.stdout)
        for issue in issues:
            issue['category'] = 'design'
            if isinstance(issue.get('message'), list):
                issue['message'] = ' '.join(issue['message'])
        return issues
    except Exception as e:
        print(f" [!] Erreur Spectral : {e}")
        return []


def run_opa(file_content):
    try:
        spec_dict = yaml.safe_load(file_content)
        if not isinstance(spec_dict, dict):
            return [{"code":"biat-yaml-invalid","message":"YAML invalide",
                     "severity":0,"path":[],"category":"security",
                     "range":{"start":{"line":0},"end":{"line":0}}}]
        input_file = "temp_opa_input.json"
        with open(input_file,"w",encoding="utf-8") as f:
            json.dump(spec_dict, f, ensure_ascii=False)
        process = subprocess.run(
            [OPA_EXECUTABLE,'eval','--input',input_file,'--data',OPA_POLICY_PATH,
             '--format','json','data.biat.api.governance.violations'],
            capture_output=True, text=True, encoding='utf-8', errors='replace', shell=True
        )
        if os.path.exists(input_file): os.remove(input_file)
        if process.returncode != 0 or not process.stdout.strip(): return []
        opa_result = json.loads(process.stdout)
        violations = (opa_result.get('result',[{}])[0]
                      .get('expressions',[{}])[0]
                      .get('value',[]))
        opa_issues = []
        for v in violations:
            opa_issues.append({
                "code"    : v.get('code','biat-policy-violation'),
                "message" : v.get('message','Violation BIAT'),
                "severity": v.get('severity',0),
                "path"    : v.get('path',[]),
                "category": v.get('category','security'),
                "range"   : {"start":{"line":0,"character":0},"end":{"line":0,"character":0}}
            })
        print(f" [OPA] {len(opa_issues)} violation(s)")
        return opa_issues
    except Exception as e:
        print(f" [!] Erreur OPA : {e}")
        return []


def compute_score(all_issues):
    structure_errors = 0
    naming_warns     = 0
    missing_warns    = 0
    pattern_errors   = 0
    biat_critical    = 0
    owasp_critical   = 0
    has_blocking     = False

    STRUCTURE_CODES   = {'biat-operation-id','biat-operation-tags','biat-info-contact',
                          'biat-info-contact-email','biat-path-params-declared','biat-components-schemas'}
    NAMING_CODES      = {'biat-path-kebab-case','biat-path-no-verbs','biat-operation-summary'}
    MISSING_CODES     = {'biat-operation-description','biat-parameter-description',
                          'biat-tags-root','biat-info-description'}
    PATTERN_CODES     = {'biat-response-400','biat-response-401','biat-response-403',
                          'biat-response-404-path','biat-http-methods','biat-post-201'}
    BIAT_CRITICAL     = {'biat-servers-present','biat-servers-https','biat-security-global',
                          'biat-oauth2-flow','biat-oauth2-urls-https','biat-operation-security'}
    OWASP_CRITICAL    = {'owasp:api2:2019-no-http-basic','owasp:api2:2019-no-api-keys-in-url',
                          'owasp:api2:2019-auth-insecure-schemes'}

    for issue in all_issues:
        code     = issue.get('code','').lower()
        severity = issue.get('severity',1)
        category = issue.get('category','design')
        if   code in STRUCTURE_CODES: structure_errors += 1
        elif code in NAMING_CODES:    naming_warns     += 1
        elif code in MISSING_CODES:   missing_warns    += 1
        elif code in PATTERN_CODES:   pattern_errors   += 1
        elif code in BIAT_CRITICAL:   biat_critical    += 1; has_blocking = True
        elif code in OWASP_CRITICAL:  owasp_critical   += 1; has_blocking = True
        else:
            if severity == 0 and category == 'security':
                biat_critical += 1; has_blocking = True
            elif severity == 0: structure_errors += 1
            else:               naming_warns     += 1

    minor_total   = naming_warns + missing_warns
    minor_penalty = 0 if minor_total == 0 else round(20 * math.log10(max(1, minor_total)))
    major_penalty    = (structure_errors * 20) + (pattern_errors * 15)
    blocking_penalty = (biat_critical * 25) + (owasp_critical * 25)
    quality_score    = max(0, 100 - minor_penalty - major_penalty - blocking_penalty)

    if has_blocking:                               status = "FAILED"
    elif quality_score >= 90 and structure_errors == 0: status = "PASSED"
    else:                                          status = "FAILED"

    print(f" [Score] structure={structure_errors}x20 + pattern={pattern_errors}x15 "
          f"+ blocking={biat_critical+owasp_critical}x25 + minor_log={minor_penalty} "
          f"-> {quality_score:.0f}/100 ({status})")
    return quality_score, status


def callback(ch, method, properties, body):
    message  = json.loads(body)
    db_id    = message.get('id')
    spec_id  = message.get('specId')
    content  = message.get('content')
    url      = message.get('url')
    msg_type = message.get('type')

    print(f"\n [x] Audit #{db_id} - {spec_id}")

    if msg_type in ('GIT','URL') and url:
        try:
            response = requests.get(url, timeout=15)
            response.raise_for_status()
            content = response.text
            print(f" [~] Telecharge - {len(content)} chars")
        except Exception as e:
            print(f" [!] Echec telechargement : {e}")
            return

    if not content:
        print(" [!] Contenu vide - abandon")
        return

    content = clean_content(content)
    print(f" [~] {len(content.splitlines())} lignes")

    spectral_issues = run_spectral(content)
    print(f" [Spectral] {len(spectral_issues)} issue(s)")

    opa_issues = run_opa(content)
    print(f" [OPA] {len(opa_issues)} violation(s)")

    all_issues            = spectral_issues + opa_issues
    quality_score, status = compute_score(all_issues)

    save_score_to_db(db_id, status, quality_score, len(all_issues), all_issues)

    result = {
        "id"            : db_id,
        "specId"        : spec_id,
        "content"       : content,
        "status"        : status,
        "score"         : quality_score,
        "errors_count"  : len([i for i in all_issues if i.get('severity',1)==0]),
        "warnings_count": len([i for i in all_issues if i.get('severity',1)==1]),
        "security_count": len([i for i in all_issues
                               if i.get('category')=='security' and i.get('severity',1)==0]),
        "issues"        : all_issues
    }

    # ── Testing sur YAML ORIGINAL (avant correction MoE) ──────────────────
    print(f" [Testing] Test du YAML original avant MoE...")
    test_original = run_test_pipeline(content, spec_id)
    testing_orig  = test_original.get("testing_pipeline", {})
    print(f" [Testing] Original: {testing_orig.get('status')} | "
          f"Pass rate: {testing_orig.get('summary', {}).get('pass_rate', 0)}%")

    # Sauvegarder les résultats du test original en DB
    try:
        conn_t = psycopg2.connect(**DB_CONFIG)
        cur_t  = conn_t.cursor()
        cur_t.execute(
            "UPDATE audit_results SET ai_analysis = "
            "COALESCE(ai_analysis, '{}'::jsonb) || %s::jsonb WHERE id = %s",
            (json.dumps({"testing_original": testing_orig}), db_id)
        )
        conn_t.commit(); cur_t.close(); conn_t.close()
    except Exception as e:
        print(f" [Testing] DB save error: {e}")

    ch.basic_publish(exchange='', routing_key=QUEUE_OUT,
                     body=json.dumps(result, ensure_ascii=False))
    print(f" [OK] #{db_id} -> LLM Council | Score: {quality_score:.1f}/100 | {status}")

    # ── Jira auto-ticket ─────────────────────────────────────────────────────
    jira_result = create_jira_ticket_auto(db_id, spec_id, quality_score, len(all_issues))
    if jira_result and jira_result.get("key"):
        try:
            conn = psycopg2.connect(**DB_CONFIG)
            cur  = conn.cursor()
            cur.execute("UPDATE audit_results SET jira_key = %s WHERE id = %s",
                        (jira_result["key"], db_id))
            conn.commit(); cur.close(); conn.close()
            print(f" [Jira] jira_key {jira_result['key']} sauvegarde DB #{db_id}")
        except Exception as e:
            print(f" [Jira] Erreur save jira_key : {e}")


if __name__ == "__main__":
    try:
        r = subprocess.run([OPA_EXECUTABLE,'version'],capture_output=True,text=True,shell=True)
        print(f" [OPA] {r.stdout.splitlines()[0]}")
    except Exception:
        print(" [!] OPA introuvable")

    if not os.path.exists(OPA_POLICY_PATH):
        print(f" [!] Policy introuvable : {OPA_POLICY_PATH}")
    else:
        print(f" [OPA] Policy chargee : {OPA_POLICY_PATH}")

    try:
        connection = pika.BlockingConnection(pika.ConnectionParameters(host=RABBITMQ_HOST))
        channel    = connection.channel()
        channel.queue_declare(queue=QUEUE_IN)
        channel.queue_declare(queue=QUEUE_OUT)
        channel.basic_consume(queue=QUEUE_IN, on_message_callback=callback, auto_ack=True)
        print('\n [*] Validation Worker - Spectral + OPA + Jira auto')
        print(' [*] En attente de messages... (CTRL+C)\n')
        channel.start_consuming()
    except Exception as e:
        print(f" [!] Erreur RabbitMQ : {e}")