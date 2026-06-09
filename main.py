from fastapi import FastAPI, HTTPException, UploadFile, File
from pydantic import BaseModel
import pika
import json
import psycopg2
from psycopg2.extras import RealDictCursor
from fastapi.middleware.cors import CORSMiddleware

from hitl_router   import router as hitl_router
from agent_router  import router as agent_router
from qdrant_router import router as qdrant_router
from database      import init_db

app = FastAPI(title="BIAT API Governance Engine")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:4200"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(hitl_router)
app.include_router(agent_router)
app.include_router(qdrant_router)

@app.on_event("startup")
async def startup_event():
    init_db()
    print(" [App] Tables HITL + Qdrant verifiees au demarrage.")

# ─── Modeles ─────────────────────────────────────────────────────────────────
class GitImportRequest(BaseModel):
    url: str

class UrlImportRequest(BaseModel):
    url: str

# ─── DB ──────────────────────────────────────────────────────────────────────
def get_db_connection():
    return psycopg2.connect(
        dbname="governance_db", user="admin",
        password="password", host="localhost", port="5432"
    )

def send_to_pipeline(data: dict):
    try:
        connection = pika.BlockingConnection(pika.ConnectionParameters('localhost'))
        channel    = connection.channel()
        channel.queue_declare(queue='spec.submitted')
        channel.basic_publish(exchange='', routing_key='spec.submitted', body=json.dumps(data))
        connection.close()
    except Exception as e:
        print(f"Erreur RabbitMQ : {e}")
        raise e

def create_pending_task(spec_id: str, source: str) -> int:
    conn = get_db_connection()
    cur  = conn.cursor()
    cur.execute(
        "INSERT INTO audit_results (spec_id, source, status, score, issues_count) "
        "VALUES (%s, %s, 'PENDING', NULL, 0) RETURNING id;",
        (spec_id, source)
    )
    new_id = cur.fetchone()[0]
    conn.commit()
    cur.close()
    conn.close()
    return new_id

# ─── FIX BUG DB : GET /results retourne maintenant ai_analysis ──────────────
@app.get("/results")
async def get_results():
    conn = None
    try:
        conn = get_db_connection()
        cur  = conn.cursor(cursor_factory=RealDictCursor)
        # FIX : ajout de ai_analysis dans le SELECT
        cur.execute("""
            SELECT id, spec_id, source, status, score,
                   issues_count, timestamp, issues_detail, ai_analysis,
                   jira_key
            FROM audit_results
            ORDER BY timestamp DESC
        """)
        rows = cur.fetchall()
        result = []
        for row in rows:
            r = dict(row)
            # Désérialiser issues_detail si c'est une string
            if isinstance(r.get('issues_detail'), str):
                try:    r['issues_detail'] = json.loads(r['issues_detail'])
                except: r['issues_detail'] = []
            # Désérialiser ai_analysis si c'est une string
            if isinstance(r.get('ai_analysis'), str):
                try:    r['ai_analysis'] = json.loads(r['ai_analysis'])
                except: r['ai_analysis'] = None
            result.append(r)
        cur.close()
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Base de donnees inaccessible : {str(e)}")
    finally:
        if conn: conn.close()

@app.get("/results/{task_id}")
async def get_result_by_id(task_id: int):
    conn = None
    try:
        conn = get_db_connection()
        cur  = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("""
            SELECT id, spec_id, source, status, score, issues_count,
                   issues_detail, ai_analysis, timestamp, jira_key
            FROM audit_results WHERE id = %s
        """, (task_id,))
        row = cur.fetchone()
        cur.close()
        if not row:
            raise HTTPException(status_code=404, detail=f"Aucun audit trouve pour l'ID n°{task_id}")
        result = dict(row)
        if isinstance(result.get('issues_detail'), str):
            try:    result['issues_detail'] = json.loads(result['issues_detail'])
            except: result['issues_detail'] = []
        if isinstance(result.get('ai_analysis'), str):
            try:    result['ai_analysis'] = json.loads(result['ai_analysis'])
            except: result['ai_analysis'] = None
        return result
    except psycopg2.Error as e:
        raise HTTPException(status_code=500, detail="Erreur interne de la base de donnees")
    finally:
        if conn: conn.close()

@app.post("/import/url")
async def import_from_url(request: UrlImportRequest):
    try:
        spec_name = request.url.split("/")[-1] or "api_spec.yaml"
        if not spec_name.endswith(('.yaml', '.yml', '.json')):
            spec_name = spec_name + '.yaml'
        task_id = create_pending_task(spec_name, "URL")
        payload = {"id": task_id, "specId": spec_name, "type": "URL",
                   "url": request.url, "version": "v1-auto"}
        send_to_pipeline(payload)
        return {"status": "Processing", "id": task_id, "message": f"Audit lance pour {spec_name}"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/import/git")
async def import_from_git(request: GitImportRequest):
    try:
        spec_name = request.url.split("/")[-1]
        task_id   = create_pending_task(spec_name, "GIT")
        payload   = {"id": task_id, "specId": spec_name, "type": "GIT",
                     "url": request.url, "version": "v1-auto"}
        send_to_pipeline(payload)
        return {"status": "Processing", "id": task_id, "message": "Audit lance."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/import/file")
async def import_from_file(file: UploadFile = File(...)):
    try:
        content = await file.read()
        task_id = create_pending_task(file.filename, "API-Pipeline")
        payload = {"id": task_id, "specId": file.filename,
                   "version": "Local-Upload", "content": content.decode('utf-8')}
        send_to_pipeline(payload)
        return {"status": "Submitted", "id": task_id, "filename": file.filename}
    except Exception as e:
        raise HTTPException(status_code=500, detail="Erreur lors de la lecture du fichier.")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)