"""
llm_fallback.py — Système de fallback automatique LLM pour BIAT Governance
Gère : rate limit, provider down, timeout, quota dépassé
Auto-switch vers le meilleur modèle disponible
"""
import json, os, time, requests
from typing import Optional

# ── Config ────────────────────────────────────────────────────
GROQ_API_KEY = os.getenv("GROQ_API_KEY",
    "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")
GROQ_BASE    = "https://api.groq.com/openai/v1"
CONFIG_PATH  = os.path.join(os.path.dirname(__file__), "llm_config.json")

# ── Priorité des modèles fallback (ordre de préférence) ───────
FALLBACK_CHAIN = [
    "openai/gpt-oss-120b",       # Champion actuel
    "openai/gpt-oss-20b",        # Fallback 1 — rapide
    "llama-3.3-70b-versatile",   # Fallback 2 — open source
    "llama-3.1-8b-instant",      # Fallback 3 — ultra rapide
    "meta-llama/llama-4-scout-17b-16e-instruct",  # Fallback 4
    "qwen/qwen3-32b",            # Fallback 5
    "groq/compound-mini",        # Fallback 6 — dernier recours
]

# ── Domaines bancaires → modèle recommandé ────────────────────
DOMAIN_MODELS = {
    "swift"       : "openai/gpt-oss-120b",
    "credit"      : "openai/gpt-oss-20b",
    "kyc"         : "llama-3.3-70b-versatile",
    "carte"       : "openai/gpt-oss-120b",
    "paiement"    : "openai/gpt-oss-20b",
    "virement"    : "openai/gpt-oss-120b",
    "authentif"   : "llama-3.3-70b-versatile",
    "notification": "llama-3.1-8b-instant",
    "default"     : "openai/gpt-oss-120b",
}

# ── État du fallback en mémoire ────────────────────────────────
_failed_models: dict = {}   # model_id → timestamp d'échec
_COOLDOWN_SEC  = 300        # 5 min avant de réessayer un modèle


def get_active_model() -> str:
    """Retourne le modèle actif depuis llm_config.json."""
    try:
        with open(CONFIG_PATH) as f:
            return json.load(f).get("active_model", FALLBACK_CHAIN[0])
    except:
        return FALLBACK_CHAIN[0]


def select_model_for_domain(spec_content: str) -> str:
    """Sélectionne le modèle optimal selon le domaine bancaire détecté."""
    content_lower = spec_content.lower()
    for domain, model in DOMAIN_MODELS.items():
        if domain in content_lower:
            # Vérifier que ce modèle n'est pas en cooldown
            if not _is_failed(model):
                return model
    return get_active_model()


def _is_failed(model_id: str) -> bool:
    """Vérifie si un modèle est en période de cooldown."""
    if model_id not in _failed_models:
        return False
    elapsed = time.time() - _failed_models[model_id]
    if elapsed > _COOLDOWN_SEC:
        del _failed_models[model_id]
        return False
    return True


def _mark_failed(model_id: str, reason: str):
    """Marque un modèle comme défaillant."""
    _failed_models[model_id] = time.time()
    print(f" [Fallback] ⚠ {model_id} marqué défaillant : {reason}")


def _get_fallback_chain(preferred_model: str) -> list:
    """Construit la chaîne de fallback en excluant les modèles défaillants."""
    chain = []
    # Ajouter le modèle préféré en premier s'il est disponible
    if not _is_failed(preferred_model):
        chain.append(preferred_model)
    # Ajouter les autres dans l'ordre de priorité
    for m in FALLBACK_CHAIN:
        if m != preferred_model and not _is_failed(m) and m not in chain:
            chain.append(m)
    # Si tout est en cooldown, forcer quand même le premier disponible
    if not chain:
        chain = [m for m in FALLBACK_CHAIN if m != preferred_model]
        if not chain:
            chain = FALLBACK_CHAIN.copy()
    return chain


def groq_call_with_fallback(
    messages: list,
    max_tokens: int = 2000,
    temperature: float = 0.1,
    spec_content: str = "",
    preferred_model: Optional[str] = None
) -> dict:
    """
    Appelle Groq avec fallback automatique.
    
    Returns:
        {
            "content"    : str,     # réponse du modèle
            "model_used" : str,     # modèle qui a répondu
            "fallback"   : bool,    # True si fallback utilisé
            "attempts"   : int,     # nombre de tentatives
            "error"      : str|None # erreur finale si échec total
        }
    """
    # Sélectionner le modèle de départ
    start_model = preferred_model or select_model_for_domain(spec_content) or get_active_model()
    chain       = _get_fallback_chain(start_model)

    print(f" [Fallback] Chaîne de fallback : {chain[:3]}...")

    for attempt, model_id in enumerate(chain):
        try:
            print(f" [Fallback] Tentative {attempt+1} → {model_id}")

            r = requests.post(
                f"{GROQ_BASE}/chat/completions",
                headers={
                    "Authorization": f"Bearer {GROQ_API_KEY}",
                    "Content-Type" : "application/json"
                },
                json={
                    "model"      : model_id,
                    "messages"   : messages,
                    "max_tokens" : max_tokens,
                    "temperature": temperature,
                },
                timeout=30
            )

            # ── Analyser la réponse ──────────────────────────
            if r.status_code == 200:
                data    = r.json()
                content = data["choices"][0]["message"]["content"]
                print(f" [Fallback] ✅ {model_id} → succès (tentative {attempt+1})")
                return {
                    "content"    : content,
                    "model_used" : model_id,
                    "fallback"   : (model_id != preferred_model) if preferred_model else (attempt > 0),
                    "attempts"   : attempt + 1,
                    "error"      : None,
                }

            elif r.status_code == 429:
                # Rate limit
                retry_after = r.headers.get("Retry-After", "?")
                _mark_failed(model_id, f"Rate limit (retry-after: {retry_after}s)")
                continue

            elif r.status_code == 401:
                # Clé invalide — arrêter tout
                print(f" [Fallback] ❌ Clé API invalide")
                return {
                    "content"    : "",
                    "model_used" : model_id,
                    "fallback"   : False,
                    "attempts"   : attempt + 1,
                    "error"      : "API key invalid (401)",
                }

            elif r.status_code in (503, 502, 500):
                # Provider down
                _mark_failed(model_id, f"Provider down (HTTP {r.status_code})")
                continue

            elif r.status_code == 400:
                # Modèle non supporté
                _mark_failed(model_id, "Not supported (HTTP 400)")
                continue

            else:
                _mark_failed(model_id, f"HTTP {r.status_code}")
                continue

        except requests.exceptions.Timeout:
            _mark_failed(model_id, "Timeout (>30s)")
            continue

        except requests.exceptions.ConnectionError:
            _mark_failed(model_id, "Connection error")
            continue

        except Exception as e:
            _mark_failed(model_id, str(e))
            continue

    # Tous les modèles ont échoué
    print(f" [Fallback] ❌ Tous les modèles ont échoué après {len(chain)} tentatives")
    return {
        "content"    : "",
        "model_used" : "",
        "fallback"   : True,
        "attempts"   : len(chain),
        "error"      : f"All {len(chain)} models failed",
    }


def get_fallback_status() -> dict:
    """Retourne le statut actuel des modèles (pour le dashboard)."""
    now = time.time()
    status = {}
    for model in FALLBACK_CHAIN:
        if model in _failed_models:
            elapsed  = now - _failed_models[model]
            remaining = max(0, _COOLDOWN_SEC - elapsed)
            status[model] = {
                "status"          : "cooldown",
                "remaining_sec"   : round(remaining),
                "available_in"    : f"{int(remaining//60)}m{int(remaining%60)}s"
            }
        else:
            status[model] = {"status": "available"}

    return {
        "active_model"   : get_active_model(),
        "fallback_chain" : FALLBACK_CHAIN,
        "models_status"  : status,
        "failed_count"   : len(_failed_models),
    }


if __name__ == "__main__":
    # Test du fallback
    print("=== Test Fallback System ===")
    result = groq_call_with_fallback(
        messages=[{"role":"user","content":"Réponds juste: OK"}],
        max_tokens=10,
        spec_content="api credit biat"
    )
    print(f"Modèle utilisé : {result['model_used']}")
    print(f"Fallback : {result['fallback']}")
    print(f"Tentatives : {result['attempts']}")
    print(f"Réponse : {result['content']}")
