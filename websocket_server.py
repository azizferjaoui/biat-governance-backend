"""
websocket_server.py — Serveur WebSocket temps réel pour l'interface Admin
Diffuse les événements pipeline en direct à tous les clients connectés.

Events émis :
  - pipeline_started     : début d'un audit
  - qdrant_result        : résultat Qdrant (BLOCK/WARN/RAG/NONE)
  - expert_started       : début d'un expert MoE
  - expert_done          : résultat d'un expert avec score + confiance
  - aggregation_done     : score final HITL RL
  - audit_complete       : résultat complet
  - hitl_action          : approbation/rejet par un admin
  - weights_updated      : mise à jour poids RL après feedback
"""

import asyncio
import json
import websockets
import psycopg2
import threading
import time
from datetime import datetime
from typing import Set

DB_CONFIG = {
    "dbname": "governance_db", "user": "admin",
    "password": "password", "host": "localhost", "port": "5432"
}

# ── Clients connectés par rôle ─────────────────────────────────────────────
connected_clients: Set[websockets.WebSocketServerProtocol] = set()
client_roles: dict = {}   # ws → {role, user_id}

# ── File d'événements (thread-safe) ───────────────────────────────────────
event_queue: asyncio.Queue = None


def get_db():
    return psycopg2.connect(**DB_CONFIG)


# ═══════════════════════════════════════════════════════════
# BROADCAST — envoie à tous les clients ou par rôle
# ═══════════════════════════════════════════════════════════
async def broadcast(event: dict, role_filter: str = None):
    if not connected_clients:
        return
    message = json.dumps(event)
    disconnected = set()
    for ws in connected_clients.copy():
        if role_filter:
            client_role = client_roles.get(ws, {}).get("role", "viewer")
            if client_role not in [role_filter, "admin", "superadmin"]:
                continue
        try:
            await ws.send(message)
        except Exception:
            disconnected.add(ws)
    for ws in disconnected:
        connected_clients.discard(ws)
        client_roles.pop(ws, None)


# ═══════════════════════════════════════════════════════════
# POLLING DB — surveille les nouvelles analyses
# ═══════════════════════════════════════════════════════════
async def poll_database():
    """
    Surveille la DB pour les nouvelles analyses et diffuse les changements.
    Polling toutes les 2s sur audit_results.
    """
    last_seen_id   = 0
    last_ai_states = {}   # id → ai_analysis hash

    while True:
        try:
            conn = get_db()
            cur  = conn.cursor()

            # Nouvelles analyses PENDING/FAILED
            cur.execute("""
                SELECT id, spec_id, source, status, score,
                       issues_count, timestamp, ai_analysis
                FROM audit_results
                WHERE id > %s
                ORDER BY id ASC
            """, (last_seen_id,))
            rows = cur.fetchall()

            for row in rows:
                task_id, spec_id, source, status, score, \
                    issues_count, ts, ai_raw = row
                last_seen_id = max(last_seen_id, task_id)

                ai = None
                if ai_raw:
                    try:
                        ai = json.loads(ai_raw) if isinstance(ai_raw, str) else ai_raw
                    except Exception:
                        pass

                # Événement nouveau audit
                await broadcast({
                    "type"       : "audit_update",
                    "task_id"    : task_id,
                    "spec_id"    : spec_id,
                    "source"     : source,
                    "status"     : status,
                    "score"      : score,
                    "issues_count": issues_count,
                    "timestamp"  : ts.isoformat() if ts else None,
                    "ai"         : _extract_ai_summary(ai),
                    "qdrant"     : ai.get("qdrant") if ai else None,
                    "ia_eval"    : ai.get("ia_eval") if ai else None,
                    "rl_weights" : ai.get("rl_weights_used") if ai else None,
                })

            # Surveiller les analyses existantes dont l'AI arrive
            cur.execute("""
                SELECT id, spec_id, status, score, ai_analysis
                FROM audit_results
                WHERE status IN ('PENDING','FAILED','PASSED')
                AND ai_analysis IS NOT NULL
                ORDER BY timestamp DESC LIMIT 20
            """)
            ai_rows = cur.fetchall()

            for row in ai_rows:
                task_id, spec_id, status, score, ai_raw = row
                if not ai_raw:
                    continue
                try:
                    ai = json.loads(ai_raw) if isinstance(ai_raw, str) else ai_raw
                except Exception:
                    continue

                ai_hash = str(hash(str(ai)))
                if last_ai_states.get(task_id) == ai_hash:
                    continue
                last_ai_states[task_id] = ai_hash

                # Émettre événements détaillés MoE
                if ai.get("qdrant"):
                    await broadcast({
                        "type"    : "qdrant_result",
                        "task_id" : task_id,
                        "spec_id" : spec_id,
                        "qdrant"  : ai["qdrant"]
                    })
                    await asyncio.sleep(0.4)   # délai visuel

                if ai.get("ia_eval"):
                    await broadcast({
                        "type"       : "moe_result",
                        "task_id"    : task_id,
                        "spec_id"    : spec_id,
                        "ia_eval"    : ai["ia_eval"],
                        "ai_score"   : ai.get("ai_score"),
                        "rl_score"   : ai.get("rl_final_score"),
                        "model"      : ai.get("model", "gpt-oss-120b"),
                        "rl_weights" : ai.get("rl_weights_used")
                    })
                    await asyncio.sleep(0.6)   # délai visuel

                if ai.get("chairman_response"):
                    await asyncio.sleep(0.5)   # délai visuel
                    await broadcast({
                        "type"        : "analysis_complete",
                        "task_id"     : task_id,
                        "spec_id"     : spec_id,
                        "ai_score"    : ai.get("ai_score"),
                        "rl_score"    : ai.get("rl_final_score"),
                        "summary"     : ai.get("chairman_response","")[:400],
                        "fixes_count" : len(ai.get("fixes", [])),
                        "improvement" : ai.get("improvement"),
                    })

            # Surveiller poids RL
            cur.execute("""
                SELECT expert, weight, total_feedback, positive_rate, updated_at
                FROM expert_weights
                ORDER BY expert
            """)
            weights_rows = cur.fetchall()
            if weights_rows:
                weights = {
                    row[0]: {
                        "weight"        : round(row[1], 3),
                        "total_feedback": row[2],
                        "positive_rate" : round(row[3], 3) if row[3] else 0,
                        "updated_at"    : row[4].isoformat() if row[4] else None
                    }
                    for row in weights_rows
                }
                # Émettre seulement si changement
                weights_hash = str(hash(str(weights)))
                if not hasattr(poll_database, '_last_weights') or \
                   poll_database._last_weights != weights_hash:
                    poll_database._last_weights = weights_hash
                    await broadcast({
                        "type"   : "weights_update",
                        "weights": weights
                    })

            cur.close(); conn.close()

        except Exception as e:
            print(f" [WS Poll] Erreur : {e}")

        await asyncio.sleep(2)


def _extract_ai_summary(ai: dict) -> dict:
    if not ai:
        return None
    return {
        "ai_score"      : ai.get("ai_score"),
        "rl_final_score": ai.get("rl_final_score"),
        "status"        : ai.get("status"),
        "similar_api"   : ai.get("qdrant", {}).get("similar_api"),
        "qdrant_level"  : ai.get("qdrant", {}).get("level"),
    }


# ═══════════════════════════════════════════════════════════
# HANDLER WebSocket
# ═══════════════════════════════════════════════════════════
async def handler(websocket):
    connected_clients.add(websocket)
    role    = "viewer"
    user_id = "anonymous"

    try:
        # Message d'authentification initial
        try:
            auth_msg = await asyncio.wait_for(websocket.recv(), timeout=5.0)
            auth     = json.loads(auth_msg)
            role     = auth.get("role", "viewer")
            user_id  = auth.get("user_id", "anonymous")
            client_roles[websocket] = {"role": role, "user_id": user_id}
            print(f" [WS] Client connecté : {user_id} ({role})")
        except asyncio.TimeoutError:
            client_roles[websocket] = {"role": "viewer", "user_id": "anonymous"}

        # Envoyer l'état initial complet
        await send_initial_state(websocket)

        # Boucle de réception (actions admin)
        async for message in websocket:
            try:
                data = json.loads(message)
                await handle_admin_action(websocket, data, role, user_id)
            except Exception as e:
                print(f" [WS] Erreur message : {e}")

    except websockets.exceptions.ConnectionClosed:
        print(f" [WS] Client déconnecté : {user_id}")
    finally:
        connected_clients.discard(websocket)
        client_roles.pop(websocket, None)


async def send_initial_state(websocket):
    """Envoie l'état complet au nouveau client."""
    try:
        conn = get_db()
        cur  = conn.cursor()

        # 20 dernières analyses
        cur.execute("""
            SELECT id, spec_id, source, status, score,
                   issues_count, timestamp, ai_analysis
            FROM audit_results
            ORDER BY timestamp DESC LIMIT 20
        """)
        rows = cur.fetchall()
        audits = []
        for row in rows:
            task_id, spec_id, source, status, score, \
                issues_count, ts, ai_raw = row
            ai = None
            if ai_raw:
                try:
                    ai = json.loads(ai_raw) if isinstance(ai_raw, str) else ai_raw
                except Exception:
                    pass
            audits.append({
                "id"          : task_id,
                "spec_id"     : spec_id,
                "source"      : source,
                "status"      : status,
                "score"       : score,
                "issues_count": issues_count,
                "timestamp"   : ts.isoformat() if ts else None,
                "ai"          : _extract_ai_summary(ai),
                "qdrant"      : ai.get("qdrant") if ai else None,
                "ia_eval"     : ai.get("ia_eval") if ai else None,
            })

        # Poids RL actuels
        cur.execute("""
            SELECT expert, weight, total_feedback, positive_rate, updated_at
            FROM expert_weights
        """)
        weights = {
            row[0]: {
                "weight"        : round(row[1], 3),
                "total_feedback": row[2],
                "positive_rate" : round(row[3], 3) if row[3] else 0,
                "updated_at"    : row[4].isoformat() if row[4] else None
            }
            for row in cur.fetchall()
        }

        # Stats globales
        cur.execute("""
            SELECT
                COUNT(*) as total,
                COUNT(CASE WHEN status='PASSED' THEN 1 END) as passed,
                COUNT(CASE WHEN status='FAILED' THEN 1 END) as failed,
                COUNT(CASE WHEN status='HUMAN_APPROVED' THEN 1 END) as approved,
                COUNT(CASE WHEN status='HUMAN_REJECTED' THEN 1 END) as rejected,
                AVG(score) as avg_score
            FROM audit_results
        """)
        stats_row = cur.fetchone()
        stats = {
            "total"   : stats_row[0] or 0,
            "passed"  : stats_row[1] or 0,
            "failed"  : stats_row[2] or 0,
            "approved": stats_row[3] or 0,
            "rejected": stats_row[4] or 0,
            "avg_score": round(stats_row[5] or 0, 1)
        }

        cur.close(); conn.close()

        await websocket.send(json.dumps({
            "type"    : "initial_state",
            "audits"  : audits,
            "weights" : weights,
            "stats"   : stats,
            "server_time": datetime.now().isoformat()
        }))

    except Exception as e:
        print(f" [WS] Erreur état initial : {e}")


async def handle_admin_action(websocket, data: dict, role: str, user_id: str):
    """
    Traite les actions admin reçues via WebSocket.
    Rôles : viewer (lecture seule), reviewer (feedback), admin (approve/reject), superadmin (tout)
    """
    action = data.get("action")

    # Vérification des permissions
    if action in ["approve", "reject"] and role not in ["admin", "superadmin"]:
        await websocket.send(json.dumps({
            "type" : "error",
            "msg"  : "Permission refusée — rôle admin requis"
        }))
        return

    if action in ["feedback", "correction"] and role not in ["reviewer", "admin", "superadmin"]:
        await websocket.send(json.dumps({
            "type" : "error",
            "msg"  : "Permission refusée — rôle reviewer requis"
        }))
        return

    if action in ["approve", "reject"]:
        task_id = data.get("task_id")
        comment = data.get("comment", "")
        new_status = "HUMAN_APPROVED" if action == "approve" else "HUMAN_REJECTED"

        try:
            conn = get_db()
            cur  = conn.cursor()
            cur.execute(
                "UPDATE audit_results SET status=%s WHERE id=%s",
                (new_status, task_id)
            )
            cur.execute(
                "INSERT INTO human_feedback "
                "(api_id, user_id, feedback_type, score_delta) "
                "VALUES (%s, %s, %s, %s)",
                (task_id, user_id,
                 "approve" if action == "approve" else "reject",
                 1 if action == "approve" else -1)
            )
            conn.commit(); cur.close(); conn.close()

            # Broadcast à tous
            await broadcast({
                "type"      : "hitl_action",
                "task_id"   : task_id,
                "action"    : action,
                "new_status": new_status,
                "by_user"   : user_id,
                "comment"   : comment,
                "timestamp" : datetime.now().isoformat()
            })
            print(f" [WS] HITL {action} #{task_id} par {user_id}")

        except Exception as e:
            await websocket.send(json.dumps({"type": "error", "msg": str(e)}))

    elif action == "feedback":
        task_id  = data.get("task_id")
        expert   = data.get("expert")   # design|security|biat
        delta    = data.get("delta", 1) # +1 ou -1
        comment  = data.get("comment", "")

        try:
            import requests
            r = requests.post(
                "http://localhost:8000/hitl/feedback/score",
                json={"api_id": task_id, "expert": expert,
                      "score_delta": delta, "user_id": user_id,
                      "comment": comment},
                timeout=10
            )
            result = r.json()

            await broadcast({
                "type"    : "feedback_recorded",
                "task_id" : task_id,
                "expert"  : expert,
                "delta"   : delta,
                "by_user" : user_id,
                "new_weights": result.get("new_weights"),
                "timestamp": datetime.now().isoformat()
            })

        except Exception as e:
            await websocket.send(json.dumps({"type": "error", "msg": str(e)}))

    elif action == "ping":
        await websocket.send(json.dumps({"type": "pong"}))


# ═══════════════════════════════════════════════════════════
# LANCEMENT
# ═══════════════════════════════════════════════════════════
async def main():
    global event_queue
    event_queue = asyncio.Queue()

    print(" [WS] Serveur WebSocket démarré sur ws://localhost:8765")
    print(" [WS] Rôles : viewer | reviewer | admin | superadmin")

    async with websockets.serve(handler, "localhost", 8765):
        await poll_database()


if __name__ == "__main__":
    asyncio.run(main())