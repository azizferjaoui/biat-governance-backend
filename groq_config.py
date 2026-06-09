# ─────────────────────────────────────────────────────────────
# GROQ CONFIG — Mets ta clé API ici
# Place ce fichier dans le même dossier que llm_council_worker.py
# ─────────────────────────────────────────────────────────────

# 1. Va sur https://console.groq.com/keys
# 2. Crée une nouvelle clé API
# 3. Colle-la ici

GROQ_API_KEY = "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"

# ─── MODE ───────────────────────────────
# True  → Groq API ⚡ (~20s, cloud)
# False → Ollama local 🏠 (~230s, privé)
USE_GROQ = True

# ─── MODÈLE ─────────────────────────────
GROQ_MODEL = "openai/gpt-oss-120b"  # au lieu de "llama-3.3-70b-versatile"
