"""
wso2_publisher.py — Publication API vers WSO2 API Manager
Lifecycle : Create → Publish dans le Store WSO2

Config WSO2 :
  - Publisher REST API : https://localhost:9443/api/am/publisher/v4
  - Credentials       : admin / admin (par défaut)

Endpoints utilisés :
  POST /apis              → créer l'API
  POST /apis/{id}/deploy  → déployer sur la gateway
  POST /apis/{id}/publish → publier dans le Store
"""
import requests
import json
import base64
import yaml
import psycopg2
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ── Config WSO2 ──────────────────────────────────────────────────────────────
WSO2_HOST          = "https://localhost:9443"
WSO2_USER          = "admin"
WSO2_PASS          = "admin"
WSO2_GW_ENV        = "Default"
WSO2_VHOST         = "localhost"
# Credentials OAuth2 — à remplir depuis WSO2 Carbon → Service Providers
WSO2_CLIENT_ID     = "V7zucxXFYVNDmua1adPXT6XMSUla"
WSO2_CLIENT_SECRET = "f6r_FHITF7IFwoe06J9RupzRLtoa"

DB_CONFIG = {
    "dbname": "governance_db", "user": "admin",
    "password": "password", "host": "localhost", "port": "5432"
}


def _get_token() -> str:
    """
    Obtenir un token OAuth2 depuis WSO2.
    Utilise DCR (Dynamic Client Registration) pour créer un client automatiquement.
    """
    # Étape 1 : DCR — enregistrer un client dynamiquement
    dcr_creds = base64.b64encode(f"{WSO2_USER}:{WSO2_PASS}".encode()).decode()
    try:
        dcr = requests.post(
            f"{WSO2_HOST}/client-registration/v0.17/register",
            headers={
                "Authorization": f"Basic {dcr_creds}",
                "Content-Type" : "application/json"
            },
            json={
                "clientName"  : "BIATGovernanceDCR",
                "owner"       : WSO2_USER,
                "grantType"   : "client_credentials",
                "saasApp"     : True,
            },
            verify=False,
            timeout=10
        )
        if dcr.status_code in (200, 201):
            dcr_data      = dcr.json()
            client_id     = dcr_data.get("clientId", "")
            client_secret = dcr_data.get("clientSecret", "")
            print(f" [WSO2] DCR OK — clientId: {client_id[:20]}...")
        elif dcr.status_code == 409:
            # Déjà enregistré → utiliser credentials configurés
            client_id     = WSO2_CLIENT_ID
            client_secret = WSO2_CLIENT_SECRET
            print(f" [WSO2] DCR déjà enregistré — utilisation credentials existants")
        else:
            print(f" [WSO2] DCR erreur {dcr.status_code}: {dcr.text[:100]}")
            client_id     = WSO2_CLIENT_ID
            client_secret = WSO2_CLIENT_SECRET
    except Exception as e:
        print(f" [WSO2] DCR exception: {e}")
        client_id     = WSO2_CLIENT_ID
        client_secret = WSO2_CLIENT_SECRET

    # Étape 2 : Obtenir le token avec le client
    credentials = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    r = requests.post(
        f"{WSO2_HOST}/oauth2/token",
        headers={
            "Authorization": f"Basic {credentials}",
            "Content-Type" : "application/x-www-form-urlencoded"
        },
        data="grant_type=client_credentials&scope=apim:api_create apim:api_publish apim:api_view apim:api_delete",
        verify=False,
        timeout=10
    )

    if r.status_code == 200:
        token = r.json().get("access_token", "")
        print(f" [WSO2] Token obtenu ✓")
        return token
    else:
        print(f" [WSO2] Erreur token : {r.status_code} {r.text[:150]}")
        return ""


def _get_audit_data(api_id: int) -> dict:
    """Récupérer les données de l'audit depuis la DB."""
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute("""
            SELECT spec_id, ai_analysis, score, status
            FROM audit_results WHERE id = %s
        """, (api_id,))
        row = cur.fetchone()
        cur.close(); conn.close()
        if not row:
            return {}
        spec_id, ai_raw, score, status = row
        ai = json.loads(ai_raw) if isinstance(ai_raw, str) else (ai_raw or {})
        return {
            "spec_id"      : spec_id,
            "corrected_yaml": ai.get("corrected_yaml", ""),
            "score"        : score,
            "status"       : status,
            "ai_score"     : ai.get("ai_score"),
            "rl_score"     : ai.get("rl_final_score"),
        }
    except Exception as e:
        print(f" [WSO2] DB error: {e}")
        return {}


def _save_wso2_result(api_id: int, wso2_api_id: str, wso2_url: str, status: str):
    """Sauvegarder le résultat WSO2 en DB."""
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur  = conn.cursor()
        cur.execute("""
            UPDATE audit_results
            SET status = %s,
                ai_analysis = ai_analysis || jsonb_build_object(
                    'wso2_api_id', %s,
                    'wso2_url', %s,
                    'wso2_published', true,
                    'wso2_status', %s
                )
            WHERE id = %s
        """, (status, wso2_api_id, wso2_url, status, api_id))
        conn.commit(); cur.close(); conn.close()
        print(f" [WSO2] DB mise à jour — api_id={api_id} wso2={wso2_api_id}")
    except Exception as e:
        print(f" [WSO2] DB save error: {e}")


def _build_wso2_payload(spec_id: str, corrected_yaml: str) -> dict:
    """Construire le payload pour l'API WSO2."""
    try:
        spec = yaml.safe_load(corrected_yaml)
        info = spec.get("info", {})
        name    = info.get("title", spec_id.replace(".yaml", "")).replace(" ", "_")
        version = info.get("version", "1.0.0")
        # Extraire le premier path comme context
        paths   = list(spec.get("paths", {}).keys())
        context = "/" + name.lower().replace("_", "-")
    except Exception:
        name    = spec_id.replace(".yaml", "").replace(" ", "_")
        version = "1.0.0"
        context = "/" + name.lower()

    return {
        "name"               : name[:50],
        "version"            : version,
        "context"            : f"/{name[:30].lower().replace(' ','-')}/{version}",
        "type"               : "HTTP",
        "transport"          : ["http", "https"],
        "visibility"         : "PUBLIC",
        "endpointConfig"     : {
            "endpoint_type"       : "http",
            "sandbox_endpoints"   : {"url": "https://sandbox.biat.com.tn/v1"},
            "production_endpoints": {"url": "https://api.biat.com.tn/v1"}
        },
        "policies"           : ["Unlimited"],
        "securityScheme"     : ["oauth2"],
        "authorizationHeader": "Authorization",
        "tags"               : ["BIAT", "Governance"],
        "categories"         : [],
        "corsConfiguration"  : {
            "corsConfigurationEnabled"     : True,
            "accessControlAllowOrigins"    : ["*"],
            "accessControlAllowCredentials": False,
            "accessControlAllowHeaders"    : ["Authorization", "Content-Type"],
            "accessControlAllowMethods"    : ["GET", "POST", "PUT", "DELETE", "PATCH"]
        }
    }


def publish_to_wso2(api_id: int) -> dict:
    """
    Publie la spec corrigée vers WSO2 API Manager.
    Retourne un dict avec le statut de publication.
    """
    print(f"\n [WSO2] Début publication — audit #{api_id}")

    # 1. Récupérer données de l'audit
    audit = _get_audit_data(api_id)
    if not audit:
        return {"success": False, "error": "Audit introuvable"}

    corrected_yaml = audit.get("corrected_yaml", "")
    spec_id        = audit.get("spec_id", "unknown")

    if not corrected_yaml:
        # Fallback : utiliser un YAML minimal
        print(f" [WSO2] Pas de YAML corrigé — utilisation metadata")
        corrected_yaml = f"openapi: 3.0.3\ninfo:\n  title: {spec_id}\n  version: 1.0.0\npaths: {{}}\n"

    # 2. Obtenir token WSO2
    token = _get_token()

    if not token:
        # Mode simulation si WSO2 non disponible
        print(f" [WSO2] Token non obtenu — mode simulation")
        fake_id  = f"biat-{spec_id.replace('.yaml','').lower()}-{api_id}"
        fake_url = f"https://localhost:9443/api/am/publisher/v4/apis/{fake_id}"
        _save_wso2_result(api_id, fake_id, fake_url, "PUBLISHED_SIMULATED")
        return {
            "success"    : True,
            "simulated"  : True,
            "wso2_api_id": fake_id,
            "wso2_url"   : fake_url,
            "message"    : f"Publication simulée — WSO2 non disponible · Spec: {spec_id}",
            "spec_id"    : spec_id,
            "rl_score"   : audit.get("rl_score"),
        }

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type" : "application/json"
    }

    # 3. Créer l'API dans WSO2
    payload = _build_wso2_payload(spec_id, corrected_yaml)
    print(f" [WSO2] Création API '{payload['name']}' v{payload['version']}...")

    try:
        print(f" [WSO2] Payload: name={payload['name']} version={payload['version']} context={payload['context']}")
        r = requests.post(
            f"{WSO2_HOST}/api/am/publisher/v4/apis",
            headers=headers,
            json=payload,
            verify=False,
            timeout=15
        )

        if r.status_code not in (200, 201):
            print(f" [WSO2] Erreur création : {r.status_code} {r.text[:300]}")
            return {
                "success": False,
                "error"  : f"HTTP {r.status_code}: {r.text[:100]}",
                "spec_id": spec_id
            }

        wso2_data   = r.json()
        wso2_api_id = wso2_data.get("id", "")
        print(f" [WSO2] API créée : {wso2_api_id}")

        # Mettre à jour la définition OpenAPI séparément (WSO2 v4)
        print(f" [WSO2] Upload définition OpenAPI...")
        try:
            import io
            r_def = requests.put(
                f"{WSO2_HOST}/api/am/publisher/v4/apis/{wso2_api_id}/swagger",
                headers={"Authorization": f"Bearer {token}"},
                files={"apiDefinition": ("spec.yaml", corrected_yaml, "application/yaml")},
                verify=False,
                timeout=15
            )
            print(f" [WSO2] OpenAPI upload : HTTP {r_def.status_code}")
        except Exception as e:
            print(f" [WSO2] OpenAPI upload warning : {e}")

    except requests.exceptions.ConnectionError:
        # WSO2 non disponible → simulation
        print(f" [WSO2] WSO2 inaccessible — mode simulation")
        fake_id  = f"biat-{spec_id.replace('.yaml','').lower()}-{api_id}"
        fake_url = f"https://localhost:9443/api/am/publisher/v4/apis/{fake_id}"
        _save_wso2_result(api_id, fake_id, fake_url, "PUBLISHED_SIMULATED")
        return {
            "success"    : True,
            "simulated"  : True,
            "wso2_api_id": fake_id,
            "wso2_url"   : fake_url,
            "message"    : f"Publication simulée · WSO2 hors ligne · {spec_id}",
            "spec_id"    : spec_id,
        }

    # 4. Déployer sur la gateway
    print(f" [WSO2] Déploiement sur gateway {WSO2_GW_ENV}...")
    try:
        r2 = requests.post(
            f"{WSO2_HOST}/api/am/publisher/v4/apis/{wso2_api_id}/deploy-revision",
            headers=headers,
            json={
                "description"       : f"Déployé par BIAT Governance Platform — RL Score: {audit.get('rl_score',98)}/100",
                "deploymentList"    : [{
                    "name"         : WSO2_GW_ENV,
                    "vhost"        : WSO2_VHOST,
                    "displayOnDevportal": True
                }]
            },
            verify=False,
            timeout=15
        )
        print(f" [WSO2] Deploy : HTTP {r2.status_code}")
    except Exception as e:
        print(f" [WSO2] Deploy warning : {e}")

    # 5. Publier dans le Store
    print(f" [WSO2] Publication dans le Store...")
    try:
        r3 = requests.post(
            f"{WSO2_HOST}/api/am/publisher/v4/apis/change-lifecycle",
            headers=headers,
            params={"action": "Publish", "apiId": wso2_api_id},
            verify=False,
            timeout=15
        )
        print(f" [WSO2] Publish : HTTP {r3.status_code}")
    except Exception as e:
        print(f" [WSO2] Publish warning : {e}")

    # 6. Sauvegarder et retourner résultat
    wso2_url = f"{WSO2_HOST}/api/am/publisher/v4/apis/{wso2_api_id}"
    store_url = f"{WSO2_HOST}/devportal/apis/{wso2_api_id}"
    _save_wso2_result(api_id, wso2_api_id, wso2_url, "PUBLISHED")

    print(f" [WSO2] ✓ Publication terminée : {wso2_api_id}")
    return {
        "success"    : True,
        "simulated"  : False,
        "wso2_api_id": wso2_api_id,
        "wso2_url"   : wso2_url,
        "store_url"  : store_url,
        "message"    : f"API '{payload['name']}' publiée sur WSO2 · Store: {store_url}",
        "spec_id"    : spec_id,
        "rl_score"   : audit.get("rl_score"),
        "name"       : payload["name"],
        "version"    : payload["version"],
    }