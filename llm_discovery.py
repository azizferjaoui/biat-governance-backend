"""
llm_discovery.py — Auto-détection et benchmark des nouveaux LLMs Groq
Se lance en tâche de fond, vérifie toutes les 6 heures si un nouveau
modèle plus performant est disponible sur Groq.
"""
import requests, json, time, os, psycopg2, yaml
from datetime import datetime

GROQ_API_KEY = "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"
GROQ_BASE    = "https://api.groq.com/openai/v1"

# Modèles Groq à exclure (embedding, audio, vision only)
EXCLUDED_KEYWORDS = ["whisper", "embed", "guard", "vision", "tts", "distil"]

# Spec de test standard BIAT pour benchmarker les LLMs
TEST_SPEC = """
openapi: 3.0.3
info:
  title: Test API
  version: 1.0.0
paths:
  /GetPaiements:
    get:
      responses:
        '200':
          description: OK
  /CreatePaiement:
    post:
      requestBody:
        content:
          application/json:
            schema:
              type: object
              properties:
                Amount:
                  type: number
      responses:
        '200':
          description: OK
"""

DB_CONFIG = {
    "dbname": "governance_db", "user": "admin",
    "password": "password", "host": "localhost", "port": "5432"
}

def _init_db():
    """Créer la table llm_benchmark si elle n'existe pas."""
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS llm_benchmark (
                id           SERIAL PRIMARY KEY,
                model_id          TEXT NOT NULL UNIQUE,
                model_name        TEXT,
                score             FLOAT DEFAULT 0,
                response_ms       INTEGER DEFAULT 0,
                yaml_quality      FLOAT DEFAULT 0,
                is_active         BOOLEAN DEFAULT FALSE,
                is_new            BOOLEAN DEFAULT FALSE,
                tested_at         TIMESTAMP DEFAULT NOW(),
                context_len       INTEGER DEFAULT 0,
                throughput_tps    FLOAT DEFAULT 0,
                completion_tokens INTEGER DEFAULT 0,
                notes             TEXT
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS llm_discovery_log (
                id         SERIAL PRIMARY KEY,
                event      TEXT,
                model_id   TEXT,
                details    TEXT,
                created_at TIMESTAMP DEFAULT NOW()
            );
        """)
        # Ajouter UNIQUE si pas encore présent
        try:
            cur.execute("ALTER TABLE llm_benchmark ADD CONSTRAINT llm_benchmark_model_id_unique UNIQUE (model_id)")
            conn.commit()
        except Exception:
            conn.rollback()

        # Ajouter colonnes throughput si manquantes
        for col, typ in [("throughput_tps", "FLOAT DEFAULT 0"),
                         ("completion_tokens", "INTEGER DEFAULT 0")]:
            try:
                cur.execute(f"ALTER TABLE llm_benchmark ADD COLUMN {col} {typ}")
                conn.commit()
                print(f" [Discovery] Colonne {col} ajoutée")
            except Exception:
                conn.rollback()

        conn.commit(); cur.close(); conn.close()
        print(" [Discovery] Tables DB initialisées")
    except Exception as e:
        print(f" [Discovery] DB init erreur : {e}")

def _get_available_models() -> list:
    """Récupérer tous les modèles disponibles sur Groq."""
    try:
        r = requests.get(
            f"{GROQ_BASE}/models",
            headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
            timeout=10
        )
        if r.status_code == 200:
            models = r.json().get("data", [])
            # Filtrer seulement les LLMs de chat (pas audio, embed, etc.)
            chat_models = [
                m for m in models
                if not any(kw in m.get("id","").lower() for kw in EXCLUDED_KEYWORDS)
                and m.get("object") == "model"
            ]
            print(f" [Discovery] {len(chat_models)} modèles chat disponibles sur Groq")
            return chat_models
        else:
            print(f" [Discovery] Erreur API Groq : {r.status_code}")
            return []
    except Exception as e:
        print(f" [Discovery] Exception : {e}")
        return []

def _get_known_models() -> set:
    """Récupérer les modèles déjà testés depuis la DB."""
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute("SELECT model_id FROM llm_benchmark WHERE score > 0")
        known = {row[0] for row in cur.fetchall()}
        cur.close(); conn.close()
        print(f" [Discovery] {len(known)} modèles connus en DB")
        return known
    except Exception as e:
        print(f" [Discovery] DB known models erreur: {e}")
        return set()

def _benchmark_model(model_id: str) -> dict:
    """
    Tester un modèle sur la spec BIAT standard.
    Retourne un dict avec score qualité et temps de réponse.
    """
    print(f" [Discovery] Test de {model_id}...")
    start = time.time()

    prompt = f"""Tu es un expert API bancaire BIAT. 
Corrige cette spec OpenAPI pour qu'elle soit conforme aux standards BIAT/WSO2.
Ajoute : operationId, tags, description, security OAuth2, contact, servers HTTPS.
Retourne UNIQUEMENT le YAML corrigé, rien d'autre.

Spec à corriger :
{TEST_SPEC}"""

    try:
        r = requests.post(
            f"{GROQ_BASE}/chat/completions",
            headers={
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "Content-Type" : "application/json"
            },
            json={
                "model"      : model_id,
                "messages"   : [{"role": "user", "content": prompt}],
                "max_tokens" : 1500,
                "temperature": 0.1
            },
            timeout=30
        )

        duration_ms = int((time.time() - start) * 1000)

        if r.status_code != 200:
            print(f" [Discovery] {model_id} → HTTP {r.status_code}")
            return {"score": 0, "duration_ms": duration_ms, "error": r.text[:100]}

        resp_json  = r.json()
        content    = resp_json["choices"][0]["message"]["content"]
        usage      = resp_json.get("usage", {})
        completion_tokens = usage.get("completion_tokens", 0)
        prompt_tokens     = usage.get("prompt_tokens", 0)

        # Calculer throughput (tokens/s)
        throughput = round(completion_tokens / (duration_ms / 1000), 1) if duration_ms > 0 else 0

        # Scorer la qualité du YAML produit
        score = _score_yaml_quality(content)

        print(f" [Discovery] {model_id} → score={score:.1f} | {duration_ms}ms | {throughput} tok/s")
        return {
            "score"            : score,
            "duration_ms"      : duration_ms,
            "throughput_tps"   : throughput,
            "completion_tokens": completion_tokens,
            "prompt_tokens"    : prompt_tokens,
            "content"          : content[:200],
            "error"            : None
        }

    except Exception as e:
        duration_ms = int((time.time() - start) * 1000)
        print(f" [Discovery] {model_id} erreur : {e}")
        return {"score": 0, "duration_ms": duration_ms, "error": str(e)}

def _score_yaml_quality(content: str) -> float:
    """
    Scorer la qualité d'un YAML corrigé par un LLM.
    Score de 0 à 100 basé sur la présence des éléments requis BIAT.
    """
    score = 0
    checks = {
        "operationId"      : 10,  # opérations identifiées
        "tags"             : 10,  # tags présents
        "description"      : 10,  # descriptions
        "security"         : 15,  # sécurité OAuth2
        "contact"          : 10,  # contact défini
        "https://"         : 10,  # serveurs HTTPS
        "authorizationCode": 15,  # flow OAuth2 correct
        "401"              : 5,   # code d'erreur 401
        "403"              : 5,   # code d'erreur 403
        "openapi: 3"       : 10,  # version OpenAPI correcte
    }
    for keyword, points in checks.items():
        if keyword.lower() in content.lower():
            score += points

    # Pénalité si le modèle a retourné du texte en plus du YAML
    if "```yaml" in content or "voici" in content.lower() or "here is" in content.lower():
        score -= 5

    return max(0, min(100, score))

def _get_current_best() -> tuple:
    """Retourner le meilleur modèle actuel et son score."""
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute("""
            SELECT model_id, score FROM llm_benchmark
            WHERE is_active = TRUE
            ORDER BY score DESC LIMIT 1
        """)
        row = cur.fetchone()
        cur.close(); conn.close()
        if row:
            return row[0], row[1]
        return "openai/gpt-oss-120b", 0
    except:
        return "openai/gpt-oss-120b", 0

def _save_benchmark(model_id: str, result: dict, is_new: bool, is_active: bool = False):
    """Sauvegarder le résultat du benchmark en DB."""
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()

        # Désactiver l'ancien modèle actif si on active un nouveau
        if is_active:
            cur.execute("UPDATE llm_benchmark SET is_active = FALSE")

        # DELETE + INSERT au lieu de ON CONFLICT (pas de contrainte UNIQUE)
        cur.execute("DELETE FROM llm_benchmark WHERE model_id = %s", (model_id,))
        cur.execute("""
            INSERT INTO llm_benchmark
                (model_id, score, response_ms, yaml_quality, is_active, is_new, notes,
                 throughput_tps, completion_tokens)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            model_id,
            result.get("score", 0),
            result.get("duration_ms", 0),
            result.get("score", 0),
            is_active,
            is_new,
            result.get("error") or f"Score: {result.get('score',0)} | {result.get('throughput_tps',0)} tok/s",
            result.get("throughput_tps", 0),
            result.get("completion_tokens", 0)
        ))
        conn.commit(); cur.close(); conn.close()
    except Exception as e:
        print(f" [Discovery] Save erreur : {e}")

def _log_event(event: str, model_id: str, details: str):
    """Logger un événement de découverte."""
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute(
            "INSERT INTO llm_discovery_log (event, model_id, details) VALUES (%s, %s, %s)",
            (event, model_id, details)
        )
        conn.commit(); cur.close(); conn.close()
    except:
        pass

def _update_active_model_in_config(model_id: str):
    """
    Mettre à jour le modèle actif dans les workers.
    Écrit dans un fichier de config lu par llm_council_worker.py
    """
    config = {
        "active_model"  : model_id,
        "updated_at"    : datetime.now().isoformat(),
        "auto_selected" : True
    }
    config_path = os.path.join(os.path.dirname(__file__), "llm_config.json")
    with open(config_path, "w") as f:
        json.dump(config, f, indent=2)
    print(f" [Discovery] ✓ Config mise à jour → {model_id}")

def run_discovery_cycle():
    """
    Un cycle complet de découverte et benchmark.
    1. Lister les modèles Groq disponibles
    2. Détecter les nouveaux (non connus)
    3. Benchmarker les nouveaux
    4. Basculer si meilleur score
    """
    print(f"\n [Discovery] ══════════════════════════════════")
    print(f" [Discovery] Cycle démarré : {datetime.now().strftime('%Y-%m-%d %H:%M')}")

    available = _get_available_models()
    known     = _get_known_models()
    current_model, current_score = _get_current_best()

    print(f" [Discovery] Modèle actuel : {current_model} (score={current_score:.1f})")

    # Détecter les nouveaux modèles
    new_models = [
        m for m in available
        if m["id"] not in known
    ]

    if not new_models:
        print(f" [Discovery] Aucun nouveau modèle détecté")
        return

    print(f" [Discovery] {len(new_models)} nouveau(x) modèle(s) détecté(s) !")
    for m in new_models:
        print(f"   → {m['id']}")

    # Benchmarker chaque nouveau modèle
    best_new_model  = None
    best_new_score  = 0
    best_new_result = None

    for model in new_models:
        model_id = model["id"]
        _log_event("DETECTED", model_id, f"Nouveau modèle Groq détecté")

        result = _benchmark_model(model_id)
        _save_benchmark(model_id, result, is_new=True, is_active=False)

        if result["score"] > best_new_score:
            best_new_score  = result["score"]
            best_new_model  = model_id
            best_new_result = result

    # Comparer avec le modèle actuel
    if best_new_model and best_new_score > current_score:
        print(f"\n [Discovery] 🚀 NOUVEAU MEILLEUR MODÈLE DÉTECTÉ !")
        print(f" [Discovery]    {current_model} (score={current_score:.1f})")
        print(f" [Discovery] →  {best_new_model} (score={best_new_score:.1f})")

        # Basculer vers le nouveau modèle
        _save_benchmark(best_new_model, best_new_result, is_new=True, is_active=True)
        _update_active_model_in_config(best_new_model)
        _log_event(
            "UPGRADED",
            best_new_model,
            f"Remplace {current_model} · score {current_score:.1f} → {best_new_score:.1f}"
        )
        print(f" [Discovery] ✓ Basculé vers {best_new_model}")
    else:
        print(f" [Discovery] Modèle actuel {current_model} reste le meilleur")

    # Après le cycle, retirer le badge NEW de tous les modèles testés
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute("UPDATE llm_benchmark SET is_new = FALSE WHERE is_new = TRUE AND score > 0")
        conn.commit(); cur.close(); conn.close()
        print(f" [Discovery] Badges NEW retirés")
    except Exception as e:
        print(f" [Discovery] Reset NEW erreur : {e}")

def run_scheduler(interval_hours: int = 6):
    """
    Lancer le scheduler — vérifie toutes les X heures.
    """
    _init_db()
    print(f" [Discovery] Scheduler démarré — vérification toutes les {interval_hours}h")
    print(f" [Discovery] Modèles Groq exclus : {EXCLUDED_KEYWORDS}")

    while True:
        try:
            run_discovery_cycle()
        except Exception as e:
            print(f" [Discovery] Erreur cycle : {e}")
        print(f" [Discovery] Prochain cycle dans {interval_hours}h...")
        time.sleep(interval_hours * 3600)

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--now":
        # Mode test : lancer un cycle immédiatement
        _init_db()
        run_discovery_cycle()
    else:
        run_scheduler(interval_hours=6)