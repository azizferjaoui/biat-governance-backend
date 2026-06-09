import psycopg2
import json

DB_CONFIG = {
    "dbname": "governance_db",
    "user": "admin",
    "password": "password",
    "host": "localhost",
    "port": "5432"
}

def init_db():
    try:
        conn   = psycopg2.connect(**DB_CONFIG)
        cursor = conn.cursor()

        # ── Table principale ─────────────────────────────────────────────────
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS audit_results (
                id           SERIAL PRIMARY KEY,
                spec_id      TEXT NOT NULL,
                source       TEXT,
                status       TEXT,
                score        FLOAT,
                issues_count INTEGER,
                issues_detail JSONB,
                ai_analysis  JSONB,
                timestamp    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Migration colonnes manquantes
        cursor.execute('ALTER TABLE audit_results ADD COLUMN IF NOT EXISTS issues_detail JSONB;')
        cursor.execute('ALTER TABLE audit_results ADD COLUMN IF NOT EXISTS ai_analysis   JSONB;')
        cursor.execute('ALTER TABLE audit_results ADD COLUMN IF NOT EXISTS jira_key VARCHAR(50);')

        # FIX : migrer score de INTEGER à FLOAT si nécessaire
        cursor.execute("""
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_name='audit_results'
                    AND column_name='score'
                    AND data_type='integer'
                ) THEN
                    ALTER TABLE audit_results ALTER COLUMN score TYPE FLOAT;
                END IF;
            END $$;
        """)

        # ── HITL — Types ENUM ────────────────────────────────────────────────
        cursor.execute("""
            DO $$ BEGIN
                CREATE TYPE feedback_type_enum AS ENUM
                    ('approve', 'reject', 'score_delta', 'correction');
            EXCEPTION WHEN duplicate_object THEN NULL;
            END $$;
        """)
        cursor.execute("""
            DO $$ BEGIN
                CREATE TYPE expert_id_enum AS ENUM ('design', 'security', 'chairman');
            EXCEPTION WHEN duplicate_object THEN NULL;
            END $$;
        """)

        # ── HITL — Table human_feedback ──────────────────────────────────────
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS human_feedback (
                id              SERIAL PRIMARY KEY,
                api_id          INTEGER NOT NULL
                                    REFERENCES audit_results(id) ON DELETE CASCADE,
                user_id         VARCHAR(100) NOT NULL,
                feedback_type   feedback_type_enum NOT NULL,
                expert          expert_id_enum,
                score_delta     SMALLINT CHECK (score_delta IN (-1, 0, 1)),
                correction_yaml TEXT,
                comment         TEXT,
                created_at      TIMESTAMPTZ DEFAULT NOW()
            );
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_feedback_expert
                ON human_feedback(expert, created_at DESC);
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_feedback_api
                ON human_feedback(api_id);
        """)

        # ── HITL — Table expert_weights ──────────────────────────────────────
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS expert_weights (
                expert         expert_id_enum PRIMARY KEY,
                weight         FLOAT   NOT NULL DEFAULT 1.0,
                total_feedback INTEGER NOT NULL DEFAULT 0,
                positive_rate  FLOAT   NOT NULL DEFAULT 0.5,
                updated_at     TIMESTAMPTZ DEFAULT NOW()
            );
        """)

        cursor.execute("SELECT COUNT(*) FROM expert_weights;")
        if cursor.fetchone()[0] == 0:
            cursor.execute("""
                INSERT INTO expert_weights (expert) VALUES
                    ('design'), ('security'), ('chairman');
            """)
            print(" [DB] expert_weights initialisés à 1.0")

        conn.commit()
        cursor.close()
        conn.close()
        print(" [DB] PostgreSQL connectée — tables audit_results + HITL vérifiées.")

    except Exception as e:
        print(f" [DB] Erreur initialisation : {e}")


def save_audit_result(spec_id, source, status, score, issues_count, issues_detail=None):
    try:
        conn   = psycopg2.connect(**DB_CONFIG)
        cursor = conn.cursor()
        issues_json = json.dumps(issues_detail) if issues_detail is not None else None
        cursor.execute('''
            INSERT INTO audit_results (spec_id, source, status, score, issues_count, issues_detail)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id
        ''', (spec_id, source, status, score, issues_count, issues_json))
        new_id = cursor.fetchone()[0]
        conn.commit()    # ← FIX : commit explicite
        cursor.close()
        conn.close()
        return new_id
    except Exception as e:
        print(f" [DB] Erreur insertion : {e}")
        return None


def update_audit_result(task_id, status, score, issues_count, issues_detail=None, ai_analysis=None):
    """
    Met à jour une tâche PENDING avec les résultats finaux.
    """
    try:
        conn   = psycopg2.connect(**DB_CONFIG)
        cursor = conn.cursor()

        issues_json      = json.dumps(issues_detail) if issues_detail  is not None else None
        ai_analysis_json = json.dumps(ai_analysis)   if ai_analysis    is not None else None

        cursor.execute('''
            UPDATE audit_results
            SET status        = %s,
                score         = %s,
                issues_count  = %s,
                issues_detail = %s,
                ai_analysis   = %s
            WHERE id = %s
        ''', (status, score, issues_count, issues_json, ai_analysis_json, task_id))

        conn.commit()    # ← FIX : commit explicite
        cursor.close()
        conn.close()
        print(f" [DB] Tâche {task_id} mise à jour → {status} | score={score} | issues={issues_count}")
    except Exception as e:
        print(f" [DB] Erreur update : {e}")


def save_feedback(api_id: int, user_id: str, feedback_type: str,
                  expert: str = None, score_delta: int = None,
                  correction_yaml: str = None, comment: str = None) -> int:
    try:
        conn   = psycopg2.connect(**DB_CONFIG)
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO human_feedback
                (api_id, user_id, feedback_type, expert, score_delta, correction_yaml, comment)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id;
        """, (api_id, user_id, feedback_type, expert, score_delta, correction_yaml, comment))
        row_id = cursor.fetchone()[0]
        conn.commit()
        cursor.close()
        conn.close()
        print(f" [HITL] Feedback #{row_id} enregistré — type={feedback_type} expert={expert}")
        return row_id
    except Exception as e:
        print(f" [HITL] Erreur save_feedback : {e}")
        return -1


def get_expert_weights() -> dict:
    try:
        conn   = psycopg2.connect(**DB_CONFIG)
        cursor = conn.cursor()
        cursor.execute("SELECT expert, weight FROM expert_weights;")
        rows   = cursor.fetchall()
        cursor.close()
        conn.close()
        return {r[0]: r[1] for r in rows}
    except Exception as e:
        print(f" [HITL] Erreur get_expert_weights : {e}")
        return {"design": 1.0, "security": 1.0, "chairman": 1.0}


def update_expert_weight(expert: str, new_weight: float,
                          total_feedback: int, positive_rate: float):
    try:
        conn   = psycopg2.connect(**DB_CONFIG)
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE expert_weights
            SET weight         = %s,
                total_feedback = %s,
                positive_rate  = %s,
                updated_at     = NOW()
            WHERE expert = %s;
        """, (new_weight, total_feedback, positive_rate, expert))
        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        print(f" [HITL] Erreur update_expert_weight : {e}")


def get_feedback_for_expert(expert: str, window_days: int = 30) -> list:
    try:
        conn   = psycopg2.connect(**DB_CONFIG)
        cursor = conn.cursor()
        cursor.execute("""
            SELECT score_delta FROM human_feedback
            WHERE expert        = %s
              AND feedback_type = 'score_delta'
              AND created_at    >= NOW() - INTERVAL '%s days';
        """, (expert, window_days))
        rows   = cursor.fetchall()
        cursor.close()
        conn.close()
        return [r[0] for r in rows]
    except Exception as e:
        print(f" [HITL] Erreur get_feedback_for_expert : {e}")
        return []


def mark_api_approved(api_id: int, user_id: str, comment: str = None):
    save_feedback(api_id, user_id, "approve", comment=comment)
    try:
        conn   = psycopg2.connect(**DB_CONFIG)
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE audit_results SET status = 'HUMAN_APPROVED' WHERE id = %s;
        """, (api_id,))
        conn.commit()
        cursor.close()
        conn.close()
        print(f" [HITL] API #{api_id} HUMAN_APPROVED")
    except Exception as e:
        print(f" [HITL] Erreur mark_api_approved : {e}")


def mark_api_rejected(api_id: int, user_id: str, comment: str = None):
    save_feedback(api_id, user_id, "reject", comment=comment)
    try:
        conn   = psycopg2.connect(**DB_CONFIG)
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE audit_results SET status = 'HUMAN_REJECTED' WHERE id = %s;
        """, (api_id,))
        conn.commit()
        cursor.close()
        conn.close()
        print(f" [HITL] API #{api_id} HUMAN_REJECTED")
    except Exception as e:
        print(f" [HITL] Erreur mark_api_rejected : {e}")