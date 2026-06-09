package biat.api.governance

import rego.v1

# ─────────────────────────────────────────
# RÈGLE 1 — securitySchemes obligatoire
# ─────────────────────────────────────────
violations contains msg if {
    not _has_security_schemes
    msg := {
        "code":     "biat-security-required",
        "message":  "BIAT Policy: 'securitySchemes' est obligatoire (OAuth2 ou JWT). Toute API bancaire doit etre authentifiee.",
        "severity": 0,
        "path":     ["components", "securitySchemes"],
        "category": "security"
    }
}

_has_security_schemes if {
    input.components.securitySchemes
    count(input.components.securitySchemes) > 0
}

# ─────────────────────────────────────────
# RÈGLE 2 — security global obligatoire
# ─────────────────────────────────────────
violations contains msg if {
    not _has_global_security
    msg := {
        "code":     "biat-security-global",
        "message":  "BIAT Policy: La section 'security' globale est manquante. Appliquez un scheme OAuth2 ou Bearer.",
        "severity": 0,
        "path":     ["security"],
        "category": "security"
    }
}

_has_global_security if {
    input.security
    count(input.security) > 0
}

# ─────────────────────────────────────────
# RÈGLE 3 — HTTPS obligatoire dans servers
# ─────────────────────────────────────────
violations contains msg if {
    some i
    server := input.servers[i]
    not startswith(server.url, "https://")
    msg := {
        "code":     "biat-https-required",
        "message":  sprintf("BIAT Policy: Le serveur '%v' doit utiliser HTTPS.", [server.url]),
        "severity": 0,
        "path":     ["servers", format_int(i, 10), "url"],
        "category": "security"
    }
}

# ─────────────────────────────────────────
# RÈGLE 4 — version obligatoire
# ─────────────────────────────────────────
violations contains msg if {
    not _has_version
    msg := {
        "code":     "biat-version-required",
        "message":  "BIAT Policy: 'info.version' est obligatoire. Exemple : '1.0.0' ou 'v1'.",
        "severity": 0,
        "path":     ["info", "version"],
        "category": "design"
    }
}

_has_version if {
    input.info.version
    count(input.info.version) > 0
}

# ─────────────────────────────────────────
# RÈGLE 5 — contact obligatoire
# ─────────────────────────────────────────
violations contains msg if {
    not _has_contact
    msg := {
        "code":     "biat-contact-required",
        "message":  "BIAT Policy: 'info.contact' est obligatoire. Indiquez l'equipe responsable de l'API.",
        "severity": 1,
        "path":     ["info", "contact"],
        "category": "design"
    }
}

_has_contact if {
    input.info.contact
    count(input.info.contact) > 0
}

# ─────────────────────────────────────────
# RÈGLE 6 — description obligatoire
# ─────────────────────────────────────────
violations contains msg if {
    not _has_description
    msg := {
        "code":     "biat-description-required",
        "message":  "BIAT Policy: 'info.description' est obligatoire. Decrivez le role fonctionnel de l'API.",
        "severity": 1,
        "path":     ["info", "description"],
        "category": "design"
    }
}

_has_description if {
    input.info.description
    count(input.info.description) > 0
}

# ─────────────────────────────────────────
# RÈGLE 7 — titre suffisamment long
# ─────────────────────────────────────────
violations contains msg if {
    _has_short_title
    msg := {
        "code":     "biat-title-too-short",
        "message":  sprintf("BIAT Policy: Le titre '%v' est trop court (moins de 5 caracteres).", [input.info.title]),
        "severity": 1,
        "path":     ["info", "title"],
        "category": "design"
    }
}

_has_short_title if {
    input.info.title
    count(input.info.title) < 5
}

# ─────────────────────────────────────────
# RÈGLE 8 — operationId obligatoire
# ─────────────────────────────────────────
violations contains msg if {
    some path_key, method
    operation := input.paths[path_key][method]
    http_methods := {"get", "post", "put", "delete", "patch", "options", "head"}
    method in http_methods
    not _operation_has_id(operation)
    msg := {
        "code":     "biat-operation-id-required",
        "message":  sprintf("BIAT Policy: L'operation '%v %v' doit avoir un 'operationId' unique.", [upper(method), path_key]),
        "severity": 1,
        "path":     ["paths", path_key, method, "operationId"],
        "category": "design"
    }
}

_operation_has_id(op) if {
    op.operationId
    count(op.operationId) > 0
}

# ─────────────────────────────────────────
# RÈGLE 9 — tags obligatoires par opération
# ─────────────────────────────────────────
violations contains msg if {
    some path_key, method
    operation := input.paths[path_key][method]
    http_methods := {"get", "post", "put", "delete", "patch"}
    method in http_methods
    not _operation_has_tags(operation)
    msg := {
        "code":     "biat-tags-required",
        "message":  sprintf("BIAT Policy: L'operation '%v %v' doit avoir au moins un tag metier BIAT.", [upper(method), path_key]),
        "severity": 1,
        "path":     ["paths", path_key, method, "tags"],
        "category": "design"
    }
}

_operation_has_tags(op) if {
    op.tags
    count(op.tags) > 0
}

# ─────────────────────────────────────────
# RÉSUMÉ
# ─────────────────────────────────────────
allow if {
    count(violations) == 0
}
