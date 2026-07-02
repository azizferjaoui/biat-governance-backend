from llm_fallback import groq_call_with_fallback, get_fallback_status, _mark_failed

print("=== Simulation panne gpt-oss-120b et gpt-oss-20b ===")
_mark_failed("openai/gpt-oss-120b", "Simulation rate limit")
_mark_failed("openai/gpt-oss-20b", "Simulation provider down")

# Specifier le modele prefere pour que le fallback soit detecte
result = groq_call_with_fallback(
    messages=[{"role":"user","content":"Dis juste OK"}],
    max_tokens=10,
    preferred_model="openai/gpt-oss-120b"
)
print(f"Modele utilise  : {result['model_used']}")
print(f"Fallback active : {result['fallback']}")
print(f"Tentatives      : {result['attempts']}")
print(f"Reponse         : {result['content']}")

print()
print("=== Statut apres panne ===")
status = get_fallback_status()
for m,s in status["models_status"].items():
    icon = "X" if s["status"]=="cooldown" else "OK"
    info = s.get("available_in","")
    print(f"  [{icon}] {m[:35]:35} {info}")