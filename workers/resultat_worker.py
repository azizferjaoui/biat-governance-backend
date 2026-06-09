import pika
import json
import psycopg2
import requests
from datetime import datetime

# Ce worker n'est plus dans le chemin critique
# Il sert uniquement de backup/fallback si council_worker ne traite pas le message
# La notification n8n et l'update DB sont maintenant dans llm_council_worker

DB_CONFIG = {
    "dbname": "governance_db",
    "user":   "admin",
    "password": "password",
    "host":   "localhost",
    "port":   "5432"
}

N8N_WEBHOOK = "http://localhost:5678/webhook/governance-failed"


def init_database():
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS audit_results (
                id            SERIAL PRIMARY KEY,
                spec_id       TEXT NOT NULL,
                source        TEXT,
                status        TEXT,
                score         INTEGER,
                issues_count  INTEGER,
                issues_detail JSONB,
                ai_analysis   JSONB,
                timestamp     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        cur.execute("ALTER TABLE audit_results ADD COLUMN IF NOT EXISTS ai_analysis JSONB;")
        conn.commit()
        cur.close()
        conn.close()
        print(" [DB] Table audit_results prête.")
    except Exception as e:
        print(f" [DB] Erreur connexion : {e}")


def callback(ch, method, properties, body):
    data = json.loads(body)

    task_id    = data.get('id')
    spec_id    = data.get('specId', 'N/A')
    status     = data.get('status', 'FAILED')
    score      = data.get('score', 0)
    all_issues = data.get('issues', [])
    ai_analysis = data.get('ai_analysis')

    # Score IA — peut être None si LLM Council pas encore fini
    ai_score = None
    if ai_analysis and isinstance(ai_analysis, dict):
        ai_score = ai_analysis.get('ai_score')

    print(f"\n [x] ═══ Résultats Tâche #{task_id} — {spec_id} ═══")
    print(f" [AI] Score IA : {ai_score if ai_score is not None else 'En cours...'}/100")

    spectral_issues = [i for i in all_issues if i.get('category') == 'design']
    opa_issues      = [i for i in all_issues if i.get('category') == 'security']
    spectral_errors = [i for i in spectral_issues if i.get('severity', 1) == 0]
    spectral_warns  = [i for i in spectral_issues if i.get('severity', 1) == 1]
    opa_errors      = [i for i in opa_issues if i.get('severity', 1) == 0]

    spectral_ok = len(spectral_errors) == 0
    opa_ok      = len(opa_errors) == 0
    score_ok    = score >= 90 and spectral_ok

    spectral_status = "PASSED" if spectral_ok else "FAILED"
    opa_status      = "PASSED" if opa_ok else "FAILED"
    score_status    = "PASSED" if score_ok else "FAILED"

    # n8n — uniquement si pas encore notifié par council_worker
    # (évite les doublons, council_worker notifie déjà)
    if ai_analysis and ai_analysis.get('pending'):
        print(f" [n8n] Notification déjà envoyée par council_worker — skip")
    else:
        payload = {
            "spec_name":       spec_id,
            "task_id":         task_id,
            "status":          status,
            "score":           score,
            "score_value":     score,
            "threshold":       90,
            "timestamp":       datetime.now().strftime("%d/%m/%Y à %H:%M:%S"),
            "spectral_status": spectral_status,
            "spectral_errors": len(spectral_errors),
            "spectral_warnings": len(spectral_warns),
            "spectral_summary": (
                f"Aucune erreur de design. {len(spectral_warns)} warning(s)."
                if spectral_ok else
                f"{len(spectral_errors)} erreur(s) de design, {len(spectral_warns)} warning(s)."
            ),
            "opa_status":    opa_status,
            "opa_violations": len(opa_errors),
            "opa_summary": (
                "Aucune violation de politique de sécurité."
                if opa_ok else
                f"{len(opa_errors)} violation(s) de politique BIAT détectée(s)."
            ),
            "score_status":  score_status,
            "score_summary": (
                f"Score {score}/100 — dépasse le seuil de 90%."
                if score_ok else
                f"Score {score}/100 — en dessous du seuil de 90%."
            ),
            "final_summary": (
                f"API '{spec_id}' validée et publiée sur WSO2. Score : {score}/100."
                if status == "PASSED" else
                f"API '{spec_id}' rejetée. {len(all_issues)} problème(s) à corriger."
            ),
            "total_issues":   len(all_issues),
            "security_count": len(opa_errors),
            "design_count":   len(spectral_errors),
            "warnings_count": len(spectral_warns),
            "ai_score":       ai_score,
            "ai_analyzed":    ai_score is not None,
        }
        try:
            r = requests.post(N8N_WEBHOOK, json=payload, timeout=5)
            print(f" [n8n] Alerte envoyée → HTTP {r.status_code}")
        except Exception as e:
            print(f" [n8n] Inaccessible : {e}")

    # Update PostgreSQL si ai_analysis contient une vraie réponse
    if ai_analysis and ai_analysis.get('chairman_response'):
        try:
            conn = psycopg2.connect(**DB_CONFIG)
            cur  = conn.cursor()
            cur.execute(
                "UPDATE audit_results SET ai_analysis=%s WHERE id=%s",
                (json.dumps(ai_analysis), task_id)
            )
            conn.commit()
            cur.close()
            conn.close()
            print(f" [DB] ai_analysis mis à jour #{task_id}")
        except Exception as e:
            print(f" [DB] Erreur : {e}")

    print(f" [✓] Spectral:{spectral_status} | OPA:{opa_status} | Score:{score_status} | Final:{status}")


if __name__ == "__main__":
    init_database()
    try:
        connection = pika.BlockingConnection(pika.ConnectionParameters(host='localhost'))
        channel    = connection.channel()
        channel.queue_declare(queue='validation.result')
        channel.basic_consume(queue='validation.result', on_message_callback=callback, auto_ack=True)
        print('\n [*] ══════════════════════════════════════════')
        print(' [*]  Result Worker — BIAT Governance Engine   ')
        print(' [*]  En attente de résultats... (CTRL+C)      ')
        print(' [*] ══════════════════════════════════════════\n')
        channel.start_consuming()
    except Exception as e:
        print(f" [!] Erreur RabbitMQ : {e}")