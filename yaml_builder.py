import yaml
import re
import copy


BIAT_CONTACT = {
    "name": "IT Governance Team",
    "email": "governance@biat.com.tn"
}

BIAT_SERVERS = [
    {"url": "https://api.biat.com.tn/v1", "description": "Production BIAT"}
]

OAUTH2_SCHEME = {
    "type": "oauth2",
    "flows": {
        "authorizationCode": {
            "authorizationUrl": "https://auth.biat.com.tn/oauth/authorize",
            "tokenUrl": "https://auth.biat.com.tn/oauth/token",
            "scopes": {
                "read": "Read access",
                "write": "Write access"
            }
        }
    }
}

BEARER_SCHEME = {
    "type": "http",
    "scheme": "bearer",
    "bearerFormat": "JWT"
}


def build_compliant_yaml(llm_yaml: str, original_spec: str,
                          llm_suggestions: str = "",
                          rag_context: list = []) -> tuple:
    """
    Prend le YAML genere par le LLM + spec originale + contexte RAG Qdrant
    Reconstruit un YAML 100% WSO2 valide programmatiquement
    Retourne (yaml_corrige, corrections_appliquees)
    """
    corrections = []

    # Log RAG si utilise
    if rag_context:
        corrections.append(f"RAG Qdrant: {len(rag_context)} API(s) similaires utilisees comme reference")

    # Parse l'original — garde les paths en backup
    original_paths = {}
    try:
        orig_parsed = yaml.safe_load(original_spec)
        if isinstance(orig_parsed, dict):
            original_paths = orig_parsed.get("paths", {}) or {}
    except Exception:
        pass

    # Parse le YAML LLM
    try:
        spec = yaml.safe_load(llm_yaml)
        if not isinstance(spec, dict):
            spec = {}
    except Exception:
        spec = {}
        corrections.append("YAML LLM invalide — reconstruction depuis original")

    spec = copy.deepcopy(spec)

    # ═══════════════════════════════════════
    # BLOC 0 — Nettoyage structure invalide
    # ═══════════════════════════════════════

    # Fix — servers dans info -> deplace a la racine
    if "info" in spec and isinstance(spec["info"], dict):
        if "servers" in spec["info"]:
            misplaced = spec["info"].pop("servers")
            if not spec.get("servers") and isinstance(misplaced, list):
                spec["servers"] = misplaced
            corrections.append("servers deplace de info -> racine (Fix WSO2)")

    # Fix — securitySchemes a la racine -> deplace dans components
    if "securitySchemes" in spec:
        root_schemes = spec.pop("securitySchemes")
        if "components" not in spec:
            spec["components"] = {}
        existing = spec["components"].get("securitySchemes", {})
        if isinstance(root_schemes, dict):
            root_schemes.update(existing)
            spec["components"]["securitySchemes"] = root_schemes
        corrections.append("securitySchemes racine -> components (Fix WSO2)")

    # Fix — version doit etre string
    if "info" in spec and isinstance(spec["info"], dict):
        v = spec["info"].get("version")
        if v is not None and not isinstance(v, str):
            spec["info"]["version"] = str(v) + ".0"
            corrections.append(f"version {v} -> string '{spec['info']['version']}'")
        elif isinstance(v, str) and v.replace(".", "").isdigit() and v.count(".") == 0:
            spec["info"]["version"] = v + ".0.0"
            corrections.append(f"version '{v}' -> '{spec['info']['version']}'")

    # ═══════════════════════════════════════
    # BLOC 1 — Structure de base obligatoire
    # ═══════════════════════════════════════
    spec["openapi"] = spec.get("openapi", "3.0.0")

    # Info
    if "info" not in spec:
        spec["info"] = {}
    info = spec["info"]
    if not info.get("title"):
        info["title"] = "BIAT API"
        corrections.append("title ajoute")
    if not info.get("version"):
        info["version"] = "1.0.0"
        corrections.append("version ajoute")
    if not info.get("description"):
        info["description"] = "API bancaire BIAT conforme aux standards de gouvernance IT."
        corrections.append("description ajoutee")
    if not info.get("contact"):
        info["contact"] = BIAT_CONTACT
        corrections.append("contact BIAT ajoute")

    # Servers
    if not spec.get("servers"):
        spec["servers"] = BIAT_SERVERS
        corrections.append("servers BIAT ajoutes")
    else:
        clean_servers = []
        for s in spec["servers"]:
            if not isinstance(s, dict):
                continue
            clean = {"url": s.get("url", "https://api.biat.com.tn/v1")}
            if "description" in s:
                clean["description"] = s["description"]
            if clean["url"].startswith("http://"):
                clean["url"] = clean["url"].replace("http://", "https://")
                corrections.append("HTTP -> HTTPS")
            if clean["url"].endswith("/"):
                clean["url"] = clean["url"].rstrip("/")
                corrections.append("Trailing slash supprime dans servers URL")
            clean_servers.append(clean)
        spec["servers"] = clean_servers if clean_servers else BIAT_SERVERS

    # ═══════════════════════════════════════
    # BLOC 2 — Securite WSO2 compliant
    # ═══════════════════════════════════════
    use_oauth2 = True
    if "apiKey" in original_spec.lower() or "bearer" in llm_suggestions.lower():
        use_oauth2 = True
        corrections.append("apiKey -> OAuth2 authorizationCode (upgrade securite BIAT)")

    if "securitySchemes" in spec:
        root_schemes = spec.pop("securitySchemes")
        if "components" not in spec:
            spec["components"] = {}
        if isinstance(root_schemes, dict):
            existing = spec["components"].get("securitySchemes", {})
            merged = {}
            merged.update(root_schemes)
            merged.update(existing)
            spec["components"]["securitySchemes"] = merged
        corrections.append("securitySchemes racine -> components.securitySchemes (Fix WSO2)")

    used_scopes = {}

    try:
        orig_parsed = yaml.safe_load(original_spec)
        if isinstance(orig_parsed, dict):
            for sch in orig_parsed.get("components", {}).get("securitySchemes", {}).values():
                if isinstance(sch, dict) and sch.get("type") == "oauth2":
                    for flow in sch.get("flows", {}).values():
                        if isinstance(flow, dict):
                            sc = flow.get("scopes", {})
                            if isinstance(sc, dict):
                                used_scopes.update(sc)
    except Exception:
        pass

    for path_item in spec.get("paths", {}).values():
        if not isinstance(path_item, dict):
            continue
        for method in ["get", "post", "put", "delete", "patch"]:
            op = path_item.get(method, {})
            if not isinstance(op, dict):
                continue
            for sec_item in op.get("security", []):
                if isinstance(sec_item, dict):
                    for scope_list in sec_item.values():
                        if isinstance(scope_list, list):
                            for s in scope_list:
                                if isinstance(s, str) and s:
                                    used_scopes[s] = used_scopes.get(s, s.replace(":", " ").replace("-", " "))

    if "components" not in spec:
        spec["components"] = {}
    if "securitySchemes" not in spec["components"]:
        spec["components"]["securitySchemes"] = {}

    schemes = spec["components"]["securitySchemes"]

    valid_schemes = {}
    for name, scheme in schemes.items():
        if not isinstance(scheme, dict):
            continue
        scheme_type = scheme.get("type", "")

        if scheme_type == "oauth2":
            flows = scheme.get("flows", {})
            clean_flows = {}

            source_flow = (flows.get("authorizationCode") or
                          flows.get("implicit") or
                          flows.get("password") or
                          flows.get("clientCredentials") or {})

            if not isinstance(source_flow, dict):
                source_flow = {}

            auth_url = (source_flow.get("authorizationUrl") or
                       "https://auth.biat.com.tn/oauth/authorize")
            token_url = (source_flow.get("tokenUrl") or
                        "https://auth.biat.com.tn/oauth/token")

            raw_scopes = source_flow.get("scopes", {})
            if isinstance(raw_scopes, list):
                clean_scopes = {s: s for s in raw_scopes if isinstance(s, str)}
            elif isinstance(raw_scopes, dict):
                clean_scopes = raw_scopes
            else:
                clean_scopes = {}

            if used_scopes:
                merged_scopes = dict(used_scopes)
                merged_scopes.update(clean_scopes)
                clean_scopes = merged_scopes

            if not clean_scopes:
                clean_scopes = {"read": "Read access", "write": "Write access"}

            clean_flows["authorizationCode"] = {
                "authorizationUrl": auth_url,
                "tokenUrl": token_url,
                "scopes": clean_scopes
            }

            if "implicit" in flows or "password" in flows:
                corrections.append(f"flow implicit/password -> authorizationCode dans {name}")

            valid_schemes[name] = {"type": "oauth2", "flows": clean_flows}

        elif scheme_type == "http":
            http_scheme = scheme.get("scheme", "bearer").lower()
            if http_scheme == "basic":
                valid_schemes["OAuth2"] = copy.deepcopy(OAUTH2_SCHEME)
                corrections.append(f"type:http scheme:basic -> OAuth2 authorizationCode (WSO2 incompatible)")
            else:
                valid_schemes[name] = {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": scheme.get("bearerFormat", "JWT")
                }

        elif scheme_type == "apiKey":
            valid_schemes["OAuth2"] = copy.deepcopy(OAUTH2_SCHEME)
            corrections.append(f"apiKey -> OAuth2 authorizationCode (securite renforcee)")
            break

        elif scheme_type in ("openid-connect", "openidconnect", "oidc", ""):
            auth_url = (scheme.get("authorizationUrl") or
                       scheme.get("openIdConnectUrl") or
                       "https://auth.biat.com.tn/oauth/authorize")
            token_url = scheme.get("tokenUrl", "https://auth.biat.com.tn/oauth/token")
            valid_schemes[name] = {
                "type": "oauth2",
                "flows": {
                    "authorizationCode": {
                        "authorizationUrl": auth_url,
                        "tokenUrl": token_url,
                        "scopes": {"read": "Read access", "write": "Write access"}
                    }
                }
            }
            corrections.append(f"type:{scheme_type} -> oauth2 authorizationCode dans {name}")

    if not valid_schemes:
        valid_schemes["OAuth2"] = copy.deepcopy(OAUTH2_SCHEME)
        corrections.append("OAuth2 authorizationCode ajoute (scheme manquant)")

    if len(valid_schemes) > 1:
        biat_scheme = None
        biat_name = None
        for n, s in valid_schemes.items():
            flows = s.get("flows", {})
            ac = flows.get("authorizationCode", {})
            if "biat.com.tn" in ac.get("authorizationUrl", ""):
                biat_scheme = s
                biat_name = n
                break
        if biat_scheme and biat_name:
            valid_schemes = {biat_name: biat_scheme}
            corrections.append(f"Schemes dupliques -> garde {biat_name} (URLs BIAT)")

    spec["components"]["securitySchemes"] = valid_schemes

    first_scheme = list(valid_schemes.keys())[0]
    current_security = spec.get("security", [])

    security_ok = False
    if current_security:
        for item in current_security:
            if isinstance(item, dict) and first_scheme in item:
                security_ok = True
                break

    if not security_ok:
        spec["security"] = [{first_scheme: []}]
        corrections.append(f"security[] -> {first_scheme}")

    # ═══════════════════════════════════════
    # BLOC 3 — Tags globaux
    # ═══════════════════════════════════════
    paths = spec.get("paths", {})
    if not paths and original_paths:
        spec["paths"] = copy.deepcopy(original_paths)
        paths = spec["paths"]
        corrections.append(f"paths recuperes de l'original ({len(original_paths)} endpoint(s))")

    operation_tags = set()

    for path_item in paths.values():
        if not isinstance(path_item, dict):
            continue
        for method in ["get", "post", "put", "delete", "patch", "options", "head"]:
            op = path_item.get(method, {})
            if isinstance(op, dict):
                for t in op.get("tags", []):
                    if isinstance(t, str):
                        operation_tags.add(t)

    global_tags = spec.get("tags", [])
    global_tag_names = {t["name"] for t in global_tags
                        if isinstance(t, dict) and "name" in t}

    for tag in operation_tags:
        if tag not in global_tag_names:
            if "tags" not in spec:
                spec["tags"] = []
            spec["tags"].append({"name": tag, "description": f"{tag} operations"})
            corrections.append(f"tag global '{tag}' ajoute")

    if not operation_tags and not global_tag_names:
        spec["tags"] = [{"name": "BIAT_Services", "description": "BIAT Banking Services"}]
        for path, path_item in paths.items():
            if not isinstance(path_item, dict):
                continue
            for method in ["get", "post", "put", "delete", "patch"]:
                op = path_item.get(method, {})
                if isinstance(op, dict):
                    if not op.get("tags"):
                        op["tags"] = ["BIAT_Services"]
        corrections.append("BIAT_Services ajoute (tags manquants)")

    # ═══════════════════════════════════════
    # BLOC 4 — Path parameters + operation fixes
    # ═══════════════════════════════════════
    for path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue

        path_params_in_url = re.findall(r'\{(\w+)\}', path)

        for method in ["get", "post", "put", "delete", "patch"]:
            op = path_item.get(method, {})
            if not isinstance(op, dict):
                continue

            if not op.get("description"):
                summary = op.get("summary", "")
                op["description"] = summary if summary else f"Operation {method.upper()} {path}"
                corrections.append(f"description ajoutee sur {method.upper()} {path}")

            if not op.get("operationId"):
                op["operationId"] = f"{method}{path.replace('/', '_').replace('{', '').replace('}', '').strip('_').title()}"
                corrections.append(f"operationId ajoute sur {method.upper()} {path}")

            if not op.get("tags"):
                tag_name = list(operation_tags)[0] if operation_tags else "BIAT_Services"
                op["tags"] = [tag_name]
                corrections.append(f"tags ajoutes sur {method.upper()} {path}")

            if "security" not in op:
                op["security"] = [{first_scheme: []}]

            body_params = [p for p in op.get("parameters", [])
                          if isinstance(p, dict) and p.get("in") == "body"]
            if body_params:
                op["parameters"] = [p for p in op.get("parameters", [])
                                   if not (isinstance(p, dict) and p.get("in") == "body")]
                if not op["parameters"]:
                    del op["parameters"]
                properties = {}
                for bp in body_params:
                    pname = bp.get("name", "body")
                    pschema = bp.get("schema", {"type": "string"})
                    properties[pname] = pschema
                op["requestBody"] = {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": properties
                            }
                        }
                    }
                }
                corrections.append(f"in:body -> requestBody (OpenAPI 3.0) sur {method.upper()} {path}")

            path_params_in_url = re.findall(r'\{(\w+)\}', path)
            clean_params = []
            for p in op.get("parameters", []):
                if not isinstance(p, dict):
                    continue
                if p.get("in") == "path" and p.get("name") not in path_params_in_url:
                    corrections.append(
                        f"path param '{p.get('name')}' supprime "
                        f"(absent de l'URL {path})"
                    )
                else:
                    clean_params.append(p)
            if len(clean_params) != len(op.get("parameters", [])):
                op["parameters"] = clean_params
                if not op["parameters"]:
                    del op["parameters"]

            existing_param_names = [
                p.get("name") for p in op.get("parameters", [])
                if isinstance(p, dict)
            ]
            path_level_params = [
                p.get("name") for p in path_item.get("parameters", [])
                if isinstance(p, dict) and p.get("in") == "path"
            ]

            for param in path_params_in_url:
                if param not in existing_param_names and param not in path_level_params:
                    if "parameters" not in op:
                        op["parameters"] = []
                    op["parameters"].insert(0, {
                        "name": param,
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string"},
                        "description": f"{param} identifier"
                    })
                    corrections.append(f"path param '{{{param}}}' declare")

            if not op.get("responses"):
                op["responses"] = {
                    "200": {"description": "Success"},
                    "401": {"description": "Unauthorized"},
                    "403": {"description": "Forbidden"}
                }

    # ═══════════════════════════════════════
    # BLOC 5 — Nettoyage final
    # ═══════════════════════════════════════
    for key in list(spec.keys()):
        if key.startswith("x-wso2"):
            del spec[key]
            corrections.append(f"Extension {key} supprimee")

    result = yaml.dump(
        spec,
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
        indent=2
    )

    return result, corrections


# ─────────────────────────────────────────
# TEST
# ─────────────────────────────────────────
if __name__ == "__main__":
    bad_yaml = """
openapi: 3.0.0
info:
  title: API Consultation Solde
  version: 1.0.0
  description: Permet de consulter le solde.
paths:
  /accounts/{accountId}/balance:
    get:
      summary: Recuperer le solde
      operationId: getBalance
      tags: [BIAT_Services]
      responses:
        '200':
          description: OK
components:
  securitySchemes:
    ApiKeyAuth:
      type: apiKey
      in: header
      name: X-API-KEY
security:
  - ApiKeyAuth: []
"""
    fixed, corrections = build_compliant_yaml(bad_yaml, "use OAuth2 authorizationCode")
    print("=== CORRECTIONS ===")
    for c in corrections:
        print(f"  -> {c}")
    print("\n=== YAML FINAL ===")
    print(fixed)