"""
reward_model.py
───────────────
Logique HITL RL correcte pour le LLM Council BIAT.

Rôle principal :
    Apprendre quels experts méritent d'être écoutés davantage,
    en se basant sur le jugement humain cumulé (feedback +1/-1).
    Les poids ajustent la CONFIANCE dans chaque expert —
    ils n'ecrasent pas le score du Chairman.

Regle fondamentale :
    Tant que les poids = 1.0 (aucun feedback),
    apply_weights_to_scores() retourne un score proche du chairman_score.
    Aucune perturbation du pipeline existant.
"""

from database import get_feedback_for_expert, update_expert_weight, get_expert_weights

EXPERTS      = ["design", "security", "chairman"]
MIN_WEIGHT   = 0.3
MAX_WEIGHT   = 2.0
WINDOW_DAYS  = 30
MIN_FEEDBACK = 3


def recompute_expert_weights(expert: str):
    """
    Recalcule le poids d'UN expert puis normalise les 3 poids.

    Formule reward :
        weight = MIN_WEIGHT + (MAX_WEIGHT - MIN_WEIGHT) * positive_rate
        positive_rate=0%   -> weight=0.30  (expert peu fiable)
        positive_rate=50%  -> weight=1.15  (neutre / etat initial)
        positive_rate=100% -> weight=2.0   (expert tres fiable)
    """
    deltas = get_feedback_for_expert(expert, window_days=WINDOW_DAYS)

    if len(deltas) < MIN_FEEDBACK:
        print(f" [RL] {expert} : {len(deltas)} feedback(s) < minimum={MIN_FEEDBACK} — poids inchange")
        return

    total         = len(deltas)
    positive      = sum(1 for d in deltas if d > 0)
    positive_rate = positive / total
    new_weight    = round(MIN_WEIGHT + (MAX_WEIGHT - MIN_WEIGHT) * positive_rate, 4)

    print(f" [RL] {expert} : {positive}/{total} positifs ({positive_rate*100:.0f}%) -> weight={new_weight}")
    update_expert_weight(expert, new_weight, total, positive_rate)
    _normalize_weights()


def _normalize_weights():
    """Normalise les 3 poids pour que leur somme = 3.0."""
    weights = get_expert_weights()
    total   = sum(weights.values())
    if total == 0:
        return
    for expert, w in weights.items():
        normalized = round((w / total) * 3.0, 4)
        normalized = max(MIN_WEIGHT, normalized)
        update_expert_weight(
            expert         = expert,
            new_weight     = normalized,
            total_feedback = 0,
            positive_rate  = 0.0
        )
    print(f" [RL] Normalisation -> {get_expert_weights()}")


def apply_weights_to_scores(design_score: int, security_score: int,
                             chairman_score: int) -> dict:
    """
    Logique HITL RL correcte.

    Pourquoi PAS une moyenne des 3 scores bruts :
        design_score   = score AVANT correction (ex: 0/100 avec 30 violations)
        security_score = score AVANT correction (ex: 70/100)
        chairman_score = score APRES yaml_builder + boosted (ex: 98/100)
        Faire (0+70+98)/3 = 56 penalise la correction -> faux.

    Logique :
        1. Le Chairman est le score de reference (il a deja tout synthetise).
        2. Les poids RL ajustent la confiance dans le Chairman :
             w_chairman > 1.0 -> humains lui font confiance -> score reste haut
             w_chairman < 1.0 -> humains le contestent      -> legere penalite
        3. Design/Security mesurent la coherence des inputs
           avec plancher 50 (scores pre-correction).
        4. Chairman DOMINANT (poids x3) par defaut.
        5. Invariant : tous poids=1.0 -> rl_final proche de chairman_score.

    Exemple avec le cas du log (tous poids=1.0) :
        design_adj=50, security_adj=70 -> expert_confidence=60
        chairman_dominance = 1.0 * 3 = 3.0
        rl = (98*3 + 60*1) / (3+1) = 354/4 = 88.5 -> 89  (vs 56 avant)

    Exemple avec Chairman tres fiable (w_c=2.0) :
        w_c_n = (2.0/3.0)*3 = 2.0 -> chairman_dominance = 6.0
        rl = (98*6 + 60*1) / 7 = 92.6 -> 93
    """
    weights = get_expert_weights()

    w_d = weights.get("design",   1.0)
    w_s = weights.get("security", 1.0)
    w_c = weights.get("chairman", 1.0)

    # Normaliser pour que la somme = 3.0
    total_w = w_d + w_s + w_c or 3.0
    w_d_n = (w_d / total_w) * 3.0
    w_s_n = (w_s / total_w) * 3.0
    w_c_n = (w_c / total_w) * 3.0

    # Scores pre-correction avec plancher 50
    design_adj   = max(design_score,   50)
    security_adj = max(security_score, 50)

    # Confiance moyenne dans les experts inputs
    expert_denom      = w_d_n + w_s_n or 2.0
    expert_confidence = (design_adj * w_d_n + security_adj * w_s_n) / expert_denom

    # Score final : Chairman dominant (poids x3)
    chairman_dominance = w_c_n * 3.0
    rl_raw   = (chairman_score * chairman_dominance + expert_confidence * 1.0) \
               / (chairman_dominance + 1.0)
    rl_final = min(98, max(0, round(rl_raw, 1)))

    print(f" [RL] w_norm -> Design:{w_d_n:.2f} Security:{w_s_n:.2f} Chairman:{w_c_n:.2f}")
    print(f" [RL] expert_confidence={expert_confidence:.1f} | "
          f"chairman={chairman_score} | rl_final={rl_final} "
          f"(ajustement: {round(rl_final - chairman_score, 1):+})")

    return {
        "weighted_score"     : rl_final,
        "weights_used"       : {"design": w_d,             "security": w_s,             "chairman": w_c},
        "weights_normalized" : {"design": round(w_d_n, 3), "security": round(w_s_n, 3), "chairman": round(w_c_n, 3)},
        "raw_scores"         : {"design": design_score,    "security": security_score,   "chairman": chairman_score},
        "expert_confidence"  : round(expert_confidence, 1),
        "rl_adjustment"      : round(rl_final - chairman_score, 1),
    }