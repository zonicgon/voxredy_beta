"""VoxReady · conexión a la base de datos (PostgreSQL en Neon) — v58

Rutas /api/auth/* (cuentas), /api/escenarios*, /api/sesiones*, /api/agenda, /api/organizacion*,
/api/cuenta/borrado, /api/borrados*, /api/panel y /api/bd/estado.

Variables de entorno (en Vercel):
  DATABASE_URL   cadena de conexión de Neon (la crea la integración Vercel–Neon)
  JWT_SECRET     texto largo y aleatorio para firmar los tokens de sesión
  ACCESO_DEMO    "0" para apagar los botones de acceso rápido de la beta (por defecto, encendidos)
  RESEND_API_KEY y CORREO_REMITENTE   (opcional) para mandar el código de recuperación de contraseña

La página usa la base solo si DATABASE_URL y JWT_SECRET están configuradas; si no, sigue como maqueta
(todo en el navegador). Los nombres de la página (en español) se traducen aquí a los de la base (en inglés).
"""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import random
import re
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

try:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb
except ImportError:  # sin la librería, la página sigue como maqueta
    psycopg = None

router = APIRouter()
_CONFIG = {"temas": {}, "version": "", "limitar": None, "calcular_global": None, "calcular_trabajar": None}

# ------------------------------------------------------------------ equivalencias página ↔ base
CATEGORIA = {"Sanitaria": "health", "Reputacional": "reputational", "Operativa": "operational"}
NIVEL = {"Básico": "basic", "Intermedio": "intermediate", "Difícil": "hard"}
OPTICA = {"Empática": "empathetic", "Formal": "formal", "Técnica": "technical"}
ROL = {"vocero": "spokesperson", "admin": "client_admin", "revisor": "master_config"}
AREA = {"Expresión": "expression", "Tono de voz": "voice_tone", "Coherencia": "coherence", "Empatía": "empathy"}
AREA_ES = {v: k for k, v in AREA.items()}
NIVEL_AREA = {"Prioridad alta": "high_priority", "Por reforzar": "reinforce", "Afinar detalles": "fine_tune"}
CONSERVAR = {"completo": "full", "solo_notas": "scores_only"}
_inv = lambda d: {v: k for k, v in d.items()}
CATEGORIA_ES, NIVEL_ES, OPTICA_ES, ROL_ES, CONSERVAR_ES = map(_inv, (CATEGORIA, NIVEL, OPTICA, ROL, CONSERVAR))
LIMITES = {"titulo": 80, "contexto": 1500, "item": 220, "dossier": 300, "max_items": 8, "max_dossier": 10}
DEMO = {
    "bryan.retamales@voxready.demo": ("Bryan", "Retamales", "spokesperson"),
    "carlos.ruiz@voxready.demo": ("Carlos", "Ruiz", "client_admin"),
    "valentina.soto@voxready.demo": ("Valentina", "Soto", "master_config"),  # v60: revisora de VoxReady (configurador maestro)
}
ITERACIONES = 390_000  # PBKDF2-SHA256


def configurar(temas, version, limitar=None, calcular_global=None, calcular_trabajar=None, rubrica_defecto=None):
    """app.py entrega los temas de ejemplo (para «Restaurar el original»), su versión, el límite por IP y (v60) las
    fórmulas de la nota global y de las áreas a trabajar, para recalcular el informe cuando una persona corrige notas."""
    _CONFIG.update(temas=temas, version=version, limitar=limitar, calcular_global=calcular_global, calcular_trabajar=calcular_trabajar,
                   rubrica_defecto=rubrica_defecto or {})


def url_bd():
    return os.getenv("DATABASE_URL", "").strip()


def secreto():
    return os.getenv("JWT_SECRET", "").strip()


def disponible():
    return bool(psycopg and url_bd() and len(secreto()) >= 16)


def motivo_no_disponible():
    if psycopg is None:
        return "Falta la librería psycopg en requirements.txt."
    if not url_bd():
        return "Falta DATABASE_URL en las variables de entorno."
    if len(secreto()) < 16:
        return "Falta JWT_SECRET (al menos 16 caracteres) en las variables de entorno."
    return ""


@contextmanager
def conexion():
    if not disponible():
        raise HTTPException(status_code=503, detail="La base de datos no está configurada: " + motivo_no_disponible())
    try:
        # prepare_threshold=None: Neon usa un «pooler» que no admite sentencias preparadas
        con = psycopg.connect(url_bd(), row_factory=dict_row, connect_timeout=10, prepare_threshold=None)
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"No se pudo conectar a la base de datos ({type(e).__name__}).")
    try:
        with con:
            yield con
    finally:
        con.close()


_ESTADO_CACHE = {"t": 0, "v": None}


def estado(forzar=False):
    """Para /api/salud y el diagnóstico: ¿hay conexión? ¿cuántas tablas y escenarios?"""
    if not disponible():
        return {"configurada": False, "conectada": False, "detalle": motivo_no_disponible()}
    if not forzar and _ESTADO_CACHE["v"] and time.time() - _ESTADO_CACHE["t"] < 60:
        return _ESTADO_CACHE["v"]
    t0 = time.time()
    try:
        with conexion() as c:
            tablas = c.execute("SELECT count(*) AS n FROM information_schema.tables WHERE table_schema = 'public' "
                               "AND table_type = 'BASE TABLE'").fetchone()["n"]
            escenarios = c.execute("SELECT count(*) AS n FROM scenario WHERE status <> 'archived'").fetchone()["n"]
            usuarios = c.execute("SELECT count(*) AS n FROM app_user").fetchone()["n"]
            migrada = c.execute("""SELECT count(*) AS n FROM information_schema.columns
                                   WHERE table_name = 'client' AND column_name = 'invite_code'""").fetchone()["n"] > 0
            organizaciones = c.execute("SELECT count(*) AS n FROM client").fetchone()["n"]
        v = {"configurada": True, "conectada": True, "tablas": tablas, "escenarios": escenarios, "usuarios": usuarios,
             "organizaciones": organizaciones, "modelo": "v2.2" if migrada else "v2.1", "falta_migracion": not migrada,
             "ms": round((time.time() - t0) * 1000)}
    except HTTPException as e:
        v = {"configurada": True, "conectada": False, "detalle": e.detail}
    except Exception as e:  # tablas que no existen, permisos…
        v = {"configurada": True, "conectada": False, "detalle": f"Conecta, pero falla la consulta ({type(e).__name__}): ¿corriste voxready_neon.sql?"}
    _ESTADO_CACHE.update(t=time.time(), v=v)
    return v


# ------------------------------------------------------------------ contraseñas y tokens
def cifrar(contrasena):
    sal = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", contrasena.encode("utf-8"), sal, ITERACIONES)
    return f"pbkdf2_sha256${ITERACIONES}${base64.b64encode(sal).decode()}${base64.b64encode(h).decode()}"


def verificar(contrasena, guardado):
    try:
        alg, it, sal, h = guardado.split("$")
        if alg != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac("sha256", contrasena.encode("utf-8"), base64.b64decode(sal), int(it))
        return hmac.compare_digest(calc, base64.b64decode(h))
    except Exception:
        return False


def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def crear_token(u):
    cab = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    ahora = int(time.time())
    cuerpo = _b64(json.dumps({"sub": str(u["id"]), "cli": str(u["client_id"]), "rol": u["role"],
                              "iat": ahora, "exp": ahora + 7 * 24 * 3600}).encode())
    firma = _b64(hmac.new(secreto().encode(), f"{cab}.{cuerpo}".encode(), hashlib.sha256).digest())
    return f"{cab}.{cuerpo}.{firma}"


def leer_token(token):
    try:
        cab, cuerpo, firma = token.split(".")
        esperado = _b64(hmac.new(secreto().encode(), f"{cab}.{cuerpo}".encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(esperado, firma):
            return None
        datos = json.loads(_b64d(cuerpo))
        return datos if datos.get("exp", 0) > time.time() else None
    except Exception:
        return None


def _token_de(authorization):
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def usuario_de_token(c, authorization):
    datos = leer_token(_token_de(authorization)) if authorization else None
    if not datos:
        return None
    return c.execute("""SELECT u.* FROM app_user u LEFT JOIN client cl ON cl.id = u.client_id
                        WHERE u.id = %s AND u.status = 'active' AND (u.client_id IS NULL OR cl.status = 'active')""",
                     (datos["sub"],)).fetchone()


def _limitar(request: Request):
    if _CONFIG["limitar"]:
        _CONFIG["limitar"](request)


def usuario_actual(request: Request, authorization: Optional[str] = Header(default=None)):
    _limitar(request)
    with conexion() as c:
        u = usuario_de_token(c, authorization)
    if not u:
        raise HTTPException(status_code=401, detail="Tu sesión venció. Vuelve a iniciar sesión.")
    return u


def admin_actual(u=Depends(usuario_actual)):
    if u["role"] not in ("client_admin", "master_config"):
        raise HTTPException(status_code=403, detail="Solo el administrador del cliente puede hacer esto.")
    return u


def revisor_actual(u=Depends(usuario_actual)):
    """v60: la revisión humana es del configurador maestro (equipo de VoxReady), no del admin del cliente:
    así el admin sigue sin ver las notas de cada vocero."""
    if u["role"] != "master_config":
        raise HTTPException(status_code=403, detail="Solo el equipo revisor de VoxReady puede revisar informes.")
    return u


def ms(t):
    if t is None:
        return None
    if isinstance(t, date) and not isinstance(t, datetime):
        t = datetime(t.year, t.month, t.day, tzinfo=timezone.utc)
    return int(t.timestamp() * 1000)


def publico(u):
    return {"id": str(u["id"]), "organization_id": str(u["client_id"]) if u["client_id"] else None,
            "nombre": u["first_name"] or u["display_name"], "apellido": u["last_name"] or "",
            "correo": u["email"], "rol": ROL_ES.get(u["role"], "vocero"),
            "demo": u["email"].endswith("@voxready.demo"), "creado": ms(u["created_at"])}


def limpio(t, n):
    return re.sub(r"\s+", " ", str(t or "")).strip()[:n]


def correo_valido(c):
    return re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", c or "") is not None


def cliente_registro(c):
    """En la beta, las cuentas nuevas entran a la organización demo (la primera creada)."""
    r = c.execute("SELECT id FROM client WHERE status = 'active' ORDER BY created_at, id LIMIT 1").fetchone()
    if not r:
        raise HTTPException(status_code=503, detail="La base no tiene ninguna organización: corre voxready_neon.sql.")
    return r["id"]


# ------------------------------------------------------------------ estado (público, sin conexión)
@router.get("/api/bd/estado")
def bd_estado():
    """La página decide aquí si usa la base o sigue como maqueta. No conecta: solo mira la configuración."""
    return {"disponible": disponible(), "detalle": motivo_no_disponible(),
            "acceso_demo": os.getenv("ACCESO_DEMO", "1").strip() not in ("0", "no", "false"),
            "correo_recuperacion": bool(os.getenv("RESEND_API_KEY") and os.getenv("CORREO_REMITENTE"))}


# ------------------------------------------------------------------ cuentas
class Registro(BaseModel):
    nombre: str = Field(max_length=60)
    apellido: str = Field(max_length=60)
    correo: str = Field(max_length=120)
    contrasena: str = Field(min_length=6, max_length=200)
    codigo: str = Field(default="", max_length=16)  # v61: código de invitación de la organización


class Entrada(BaseModel):
    correo: str = Field(max_length=120)
    contrasena: str = Field(max_length=200)


class Demo(BaseModel):
    correo: str = Field(max_length=120)


class PedirCodigo(BaseModel):
    correo: str = Field(max_length=120)


class Restablecer(BaseModel):
    correo: str = Field(max_length=120)
    codigo: str = Field(max_length=10)
    nueva: str = Field(min_length=6, max_length=200)


def _respuesta_sesion(c, u):
    c.execute("UPDATE app_user SET last_login_at = now() WHERE id = %s", (u["id"],))
    return {"token": crear_token(u), "usuario": publico(u)}


@router.post("/api/auth/registrar")
def registrar(d: Registro, request: Request):
    _limitar(request)
    nombre, apellido, correo = limpio(d.nombre, 60), limpio(d.apellido, 60), limpio(d.correo, 120).lower()
    if not nombre or not apellido:
        raise HTTPException(status_code=400, detail="Escribe tu nombre y tu apellido.")
    if not correo_valido(correo):
        raise HTTPException(status_code=400, detail="Escribe un correo válido.")
    codigo = re.sub(r"[^A-Za-z0-9]", "", d.codigo or "").upper()
    if not codigo:
        raise HTTPException(status_code=400, detail="Escribe el código de invitación que te dio tu organización.")
    with conexion() as c:
        org = c.execute("SELECT * FROM client WHERE upper(invite_code) = %s", (codigo,)).fetchone()
        if not org:
            raise HTTPException(status_code=400, detail="Ese código de invitación no existe. Revísalo o pídeselo al admin de tu organización.")
        if org["status"] != "active":
            raise HTTPException(status_code=403, detail="Esa organización está suspendida. Habla con el admin de tu organización.")
        if org["max_voceros"]:
            n = c.execute("SELECT count(*) AS n FROM app_user WHERE client_id = %s AND role = 'spokesperson' AND status = 'active'", (org["id"],)).fetchone()["n"]
            if n >= org["max_voceros"]:
                raise HTTPException(status_code=403, detail="Tu organización ya usó todos sus cupos de voceros. Habla con su admin.")
        if c.execute("SELECT 1 FROM app_user WHERE lower(email) = %s", (correo,)).fetchone():
            raise HTTPException(status_code=409, detail="Ya existe una cuenta con ese correo. Inicia sesión.")
        u = c.execute("""INSERT INTO app_user (client_id, email, display_name, first_name, last_name, password_hash, role)
                         VALUES (%s, %s, %s, %s, %s, %s, 'spokesperson') RETURNING *""",
                      (org["id"], correo, f"{nombre} {apellido}", nombre, apellido, cifrar(d.contrasena))).fetchone()
        return _respuesta_sesion(c, u)


@router.post("/api/auth/entrar")
def entrar(d: Entrada, request: Request):
    _limitar(request)
    correo = limpio(d.correo, 120).lower()
    with conexion() as c:
        u = c.execute("""SELECT u.* FROM app_user u LEFT JOIN client cl ON cl.id = u.client_id
                         WHERE lower(u.email) = %s AND u.status = 'active'""", (correo,)).fetchone()
        if u and u["client_id"] and c.execute("SELECT status FROM client WHERE id = %s", (u["client_id"],)).fetchone()["status"] != "active":
            raise HTTPException(status_code=403, detail="Tu organización está suspendida. Habla con el admin de tu organización.")
        if not u and correo in DEMO and d.contrasena == "voxready" and bd_estado()["acceso_demo"]:
            u = _crear_demo(c, correo)
        if not u or not verificar(d.contrasena, u["password_hash"]):
            raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos.")
        return _respuesta_sesion(c, u)


def _crear_demo(c, correo):
    nombre, apellido, rol = DEMO[correo]
    return c.execute("""INSERT INTO app_user (client_id, email, display_name, first_name, last_name, password_hash, role)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT ((lower(email))) DO UPDATE SET status = app_user.status RETURNING *""",
                     (None if rol == "master_config" else cliente_registro(c), correo, f"{nombre} {apellido}", nombre, apellido,
                      cifrar("voxready"), rol)).fetchone()  # el configurador maestro no pertenece a una organización


@router.post("/api/auth/demo")
def entrar_demo(d: Demo, request: Request):
    """Botones de «Acceso rápido» de la beta. Se apagan con ACCESO_DEMO=0."""
    _limitar(request)
    correo = limpio(d.correo, 120).lower()
    if correo not in DEMO or not bd_estado()["acceso_demo"]:
        raise HTTPException(status_code=403, detail="El acceso rápido está desactivado.")
    with conexion() as c:
        u = c.execute("SELECT * FROM app_user WHERE lower(email) = %s", (correo,)).fetchone() or _crear_demo(c, correo)
        if u["status"] != "active":
            raise HTTPException(status_code=403, detail="Esa cuenta está desactivada.")
        return _respuesta_sesion(c, u)


@router.get("/api/auth/yo")
def yo(u=Depends(usuario_actual)):
    return {"usuario": publico(u)}


def _enviar_correo(destino, codigo):
    clave, remitente = os.getenv("RESEND_API_KEY", "").strip(), os.getenv("CORREO_REMITENTE", "").strip()
    if not (clave and remitente):
        return False
    cuerpo = json.dumps({"from": remitente, "to": [destino], "subject": "Tu código de VoxReady",
                         "text": f"Tu código para cambiar la contraseña de VoxReady es {codigo}. Vence en 15 minutos. "
                                 "Si no lo pediste, ignora este correo.",
                         "html": ('<div style="font-family:Arial,sans-serif;font-size:15px;color:#17354F">'
                                  "<p>Tu código para cambiar la contraseña de <b>VoxReady</b> es:</p>"
                                  f'<p style="font-size:28px;letter-spacing:6px;font-weight:bold">{codigo}</p>'
                                  "<p>Vence en 15 minutos. Si no lo pediste, ignora este correo.</p></div>")}).encode()
    req = urllib.request.Request(os.getenv("RESEND_API_URL", "https://api.resend.com/emails"), data=cuerpo, method="POST",
                                 headers={"Authorization": f"Bearer {clave}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return 200 <= r.status < 300
    except urllib.error.HTTPError as e:  # Resend explica el motivo (dominio sin verificar, clave mala…): queda en los logs de Vercel
        print("Resend rechazó el correo:", e.code, e.read()[:300])
        return False
    except (urllib.error.URLError, OSError) as e:
        print("No se pudo contactar a Resend:", repr(e)[:200])
        return False


def _hash_codigo(codigo):
    return hmac.new(secreto().encode(), codigo.encode(), hashlib.sha256).hexdigest()


@router.post("/api/auth/codigo")
def pedir_codigo(d: PedirCodigo, request: Request):
    _limitar(request)
    if not bd_estado()["correo_recuperacion"]:
        raise HTTPException(status_code=503, detail="La recuperación por correo todavía no está configurada en el servidor. "
                                                    "Pídele a quien administra VoxReady que te ayude a entrar.")
    correo = limpio(d.correo, 120).lower()
    if not correo_valido(correo):
        raise HTTPException(status_code=400, detail="Escribe un correo válido.")
    with conexion() as c:
        u = c.execute("SELECT id FROM app_user WHERE lower(email) = %s AND status = 'active'", (correo,)).fetchone()
        if u:
            codigo = f"{secrets.randbelow(900000) + 100000}"
            c.execute("DELETE FROM password_reset WHERE user_id = %s", (u["id"],))
            c.execute("INSERT INTO password_reset (user_id, code_hash) VALUES (%s, %s)", (u["id"], _hash_codigo(codigo)))
            if not _enviar_correo(correo, codigo):
                raise HTTPException(status_code=502, detail="No se pudo enviar el correo. Prueba de nuevo en unos minutos.")
    return {"codigo": None}  # no se revela si la cuenta existe


@router.post("/api/auth/restablecer")
def restablecer(d: Restablecer, request: Request):
    _limitar(request)
    correo = limpio(d.correo, 120).lower()
    with conexion() as c:
        r = c.execute("""SELECT p.*, u.id AS uid FROM password_reset p JOIN app_user u ON u.id = p.user_id
                         WHERE lower(u.email) = %s AND p.expires_at > now() AND p.used_at IS NULL
                         ORDER BY p.created_at DESC LIMIT 1""", (correo,)).fetchone()
        if not r:
            raise HTTPException(status_code=400, detail="El código venció o no existe. Pide uno nuevo.")
        if r["attempts"] >= 5:
            raise HTTPException(status_code=429, detail="Demasiados intentos. Pide un código nuevo.")
        if not hmac.compare_digest(r["code_hash"], _hash_codigo(d.codigo.strip())):
            c.execute("UPDATE password_reset SET attempts = attempts + 1 WHERE id = %s", (r["id"],))
            c.commit()
            raise HTTPException(status_code=400, detail="El código no es correcto.")
        c.execute("UPDATE app_user SET password_hash = %s WHERE id = %s", (cifrar(d.nueva), r["uid"]))
        c.execute("UPDATE password_reset SET used_at = now() WHERE id = %s", (r["id"],))
    return {"ok": True}


# ------------------------------------------------------------------ escenarios
SQL_ESCENARIOS = """
SELECT s.*, cl.retention_days AS ret_cliente,
       coalesce(json_agg(json_build_object('kind', i.kind, 'text', i.text) ORDER BY i.kind, i.sort_order)
                FILTER (WHERE i.id IS NOT NULL), '[]') AS items
FROM scenario s JOIN client cl ON cl.id = s.client_id
LEFT JOIN scenario_item i ON i.scenario_id = s.id
WHERE s.client_id = %s AND s.status <> 'archived' {extra}
GROUP BY s.id, cl.retention_days
ORDER BY s.sort_order, s.created_at
"""


def escenario_pagina(r, con_dossier):
    items = r["items"] if isinstance(r["items"], list) else json.loads(r["items"] or "[]")
    idata = r["interviewer_data"] or {}
    de = lambda k: [x["text"] for x in items if x["kind"] == k]
    return {
        "id": r["slug"], "uuid": str(r["id"]), "base_id": r["template_slug"], "modificado": r["is_modified"],
        "activo": r["status"] == "active", "titulo": r["title"], "icono": r["icon"] or "📰",
        "categoria": CATEGORIA_ES.get(r["category"], "Reputacional"), "publico": r["audience"],
        "nivel": NIVEL_ES.get(r["difficulty"], "Intermedio"), "duracion": f"≈ {r['estimated_minutes']} min",
        "resumen": r["summary"], "contexto": r["context"], "optica": OPTICA_ES.get(r["optics"], "Formal"),
        "optica_detalle": r["optics_detail"] or "", "afectados": idata.get("afectados", ""),
        "consecuencia": idata.get("consecuencia", ""), "retencion_dias": r["retention_days"],
        "retencion_efectiva": r["retention_days"] or r["ret_cliente"], "idiomas": r["languages"],
        "orden": r["sort_order"], "creado": ms(r["created_at"]),
        "mensajes_clave": de("key_message"), "lineas_rojas": de("red_line"),
        "dossier": de("dossier") if con_dossier else [],
    }


def _escenarios(c, client_id, incluir_inactivos=False):
    extra = "" if incluir_inactivos else "AND s.status = 'active'"
    return c.execute(SQL_ESCENARIOS.format(extra=extra), (client_id,)).fetchall()


def _escenario_por_slug(c, client_id, slug):
    filas = c.execute(SQL_ESCENARIOS.format(extra="AND s.slug = %s"), (client_id, slug)).fetchall()
    return filas[0] if filas else None


@router.get("/api/escenarios")
def listar_escenarios(inactivos: int = 0, u=Depends(usuario_actual)):
    es_admin = u["role"] != "spokesperson"
    with conexion() as c:
        filas = _escenarios(c, u["client_id"], bool(inactivos) and es_admin)
    return {"escenarios": [escenario_pagina(r, es_admin) for r in filas]}


def definicion_para_entrevista(authorization, slug):
    """Para /api/entrevistar y /api/evaluar: el tema completo (con lo que sabe el periodista) sale de la base,
    con el token del usuario. Así el dossier nunca pasa por la página. Devuelve None si no aplica."""
    if not (disponible() and authorization and slug):
        return None
    try:
        with conexion() as c:
            u = usuario_de_token(c, authorization)
            if not u:
                return None
            r = _escenario_por_slug(c, u["client_id"], slug)
    except HTTPException:
        return None
    if not r:
        return None
    e = escenario_pagina(r, True)
    idata = r["interviewer_data"] or {}
    return {"base_id": r["template_slug"], "titulo": e["titulo"], "contexto": e["contexto"], "escena": idata.get("escena", ""),
            "optica": e["optica"], "optica_detalle": e["optica_detalle"], "publico": e["publico"],
            "mensajes_clave": e["mensajes_clave"], "lineas_rojas": e["lineas_rojas"], "dossier": e["dossier"],
            "afectados": e["afectados"], "consecuencia": e["consecuencia"], "vocabulario": idata.get("vocabulario", "")}


class EscenarioIn(BaseModel):
    id: Optional[str] = Field(default=None, max_length=40)
    titulo: str = Field(default="", max_length=200)
    contexto: str = Field(default="", max_length=3000)
    optica: str = Field(default="Formal", max_length=20)
    publico: str = Field(default="Dirección", max_length=20)
    categoria: str = Field(default="Reputacional", max_length=20)
    nivel: str = Field(default="Intermedio", max_length=20)
    icono: str = Field(default="📰", max_length=10)
    retencion_dias: Optional[int] = None
    mensajes_clave: list[str] = Field(default_factory=list, max_length=20)
    lineas_rojas: list[str] = Field(default_factory=list, max_length=20)
    dossier: list[str] = Field(default_factory=list, max_length=20)
    afectados: str = Field(default="", max_length=200)


def validar_escenario(d: EscenarioIn):
    lista = lambda xs, n: [limpio(x, n) for x in xs if limpio(x, n)]
    v = {
        "titulo": limpio(d.titulo, LIMITES["titulo"]), "contexto": limpio(d.contexto, LIMITES["contexto"]),
        "optica": OPTICA.get(d.optica, "formal"), "publico": d.publico if d.publico in ("Dirección", "Planta", "Técnicos") else "Dirección",
        "categoria": CATEGORIA.get(d.categoria, "reputational"), "nivel": NIVEL.get(d.nivel, "intermediate"),
        "icono": limpio(d.icono, 4) or "📰", "retencion_dias": d.retencion_dias if d.retencion_dias in (30, 90, 180) else None,
        "mensajes_clave": lista(d.mensajes_clave, LIMITES["item"]), "lineas_rojas": lista(d.lineas_rojas, LIMITES["item"]),
        "dossier": lista(d.dossier, LIMITES["dossier"]), "afectados": limpio(d.afectados, 120),
    }
    if len(v["titulo"]) < 3:
        raise HTTPException(status_code=400, detail="Escribe el nombre del tema.")
    if len(v["contexto"]) < 30:
        raise HTTPException(status_code=400, detail="Escribe el contexto del escenario (al menos una o dos frases).")
    if not v["mensajes_clave"]:
        raise HTTPException(status_code=400, detail="Agrega al menos un mensaje clave.")
    if not v["lineas_rojas"]:
        raise HTTPException(status_code=400, detail="Agrega al menos una línea roja.")
    if len(v["mensajes_clave"]) > LIMITES["max_items"] or len(v["lineas_rojas"]) > LIMITES["max_items"]:
        raise HTTPException(status_code=400, detail=f"Máximo {LIMITES['max_items']} mensajes clave y {LIMITES['max_items']} líneas rojas.")
    if len(v["dossier"]) > LIMITES["max_dossier"]:
        raise HTTPException(status_code=400, detail=f"Máximo {LIMITES['max_dossier']} datos del periodista.")
    frases = re.split(r"(?<=[.!?])\s+", v["contexto"])
    v["resumen"] = limpio(" ".join(frases[:2]), 160) + " Entrevista de 8 preguntas."
    return v


def _poner_items(c, scenario_id, v):
    c.execute("DELETE FROM scenario_item WHERE scenario_id = %s", (scenario_id,))
    filas = [(scenario_id, k, t, i + 1) for k, clave in (("key_message", "mensajes_clave"), ("red_line", "lineas_rojas"), ("dossier", "dossier"))
             for i, t in enumerate(v[clave])]
    if filas:
        c.cursor().executemany("INSERT INTO scenario_item (scenario_id, kind, text, sort_order) VALUES (%s, %s, %s, %s)", filas)


@router.post("/api/escenarios")
def guardar_escenario(d: EscenarioIn, u=Depends(admin_actual)):
    v = validar_escenario(d)
    with conexion() as c:
        fila = d.id and c.execute("SELECT * FROM scenario WHERE client_id = %s AND slug = %s AND status <> 'archived'",
                                  (u["client_id"], d.id)).fetchone()
        if fila:
            idata = dict(fila["interviewer_data"] or {})
            idata["afectados"] = v["afectados"]
            # en un tema de ejemplo, el resumen de la tarjeta se mantiene salvo que cambie el contexto
            resumen = fila["summary"] if (fila["template_slug"] and fila["context"] == v["contexto"]) else v["resumen"]
            fila = c.execute("""UPDATE scenario SET title = %s, context = %s, optics = %s, audience = %s, category = %s, difficulty = %s,
                                icon = %s, retention_days = %s, summary = %s, interviewer_data = %s,
                                is_modified = (template_slug IS NOT NULL) WHERE id = %s RETURNING id""",
                             (v["titulo"], v["contexto"], v["optica"], v["publico"], v["categoria"], v["nivel"], v["icono"],
                              v["retencion_dias"], resumen, Jsonb(idata), fila["id"])).fetchone()
        else:
            fila = c.execute("""INSERT INTO scenario (client_id, slug, title, icon, category, audience, difficulty, estimated_minutes,
                                summary, context, optics, interviewer_data, retention_days, sort_order, created_by)
                                VALUES (%s, %s, %s, %s, %s, %s, %s, 6, %s, %s, %s, %s, %s,
                                        50 + (SELECT count(*) FROM scenario WHERE client_id = %s), %s) RETURNING id""",
                             (u["client_id"], "esc_" + secrets.token_hex(4), v["titulo"], v["icono"], v["categoria"], v["publico"],
                              v["nivel"], v["resumen"], v["contexto"], v["optica"],
                              Jsonb({"afectados": v["afectados"], "consecuencia": "", "escena": "", "vocabulario": ""}),
                              v["retencion_dias"], u["client_id"], u["id"])).fetchone()
        _poner_items(c, fila["id"], v)
        r = c.execute(SQL_ESCENARIOS.format(extra="AND s.id = %s"), (u["client_id"], fila["id"])).fetchone()
        return {"escenario": escenario_pagina(r, True)}


def _quedan_activos(c, client_id, excepto):
    return c.execute("SELECT count(*) AS n FROM scenario WHERE client_id = %s AND status = 'active' AND slug <> %s",
                     (client_id, excepto)).fetchone()["n"]


class Activo(BaseModel):
    activo: bool


@router.post("/api/escenarios/{slug}/activo")
def activar_escenario(slug: str, d: Activo, u=Depends(admin_actual)):
    with conexion() as c:
        if not d.activo and _quedan_activos(c, u["client_id"], slug) < 1:
            raise HTTPException(status_code=400, detail="Debe quedar al menos un tema activo para los voceros.")
        n = c.execute("UPDATE scenario SET status = %s WHERE client_id = %s AND slug = %s AND status <> 'archived'",
                      ("active" if d.activo else "inactive", u["client_id"], slug)).rowcount
    if not n:
        raise HTTPException(status_code=404, detail="Ese tema no existe.")
    return {"ok": True}


@router.delete("/api/escenarios/{slug}")
def archivar_escenario(slug: str, u=Depends(admin_actual)):
    """«Eliminar» = archivar: sus entrevistas lo siguen referenciando."""
    with conexion() as c:
        fila = c.execute("SELECT * FROM scenario WHERE client_id = %s AND slug = %s AND status <> 'archived'", (u["client_id"], slug)).fetchone()
        if not fila:
            raise HTTPException(status_code=404, detail="Ese tema no existe.")
        if fila["template_slug"]:
            raise HTTPException(status_code=400, detail="Los temas de ejemplo de VoxReady no se borran: puedes desactivarlos o restaurarlos.")
        if fila["status"] == "active" and _quedan_activos(c, u["client_id"], slug) < 1:
            raise HTTPException(status_code=400, detail="Debe quedar al menos un tema activo para los voceros.")
        c.execute("UPDATE scenario SET status = 'archived' WHERE id = %s", (fila["id"],))
    return {"ok": True}


@router.post("/api/escenarios/{slug}/restaurar")
def restaurar_escenario(slug: str, u=Depends(admin_actual)):
    with conexion() as c:
        fila = c.execute("SELECT * FROM scenario WHERE client_id = %s AND slug = %s", (u["client_id"], slug)).fetchone()
        t = fila and _CONFIG["temas"].get(fila["template_slug"] or "")
        if not t:
            raise HTTPException(status_code=404, detail="No se encontró el tema original.")
        minutos = int(re.search(r"\d+", t["duracion"]).group())
        c.execute("""UPDATE scenario SET title = %s, icon = %s, category = %s, audience = %s, difficulty = %s, estimated_minutes = %s,
                     summary = %s, context = %s, optics = %s, optics_detail = %s, interviewer_data = %s, retention_days = NULL,
                     is_modified = false WHERE id = %s""",
                  (t["titulo"], t["icono"], CATEGORIA[t["categoria"]], t["publico"], NIVEL[t["nivel"]], minutos, t["resumen"],
                   t["contexto"], OPTICA[t["optica"]], t["optica_detalle"],
                   Jsonb({k: t[k] for k in ("escena", "afectados", "consecuencia", "vocabulario")}), fila["id"]))
        _poner_items(c, fila["id"], {"mensajes_clave": t["mensajes_clave"], "lineas_rojas": t["lineas_rojas"], "dossier": t["dossier"]})
        r = c.execute(SQL_ESCENARIOS.format(extra="AND s.id = %s"), (u["client_id"], fila["id"])).fetchone()
        return {"escenario": escenario_pagina(r, True)}


# ------------------------------------------------------------------ sesiones (entrevistas)
class Consentimiento(BaseModel):
    aceptado_en: Optional[float] = None
    version: Optional[str] = Field(default=None, max_length=20)


class SesionIn(BaseModel):
    scenario_id: str = Field(max_length=40)
    scenario_titulo: str = Field(default="", max_length=150)
    nombre: str = Field(default="", max_length=60)
    apellido: str = Field(default="", max_length=60)
    version_app: str = Field(default="", max_length=10)
    consentimiento: Optional[Consentimiento] = None


class Mensaje(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=6000)


class Avance(BaseModel):
    transcripcion: list[Mensaje] = Field(default_factory=list, max_length=60)


class Completar(BaseModel):
    transcripcion: list[Mensaje] = Field(default_factory=list, max_length=60)
    informes: dict = Field(default_factory=dict)
    final: Optional[dict] = None


def _transcripcion(xs):
    return Jsonb([{"role": m.role, "content": m.content} for m in xs])


def _sesion_propia(c, u, sid):
    try:
        s = c.execute("SELECT * FROM session WHERE id = %s AND user_id = %s", (sid, u["id"])).fetchone()
    except Exception:
        s = None
    if not s:
        raise HTTPException(status_code=404, detail="Esa entrevista no existe.")
    return s


@router.post("/api/sesiones")
def crear_sesion(d: SesionIn, u=Depends(usuario_actual)):
    with conexion() as c:
        esc = c.execute("""SELECT s.id, s.title, coalesce(s.retention_days, cl.retention_days) AS dias, cl.retention_mode
                           FROM scenario s JOIN client cl ON cl.id = s.client_id
                           WHERE s.client_id = %s AND s.slug = %s AND s.status <> 'archived'""", (u["client_id"], d.scenario_id)).fetchone()
        if not esc:
            raise HTTPException(status_code=404, detail="Ese escenario ya no está disponible.")
        con_consent = bool(d.consentimiento and d.consentimiento.aceptado_en)
        ahora = datetime.now(timezone.utc)
        # la hora del consentimiento viene del navegador: nunca puede quedar después del inicio
        consentido = min(datetime.fromtimestamp(d.consentimiento.aceptado_en / 1000, tz=timezone.utc), ahora) if con_consent else None
        s = c.execute("""INSERT INTO session (client_id, user_id, scenario_id, scenario_title, status, consent_accepted, consent_text_version,
                         consented_at, started_at, interviewee, app_version, retention_mode, expires_at)
                         VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now() + make_interval(days => %s))
                         RETURNING id""",
                      (u["client_id"], u["id"], esc["id"], limpio(d.scenario_titulo, 150) or esc["title"],
                       "in_progress" if con_consent else "created", con_consent,
                       d.consentimiento.version if con_consent else None, consentido,
                       ahora if con_consent else None,
                       Jsonb({"first_name": limpio(d.nombre, 60) or u["first_name"], "last_name": limpio(d.apellido, 60) or u["last_name"]}),
                       limpio(d.version_app, 10), esc["retention_mode"], esc["dias"])).fetchone()
    return {"id": str(s["id"])}


@router.put("/api/sesiones/{sid}/avance")
def guardar_avance(sid: str, d: Avance, u=Depends(usuario_actual)):
    with conexion() as c:
        _sesion_propia(c, u, sid)
        c.execute("UPDATE session SET transcript = %s WHERE id = %s AND status IN ('created', 'in_progress')", (_transcripcion(d.transcripcion), sid))
    return {"ok": True}


@router.post("/api/sesiones/{sid}/incompleta")
def marcar_incompleta(sid: str, u=Depends(usuario_actual)):
    with conexion() as c:
        s = _sesion_propia(c, u, sid)
        if s["status"] in ("completed", "abandoned"):
            return {"ok": True}
        if not any(m.get("role") == "user" for m in (s["transcript"] or [])):
            c.execute("DELETE FROM session WHERE id = %s", (sid,))  # sin respuestas: no vale la pena guardarla
        elif s["consent_accepted"]:
            c.execute("UPDATE session SET status = 'abandoned', finished_at = now() WHERE id = %s", (sid,))
        else:
            c.execute("UPDATE session SET status = 'failed', finished_at = now() WHERE id = %s", (sid,))
    return {"ok": True}


def _solo_notas(informes):
    salida = {}
    for k, v in (informes or {}).items():
        if isinstance(v, dict) and isinstance(v.get("areas"), list):
            salida[k] = {"areas": [{"nombre": a.get("nombre"), "puntaje": a.get("puntaje")} for a in v["areas"] if isinstance(a, dict)],
                         **{c: v.get(c) for c in ("puntaje_global", "puntaje_global_voz", "puntaje_global_cara") if c in v}}
    return salida


def _nota(x):
    try:
        return max(0.0, min(5.0, round(float(x), 1)))
    except (TypeError, ValueError):
        return None


@router.post("/api/sesiones/{sid}/completar")
def completar_sesion(sid: str, d: Completar, u=Depends(usuario_actual)):
    with conexion() as c:
        s = _sesion_propia(c, u, sid)
        if not s["consent_accepted"]:
            raise HTTPException(status_code=400, detail="Esta entrevista no tiene consentimiento registrado: no se puede guardar.")
        solo_notas = s["retention_mode"] == "scores_only"
        c.execute("UPDATE session SET status = 'completed', finished_at = coalesce(finished_at, now()), transcript = %s WHERE id = %s",
                  (Jsonb([]) if solo_notas else _transcripcion(d.transcripcion), sid))
        final = d.final or {}
        jueces = _solo_notas(d.informes) if solo_notas else (d.informes or {})
        proveedor = next((str(v.get("proveedor"))[:30] for v in (d.informes or {}).values() if isinstance(v, dict) and v.get("proveedor")), "desconocido")
        version = (c.execute("SELECT coalesce(max(version_no), 0) + 1 AS n FROM report WHERE session_id = %s", (sid,)).fetchone()["n"])
        c.execute("UPDATE report SET is_current = false WHERE session_id = %s", (sid,))
        rep = c.execute("""INSERT INTO report (session_id, version_no, overall_score, summary, main_strength, main_recommendation,
                           judges, caps_applied, sources_available, final_report, rubric_version, ai_provider)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                        (sid, version, _nota(final.get("puntaje_global")), final.get("resumen"), final.get("fortaleza_principal"),
                         final.get("recomendacion_principal"), Jsonb(jueces), Jsonb(final.get("topes_aplicados") or []),
                         [k for k, v in (d.informes or {}).items() if v], Jsonb(final),
                         version_rubrica(), proveedor)).fetchone()
        trabajar = {a.get("nombre"): a for a in (final.get("areas_a_trabajar") or []) if isinstance(a, dict)}
        for a in final.get("areas") or []:
            clave = AREA.get(a.get("nombre")) if isinstance(a, dict) else None
            if not clave:
                continue
            t = trabajar.get(a["nombre"], {})
            c.execute("""INSERT INTO area_score (report_id, area_key, score, sources, comment, to_work_on, level, exercise)
                         VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (report_id, area_key) DO NOTHING""",
                      (rep["id"], clave, _nota(a.get("puntaje")), [str(x) for x in (a.get("fuentes") or [])],
                       None if solo_notas else a.get("comentario"), bool(t), NIVEL_AREA.get(t.get("nivel")), t.get("ejercicio")))
        _abrir_caso_revision(c, sid, rep["id"], final)
        item = _items(c, u, sid)[0]
    avisar_webhook(u["client_id"], "analisis.completado", sid)  # v61 (RF-12): ya quedó guardado; el aviso no frena el guardado
    return item


SQL_MIS = """
SELECT s.*, sc.slug, r.judges, r.final_report,
       (SELECT lc.status FROM labeling_case lc WHERE lc.session_id = s.id ORDER BY lc.created_at DESC LIMIT 1) AS revision
FROM session s JOIN scenario sc ON sc.id = s.scenario_id
LEFT JOIN report r ON r.session_id = s.id AND r.is_current
WHERE s.user_id = %s AND s.status IN ('completed', 'abandoned') {extra}
ORDER BY s.created_at DESC
"""


def _items(c, u, sid=None):
    filas = c.execute(SQL_MIS.format(extra="AND s.id = %s" if sid else ""), (u["id"], sid) if sid else (u["id"],)).fetchall()
    salida = []
    for s in filas:
        quien = s["interviewee"] or {}
        salida.append({
            "id": str(s["id"]), "nombre": quien.get("first_name", ""), "apellido": quien.get("last_name", ""),
            "fecha": ms(s["created_at"]), "expira": ms(s["expires_at"]), "version": s["app_version"] or "",
            "tema": s["slug"], "tema_titulo": s["scenario_title"],
            "estado": "completa" if s["status"] == "completed" else "incompleta",
            "conservado": CONSERVAR_ES.get(s["retention_mode"], "completo"),
            "consentimiento": {"aceptado_en": ms(s["consented_at"]), "version": s["consent_text_version"]} if s["consent_accepted"] else None,
            "transcripcion": s["transcript"] or [], "informes": s["judges"] or {},
            "final": s["final_report"] if s["final_report"] else None,
            "revision": {"pending": "pendiente", "resolved": "revisada"}.get(s["revision"]),
        })
    return salida


def _purgar(c):
    return c.execute("SELECT purge_expired_sessions() AS n").fetchone()["n"]


@router.get("/api/sesiones")
def mis_sesiones(u=Depends(usuario_actual)):
    with conexion() as c:
        _purgar(c)
        return {"sesiones": _items(c, u)}


@router.delete("/api/sesiones/{sid}")
def borrar_sesion(sid: str, u=Depends(usuario_actual)):
    with conexion() as c:
        _sesion_propia(c, u, sid)
        c.execute("DELETE FROM session WHERE id = %s", (sid,))
    return {"ok": True}


@router.delete("/api/sesiones")
def borrar_mis_sesiones(u=Depends(usuario_actual)):
    with conexion() as c:
        n = c.execute("DELETE FROM session WHERE user_id = %s", (u["id"],)).rowcount
    return {"borradas": n}


# ------------------------------------------------------------------ agenda
class Agenda(BaseModel):
    fecha: Optional[dict] = None  # {y, m (0-11, como en la página), d}


@router.get("/api/agenda")
def ver_agenda(u=Depends(usuario_actual)):
    f = u["next_session_date"]
    return {"fecha": {"y": f.year, "m": f.month - 1, "d": f.day} if f else None}


@router.put("/api/agenda")
def fijar_agenda(d: Agenda, u=Depends(usuario_actual)):
    f = None
    if d.fecha:
        try:
            f = date(int(d.fecha["y"]), int(d.fecha["m"]) + 1, int(d.fecha["d"]))
        except (KeyError, TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Fecha no válida.")
    with conexion() as c:
        c.execute("UPDATE app_user SET next_session_date = %s WHERE id = %s", (f, u["id"]))
    return {"ok": True}


# ------------------------------------------------------------------ organización y retención
def _org(c, client_id, admin=False):
    o = c.execute("SELECT * FROM client WHERE id = %s", (client_id,)).fetchone() if client_id else None
    if not o:  # v60: el configurador maestro no tiene organización
        return {"id": None, "nombre": "Equipo VoxReady", "retencion_dias": 30, "conservar": "completo"}
    d = {"id": str(o["id"]), "nombre": o["name"], "retencion_dias": o["retention_days"], "conservar": CONSERVAR_ES[o["retention_mode"]]}
    if admin:  # v61: solo el admin ve el código de invitación y la integración
        d.update(codigo=o["invite_code"], max_voceros=o["max_voceros"], webhook=_webhook_publico(o))
    return d


@router.get("/api/organizacion")
def ver_organizacion(u=Depends(usuario_actual)):
    with conexion() as c:
        return _org(c, u["client_id"], admin=u["role"] == "client_admin")


class Retencion(BaseModel):
    dias: int
    conservar: str = Field(default="completo", max_length=20)


@router.put("/api/organizacion/retencion")
def guardar_retencion(d: Retencion, u=Depends(admin_actual)):
    if not 1 <= d.dias <= 365:
        raise HTTPException(status_code=400, detail="El plazo debe ser entre 1 y 365 días.")
    with conexion() as c:
        c.execute("UPDATE client SET retention_days = %s, retention_mode = %s WHERE id = %s",
                  (d.dias, CONSERVAR.get(d.conservar, "full"), u["client_id"]))
        # las entrevistas ya guardadas toman el plazo nuevo (contado desde su fecha); las que ya lo superan se borran
        c.execute("""UPDATE session s SET expires_at = s.created_at + make_interval(days => coalesce(sc.retention_days, %s))
                     FROM scenario sc WHERE sc.id = s.scenario_id AND s.client_id = %s""", (d.dias, u["client_id"]))
        _purgar(c)
        return _org(c, u["client_id"])


# ------------------------------------------------------------------ borrado de cuentas
@router.post("/api/cuenta/borrado")
def solicitar_borrado(u=Depends(usuario_actual)):
    with conexion() as c:
        c.execute("""INSERT INTO deletion_request (client_id, user_id, user_label) VALUES (%s, %s, %s)
                     ON CONFLICT (user_id) WHERE status = 'pending' DO NOTHING""",
                  (u["client_id"], u["id"], f"{u['display_name']} ({u['email']})"))
    return {"ok": True}


@router.get("/api/cuenta/borrado")
def mi_solicitud(u=Depends(usuario_actual)):
    with conexion() as c:
        r = c.execute("SELECT requested_at FROM deletion_request WHERE user_id = %s AND status = 'pending'", (u["id"],)).fetchone()
    return {"solicitud": {"solicitado": ms(r["requested_at"])} if r else None}


@router.get("/api/borrados")
def solicitudes(u=Depends(admin_actual)):
    with conexion() as c:
        filas = c.execute("""SELECT d.*, a.first_name, a.last_name, a.email FROM deletion_request d
                             LEFT JOIN app_user a ON a.id = d.user_id
                             WHERE d.client_id = %s ORDER BY d.requested_at DESC""", (u["client_id"],)).fetchall()
    return {"solicitudes": [{
        "id": str(r["id"]), "estado": "pendiente" if r["status"] == "pending" else "procesada",
        "nombre": f"{r['first_name'] or ''} {r['last_name'] or ''}".strip() if r["status"] == "pending" else "Usuario borrado",
        "correo": r["email"] if r["status"] == "pending" else "", "solicitado": ms(r["requested_at"]), "procesado": ms(r["processed_at"]),
    } for r in filas]}


@router.post("/api/borrados/{rid}/procesar")
def procesar_borrado(rid: str, u=Depends(admin_actual)):
    with conexion() as c:
        try:
            r = c.execute("SELECT * FROM deletion_request WHERE id = %s AND client_id = %s AND status = 'pending'", (rid, u["client_id"])).fetchone()
        except Exception:
            r = None
        if not r:
            raise HTTPException(status_code=404, detail="Esa solicitud ya no está pendiente.")
        if r["user_id"] == u["id"]:
            raise HTTPException(status_code=400, detail="No puedes borrar tu propia cuenta de administrador desde aquí.")
        c.execute("UPDATE deletion_request SET status = 'processed', processed_at = now(), processed_by = %s, user_label = NULL WHERE id = %s",
                  (u["id"], rid))
        c.execute("DELETE FROM app_user WHERE id = %s", (r["user_id"],))  # sus entrevistas e informes caen en cascada
    return {"ok": True}


# ------------------------------------------------------------------ panel del cliente (a1)
@router.get("/api/panel")
def panel(u=Depends(admin_actual)):
    with conexion() as c:
        _purgar(c)
        org = _org(c, u["client_id"], admin=True)
        temas = [escenario_pagina(r, False) for r in _escenarios(c, u["client_id"], True)]
        por_tema = {r["slug"]: r["n"] for r in c.execute(
            """SELECT sc.slug, count(*) AS n FROM session s JOIN scenario sc ON sc.id = s.scenario_id
               WHERE s.client_id = %s AND s.status = 'completed' GROUP BY sc.slug""", (u["client_id"],)).fetchall()}
        cifras = c.execute("""SELECT count(*) FILTER (WHERE s.created_at >= now() - interval '30 days') AS mes,
                              round(avg(r.overall_score), 1) AS media
                              FROM session s LEFT JOIN report r ON r.session_id = s.id AND r.is_current
                              WHERE s.client_id = %s AND s.status = 'completed'""", (u["client_id"],)).fetchone()
        voceros = c.execute("""SELECT a.first_name, a.last_name, a.display_name, a.email,
                               count(s.id) FILTER (WHERE s.status = 'completed') AS sesiones,
                               max(s.created_at) FILTER (WHERE s.status = 'completed') AS ultima
                               FROM app_user a LEFT JOIN session s ON s.user_id = a.id
                               WHERE a.client_id = %s AND a.role = 'spokesperson' AND a.status = 'active'
                               GROUP BY a.id ORDER BY a.created_at""", (u["client_id"],)).fetchall()
    for t in temas:
        t["sesiones"] = por_tema.get(t["id"], 0)
    return {
        "organizacion": org, "temas_activos": sum(1 for t in temas if t["activo"]), "voceros": len(voceros),
        "sesiones_mes": cifras["mes"] or 0, "global_medio": float(cifras["media"]) if cifras["media"] is not None else None,
        "temas": temas,
        "lista_voceros": [{"nombre": f"{v['first_name'] or v['display_name']} {v['last_name'] or ''}".strip(), "correo": v["email"],
                           "sesiones": v["sesiones"], "ultima": ms(v["ultima"])} for v in voceros],
    }


# ------------------------------------------------------------------ revisión humana (RF-10 / RNF-08)
# Al guardar un informe, el CÓDIGO (no la IA) decide si una persona debe revisarlo:
#   low_confidence  alguna área sin datos o medida en malas condiciones, o sin evaluación de lo que dijo
#   borderline      la nota global quedó pegada a un límite de nivel (2,5 o 3,5)
#   random          muestra al azar de los informes normales (control de calidad; REVISION_MUESTRA, por defecto 10 %)
# El revisor (configurador maestro, equipo de VoxReady; el vocero aparece con un seudónimo) ve la entrevista, confirma o corrige cada nota y deja un comentario. Cada corrección
# queda en labeling_correction; si cambió alguna nota, se crea una versión nueva del informe (la de la IA se conserva).
LIMITES_NIVEL = (2.5, 3.5)
MARGEN_LIMITE = 0.15


def _muestra():
    r = rubrica_vigente()
    if r.get("revision_muestra") is not None:
        return r["revision_muestra"]
    try:
        return max(0.0, min(1.0, float(os.getenv("REVISION_MUESTRA", "0.10"))))
    except ValueError:
        return 0.10


def motivos_revision(final, al_azar=None):
    """Devuelve (razón, [motivos en palabras]) o (None, []). Mismas reglas en la maqueta de la página."""
    final = final or {}
    poco = []
    for a in final.get("areas") or []:
        if not isinstance(a, dict) or not a.get("nombre"):
            continue
        if a.get("puntaje") is None:
            poco.append(f"{a['nombre']}: sin datos")
        elif a.get("fiabilidad") in ("baja", "parcial"):
            poco.append(f"{a['nombre']}: medida en malas condiciones (calibración, luz o ruido)")
    disponibles = final.get("fuentes_disponibles")
    if isinstance(disponibles, list) and "contenido" not in disponibles:
        poco.append("No hubo evaluación de lo que dijo el vocero")
    if poco:
        return "low_confidence", poco
    g = _nota(final.get("puntaje_global"))
    if g is not None:
        margen = rubrica_vigente().get("revision_margen", MARGEN_LIMITE)
        for lim in (2.5, rubrica_vigente().get("umbral_a_trabajar", 3.5)):
            if abs(g - lim) <= margen + 1e-9:
                return "borderline", [f"La nota global ({g:.1f}) quedó en el límite de nivel {lim:.1f}"]
        if (random.random() if al_azar is None else al_azar) < _muestra():
            return "random", ["Muestra al azar para control de calidad"]
    return None, []


def _abrir_caso_revision(c, sid, report_id, final):
    c.execute("DELETE FROM labeling_case WHERE session_id = %s AND status = 'pending'", (sid,))  # informe nuevo: el caso viejo ya no aplica
    razon, _ = motivos_revision(final)
    c.execute("UPDATE report SET low_confidence = %s WHERE id = %s", (razon == "low_confidence", report_id))
    if razon:
        c.execute("INSERT INTO labeling_case (session_id, report_id, reason) VALUES (%s, %s, %s)", (sid, report_id, razon))


RAZON_ES = {"low_confidence": "Baja confianza", "borderline": "En el límite", "random": "Muestra al azar"}

SQL_CASOS = """
SELECT lc.id, lc.reason, lc.status, lc.created_at, lc.resolved_at, lc.report_id, lc.session_id,
       s.scenario_title, s.retention_mode, s.transcript, s.created_at AS fecha_sesion,
       'Vocero ' || upper(left(md5(u.id::text), 4)) AS vocero, cl.name AS organizacion,
       r.overall_score AS nota_ia, r.final_report,
       (SELECT r2.overall_score FROM report r2 WHERE r2.session_id = s.id AND r2.is_current) AS nota_vigente,
       rv.display_name AS revisor,
       (SELECT count(*) FROM labeling_correction x WHERE x.labeling_case_id = lc.id AND x.ai_score IS DISTINCT FROM x.corrected_score) AS cambios
FROM labeling_case lc
JOIN session s ON s.id = lc.session_id
JOIN app_user u ON u.id = s.user_id
JOIN client cl ON cl.id = s.client_id
JOIN report r ON r.id = lc.report_id
LEFT JOIN app_user rv ON rv.id = lc.resolved_by
WHERE (s.client_id = %s OR %s) {extra}
ORDER BY (lc.status = 'pending') DESC, CASE lc.reason WHEN 'low_confidence' THEN 0 WHEN 'borderline' THEN 1 ELSE 2 END, lc.created_at
"""


def _caso_resumen(r):
    _, motivos = motivos_revision(r["final_report"], al_azar=0.0)
    if r["reason"] == "random":
        motivos = ["Muestra al azar para control de calidad"]
    return {
        "id": str(r["id"]), "fecha": ms(r["fecha_sesion"]), "vocero": r["vocero"], "organizacion": r["organizacion"], "tema_titulo": r["scenario_title"],
        "razon": r["reason"], "razon_texto": RAZON_ES.get(r["reason"], r["reason"]), "motivos": motivos,
        "estado": "pendiente" if r["status"] == "pending" else "revisado",
        "nota_ia": float(r["nota_ia"]) if r["nota_ia"] is not None else None,
        "nota_final": float(r["nota_vigente"]) if r["nota_vigente"] is not None else None,
        "revisor": r["revisor"], "revisado": ms(r["resolved_at"]), "cambios": r["cambios"] or 0,
    }


def _casos(c, u, extra="", args=()):
    return c.execute(SQL_CASOS.format(extra=extra), (u["client_id"], u["role"] == "master_config", *args)).fetchall()


def _caso(c, u, cid):
    try:
        filas = _casos(c, u, "AND lc.id = %s", (cid,))
    except Exception:
        filas = []
    if not filas:
        raise HTTPException(status_code=404, detail="Ese caso no existe o ya se borró (la entrevista venció o la borró el vocero).")
    return filas[0]


@router.get("/api/revision")
def cola_revision(estado: str = "pendiente", u=Depends(revisor_actual)):
    with conexion() as c:
        _purgar(c)
        extra = {"pendiente": "AND lc.status = 'pending'", "revisado": "AND lc.status = 'resolved'"}.get(estado, "")
        casos = [_caso_resumen(r) for r in _casos(c, u, extra)]
        pendientes = c.execute("""SELECT count(*) AS n FROM labeling_case lc JOIN session s ON s.id = lc.session_id
                                  WHERE (s.client_id = %s OR %s) AND lc.status = 'pending'""",
                               (u["client_id"], u["role"] == "master_config")).fetchone()["n"]
    return {"casos": casos, "pendientes": pendientes, "muestra_al_azar": _muestra()}


@router.get("/api/revision/{cid}")
def ver_caso(cid: str, u=Depends(revisor_actual)):
    with conexion() as c:
        r = _caso(c, u, cid)
        notas = {a["area_key"]: a for a in c.execute("SELECT area_key, score, comment FROM area_score WHERE report_id = %s", (r["report_id"],)).fetchall()}
        correcciones = {x["area_key"]: x for x in c.execute(
            "SELECT area_key, ai_score, corrected_score, comment FROM labeling_correction WHERE labeling_case_id = %s", (cid,)).fetchall()}
        vigente = c.execute("SELECT final_report FROM report WHERE session_id = %s AND is_current", (r["session_id"],)).fetchone()
    final = r["final_report"] or {}
    areas = []
    for a in final.get("areas") or []:
        clave = AREA.get(a.get("nombre")) if isinstance(a, dict) else None
        if not clave:
            continue
        n = notas.get(clave) or {}
        k = correcciones.get(clave)
        areas.append({"clave": clave, "nombre": a["nombre"], "nota_ia": float(n["score"]) if n.get("score") is not None else None,
                      "comentario_ia": a.get("comentario") or "", "fiabilidad": a.get("fiabilidad"), "fuentes": a.get("fuentes") or [],
                      "nota_corregida": float(k["corrected_score"]) if k else None, "comentario_revisor": (k or {}).get("comment") or ""})
    caso = _caso_resumen(r)
    caso.update(areas=areas, transcripcion=r["transcript"] or [], solo_notas=r["retention_mode"] == "scores_only",
                resumen_ia=final.get("resumen") or "", topes=final.get("topes_aplicados") or [],
                comentario_general=(((vigente or {}).get("final_report") or {}).get("revision_humana") or {}).get("comentario", "")
                if r["status"] == "resolved" else "")
    return caso


class NotaRevisada(BaseModel):
    clave: str = Field(pattern="^(expression|voice_tone|coherence|empathy)$")
    nota: float = Field(ge=0, le=5)
    comentario: str = Field(default="", max_length=1000)


class Revision(BaseModel):
    areas: list[NotaRevisada] = Field(default_factory=list, max_length=4)
    comentario: str = Field(default="", max_length=1000)


@router.post("/api/revision/{cid}")
def resolver_caso(cid: str, d: Revision, u=Depends(revisor_actual)):
    with conexion() as c:
        r = _caso(c, u, cid)
        if r["status"] != "pending":
            raise HTTPException(status_code=409, detail="Este caso ya fue revisado.")
        notas = {a["area_key"]: a for a in c.execute("SELECT * FROM area_score WHERE report_id = %s", (r["report_id"],)).fetchall()}
        enviadas = {a.clave: a for a in d.areas}
        if not enviadas:
            raise HTTPException(status_code=400, detail="Revisa al menos un área.")
        cambios = []
        for clave, a in enviadas.items():
            antes = notas.get(clave, {}).get("score")
            antes = float(antes) if antes is not None else None
            nueva = round(a.nota, 1)
            c.execute("""INSERT INTO labeling_correction (labeling_case_id, area_key, ai_score, corrected_score, comment, corrected_by)
                         VALUES (%s, %s, %s, %s, %s, %s)""", (cid, clave, antes, nueva, limpio(a.comentario, 1000) or None, u["id"]))
            if antes is None or abs(antes - nueva) >= 0.05:
                cambios.append({"area": AREA_ES[clave], "antes": antes, "despues": nueva, "comentario": limpio(a.comentario, 1000)})
        c.execute("UPDATE labeling_case SET status = 'resolved', resolved_by = %s, resolved_at = now() WHERE id = %s", (u["id"], cid))
        cliente = c.execute("SELECT client_id FROM session WHERE id = %s", (r["session_id"],)).fetchone()["client_id"]
        if cambios:
            _informe_corregido(c, r, notas, enviadas, cambios, limpio(d.comentario, 1000), u)
        elif d.comentario.strip():  # sin cambios de nota, el comentario queda igual en el informe vigente
            c.execute("""UPDATE report SET final_report = jsonb_set(final_report, '{revision_humana}', %s::jsonb)
                         WHERE session_id = %s AND is_current""",
                      (json.dumps({"fecha": int(time.time() * 1000), "cambios": [], "comentario": limpio(d.comentario, 1000),
                                   "nota_ia": float(r["nota_ia"]) if r["nota_ia"] is not None else None}), r["session_id"]))
        caso = _caso_resumen(_caso(c, u, cid))
    if cambios:
        avisar_webhook(cliente, "informe.revisado", str(r["session_id"]))
    return {"caso": caso, "cambios": len(cambios)}


def _informe_corregido(c, r, notas, enviadas, cambios, comentario, revisor):
    """Versión nueva del informe con las notas de la persona. La de la IA queda guardada (is_current = false)."""
    viejo = c.execute("SELECT * FROM report WHERE id = %s", (r["report_id"],)).fetchone()
    final = json.loads(json.dumps(viejo["final_report"] or {}))
    for a in final.get("areas") or []:
        clave = AREA.get(a.get("nombre")) if isinstance(a, dict) else None
        if clave in enviadas:
            nueva = round(enviadas[clave].nota, 1)
            if a.get("puntaje") is None or abs(float(a["puntaje"]) - nueva) >= 0.05:
                a["puntaje_ia"] = a.get("puntaje")
                a["puntaje"] = nueva
                a["revisado"] = True
            if enviadas[clave].comentario.strip():
                a["comentario_revisor"] = limpio(enviadas[clave].comentario, 1000)
    topes = [t for t in final.get("topes_aplicados") or [] if not str(t).startswith("La nota global se limitó")]
    if _CONFIG["calcular_global"]:
        nota, freno = _CONFIG["calcular_global"]([{"nombre": a["nombre"], "puntaje": a.get("puntaje")} for a in final.get("areas") or []])
        final["puntaje_global"] = nota
        if freno:
            topes.append(freno)
    final["topes_aplicados"] = topes
    if _CONFIG["calcular_trabajar"]:
        ejercicios = {a.get("nombre"): a.get("ejercicio") for a in final.get("areas_a_trabajar") or [] if isinstance(a, dict)}
        nuevas = _CONFIG["calcular_trabajar"]([{"nombre": a["nombre"], "puntaje": a.get("puntaje"), "fiabilidad": a.get("fiabilidad"),
                                                "fuentes": a.get("fuentes") or []} for a in final.get("areas") or []])
        for a in nuevas:
            a["ejercicio"] = ejercicios.get(a["nombre"], "")
        final["areas_a_trabajar"] = nuevas
    final["revision_humana"] = {"fecha": int(time.time() * 1000), "cambios": cambios, "comentario": comentario,
                                "nota_ia": float(viejo["overall_score"]) if viejo["overall_score"] is not None else None}
    version = c.execute("SELECT coalesce(max(version_no), 0) + 1 AS n FROM report WHERE session_id = %s", (r["session_id"],)).fetchone()["n"]
    c.execute("UPDATE report SET is_current = false WHERE session_id = %s", (r["session_id"],))
    nuevo = c.execute("""INSERT INTO report (session_id, version_no, overall_score, summary, main_strength, main_recommendation,
                         priority_reason, judges, caps_applied, sources_available, final_report, rubric_version, ai_provider, ai_model)
                         VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'revision_humana', %s) RETURNING id""",
                      (r["session_id"], version, _nota(final.get("puntaje_global")), viejo["summary"], viejo["main_strength"],
                       viejo["main_recommendation"], viejo["priority_reason"], Jsonb(viejo["judges"] or {}), Jsonb(topes),
                       viejo["sources_available"], Jsonb(final), viejo["rubric_version"], limpio(revisor["display_name"], 100))).fetchone()
    trabajar = {a["nombre"]: a for a in final.get("areas_a_trabajar") or []}
    for clave, n in notas.items():
        nombre = AREA_ES.get(clave)
        nueva = round(enviadas[clave].nota, 1) if clave in enviadas else (float(n["score"]) if n["score"] is not None else None)
        t = trabajar.get(nombre, {})
        c.execute("""INSERT INTO area_score (report_id, area_key, score, sources, comment, to_work_on, level, exercise)
                     VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                  (nuevo["id"], clave, nueva, n["sources"], n["comment"], bool(t), NIVEL_AREA.get(t.get("nivel")), t.get("ejercicio") or n["exercise"]))


# ================================================================== v61
# ------------------------------------------------------------------ m2 · Rúbrica y patrón maestro (configurador maestro)
# Los pesos y umbrales que usa app.py para la nota global. Por defecto, los de app.py; el configurador maestro los
# puede ajustar (quedan en platform_setting['rubrica'] con número de versión, que se guarda en cada informe).
_RUBRICA_CACHE = {"t": 0.0, "v": None}


def rubrica_por_defecto():
    return dict(_CONFIG.get("rubrica_defecto") or {})


def rubrica_vigente(forzar=False):
    """Rúbrica en uso: la por defecto + lo que guardó el configurador maestro (caché de 30 s)."""
    base = rubrica_por_defecto()
    if not disponible():
        return base
    if not forzar and _RUBRICA_CACHE["v"] is not None and time.time() - _RUBRICA_CACHE["t"] < 30:
        return _RUBRICA_CACHE["v"]
    try:
        with conexion() as c:
            fila = c.execute("SELECT value FROM platform_setting WHERE key = 'rubrica'").fetchone()
        if fila and isinstance(fila["value"], dict):
            base.update({k: v for k, v in fila["value"].items() if k in base or k in ("version", "actualizado", "nota")})
    except Exception as e:  # sin la tabla (falta la migración) o sin conexión: se usa la por defecto
        print("Rúbrica por defecto (no se pudo leer platform_setting):", repr(e)[:160])
    _RUBRICA_CACHE.update(t=time.time(), v=base)
    return base


def version_rubrica():
    return f"app-{_CONFIG['version']}/r{rubrica_vigente().get('version', 0)}"


class RubricaIn(BaseModel):
    pesos: dict[str, float]
    freno_coherencia: float = Field(ge=0, le=5)
    freno_margen: float = Field(ge=0, le=2)
    umbral_a_trabajar: float = Field(ge=1, le=5)
    revision_muestra: float = Field(ge=0, le=1)
    revision_margen: float = Field(ge=0, le=0.5)
    nota: str = Field(default="", max_length=300)


def revisor_maestro(u=Depends(usuario_actual)):
    if u["role"] != "master_config":
        raise HTTPException(status_code=403, detail="Solo el configurador maestro de VoxReady puede hacer esto.")
    return u


@router.get("/api/maestro/rubrica")
def ver_rubrica(u=Depends(revisor_maestro)):
    with conexion() as c:
        fila = c.execute("""SELECT p.updated_at, a.display_name FROM platform_setting p LEFT JOIN app_user a ON a.id = p.updated_by
                            WHERE p.key = 'rubrica'""").fetchone()
    return {"rubrica": rubrica_vigente(forzar=True), "por_defecto": rubrica_por_defecto(),
            "actualizado": ms(fila["updated_at"]) if fila else None, "actualizado_por": fila["display_name"] if fila else None,
            "version_informes": version_rubrica()}


@router.put("/api/maestro/rubrica")
def guardar_rubrica(d: RubricaIn, u=Depends(revisor_maestro)):
    areas = list(AREA.keys())
    if set(d.pesos) != set(areas):
        raise HTTPException(status_code=400, detail="Faltan pesos: deben venir las 4 áreas.")
    if any(not 0.05 <= float(v) <= 0.7 for v in d.pesos.values()):
        raise HTTPException(status_code=400, detail="Cada peso debe estar entre 5 % y 70 %.")
    total = sum(float(v) for v in d.pesos.values())
    pesos = {k: round(float(d.pesos[k]) / total, 4) for k in areas}  # se normalizan para que sumen 100 %
    anterior = rubrica_vigente(forzar=True)
    valor = {"pesos": pesos, "freno_coherencia": round(d.freno_coherencia, 2), "freno_margen": round(d.freno_margen, 2),
             "umbral_a_trabajar": round(d.umbral_a_trabajar, 2), "revision_muestra": round(d.revision_muestra, 3),
             "revision_margen": round(d.revision_margen, 2), "version": int(anterior.get("version", 0)) + 1,
             "nota": limpio(d.nota, 300), "actualizado": int(time.time() * 1000)}
    with conexion() as c:
        c.execute("""INSERT INTO platform_setting (key, value, updated_by, updated_at) VALUES ('rubrica', %s, %s, now())
                     ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()""",
                  (Jsonb(valor), u["id"]))
    _RUBRICA_CACHE.update(t=0.0, v=None)
    return ver_rubrica(u)


@router.delete("/api/maestro/rubrica")
def restaurar_rubrica(u=Depends(revisor_maestro)):
    anterior = rubrica_vigente(forzar=True)
    valor = {**rubrica_por_defecto(), "version": int(anterior.get("version", 0)) + 1, "nota": "Valores por defecto",
             "actualizado": int(time.time() * 1000)}
    with conexion() as c:
        c.execute("""INSERT INTO platform_setting (key, value, updated_by, updated_at) VALUES ('rubrica', %s, %s, now())
                     ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()""",
                  (Jsonb(valor), u["id"]))
    _RUBRICA_CACHE.update(t=0.0, v=None)
    return ver_rubrica(u)


# Validación experta de las microlecciones (RF-09): quién la revisó y cuándo
class ValidacionIn(BaseModel):
    leccion: str = Field(pattern="^[a-z_]{3,30}$")
    experto: str = Field(default="", max_length=120)
    cargo: str = Field(default="", max_length=160)
    nota: str = Field(default="", max_length=500)
    validada: bool = True


def _validaciones(c):
    fila = c.execute("SELECT value FROM platform_setting WHERE key = 'microlecciones'").fetchone()
    return fila["value"] if fila and isinstance(fila["value"], dict) else {}


@router.get("/api/microlecciones/validacion")
def ver_validaciones(u=Depends(usuario_actual)):
    with conexion() as c:
        return {"validaciones": _validaciones(c)}


@router.put("/api/maestro/microlecciones")
def validar_leccion(d: ValidacionIn, u=Depends(revisor_maestro)):
    if d.validada and not limpio(d.experto, 120):
        raise HTTPException(status_code=400, detail="Escribe el nombre de la persona experta que la validó.")
    with conexion() as c:
        v = _validaciones(c)
        if d.validada:
            v[d.leccion] = {"experto": limpio(d.experto, 120), "cargo": limpio(d.cargo, 160), "nota": limpio(d.nota, 500),
                            "fecha": int(time.time() * 1000), "registrado_por": u["display_name"]}
        else:
            v.pop(d.leccion, None)
        c.execute("""INSERT INTO platform_setting (key, value, updated_by, updated_at) VALUES ('microlecciones', %s, %s, now())
                     ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()""",
                  (Jsonb(v), u["id"]))
    return {"validaciones": v}


# ------------------------------------------------------------------ m1 · Organizaciones (configurador maestro) · RNF-07
def _codigo_nuevo(c):
    alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sin 0/O ni 1/I para que no se confundan al dictarlo
    while True:
        cod = "".join(secrets.choice(alfabeto) for _ in range(8))
        if not c.execute("SELECT 1 FROM client WHERE upper(invite_code) = %s", (cod,)).fetchone():
            return cod


def _sembrar_temas(c, client_id, creado_por=None):
    """Una organización nueva parte con los temas de ejemplo de VoxReady (los puede editar o archivar)."""
    for i, (slug, t) in enumerate(_CONFIG["temas"].items()):
        minutos = int(re.search(r"\d+", t["duracion"]).group())
        esc = c.execute("""INSERT INTO scenario (client_id, slug, template_slug, title, icon, category, audience, difficulty, estimated_minutes,
                           summary, context, optics, optics_detail, interviewer_data, sort_order, created_by)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                        (client_id, slug, slug, t["titulo"], t["icono"], CATEGORIA[t["categoria"]], t["publico"], NIVEL[t["nivel"]], minutos,
                         t["resumen"], t["contexto"], OPTICA[t["optica"]], t["optica_detalle"],
                         Jsonb({k: t[k] for k in ("escena", "afectados", "consecuencia", "vocabulario")}), i, creado_por)).fetchone()
        _poner_items(c, esc["id"], {"mensajes_clave": t["mensajes_clave"], "lineas_rojas": t["lineas_rojas"], "dossier": t["dossier"]})


class AdminIn(BaseModel):
    nombre: str = Field(max_length=60)
    apellido: str = Field(max_length=60)
    correo: str = Field(max_length=120)


class OrganizacionIn(BaseModel):
    nombre: str = Field(max_length=150)
    retencion_dias: int = Field(default=30, ge=1, le=365)
    max_voceros: Optional[int] = Field(default=None, ge=1, le=10000)
    admin: AdminIn


class OrganizacionCambio(BaseModel):
    nombre: Optional[str] = Field(default=None, max_length=150)
    estado: Optional[str] = Field(default=None, pattern="^(activa|suspendida)$")
    max_voceros: Optional[int] = Field(default=None, ge=0, le=10000)  # 0 = sin tope


SQL_ORGS = """
SELECT cl.*,
       (SELECT count(*) FROM app_user a WHERE a.client_id = cl.id AND a.role = 'spokesperson' AND a.status = 'active') AS voceros,
       (SELECT string_agg(a.display_name || ' (' || a.email || ')', ', ') FROM app_user a WHERE a.client_id = cl.id AND a.role = 'client_admin') AS admins,
       (SELECT count(*) FROM session s WHERE s.client_id = cl.id AND s.status = 'completed') AS sesiones,
       (SELECT max(s.created_at) FROM session s WHERE s.client_id = cl.id) AS ultima,
       (SELECT count(*) FROM scenario sc WHERE sc.client_id = cl.id AND sc.status = 'active') AS temas
FROM client cl {extra} ORDER BY cl.created_at
"""


def _org_maestro(o):
    return {"id": str(o["id"]), "nombre": o["name"], "estado": "activa" if o["status"] == "active" else "suspendida",
            "codigo": o["invite_code"], "max_voceros": o["max_voceros"], "voceros": o["voceros"], "admins": o["admins"] or "",
            "sesiones": o["sesiones"], "temas": o["temas"], "ultima": ms(o["ultima"]), "creada": ms(o["created_at"]),
            "retencion_dias": o["retention_days"], "webhook": bool(o["webhook_enabled"] and o["webhook_url"])}


@router.get("/api/maestro/organizaciones")
def listar_organizaciones(u=Depends(revisor_maestro)):
    with conexion() as c:
        return {"organizaciones": [_org_maestro(o) for o in c.execute(SQL_ORGS.format(extra="")).fetchall()]}


@router.post("/api/maestro/organizaciones")
def crear_organizacion(d: OrganizacionIn, u=Depends(revisor_maestro)):
    nombre = limpio(d.nombre, 150)
    correo = limpio(d.admin.correo, 120).lower()
    if len(nombre) < 2:
        raise HTTPException(status_code=400, detail="Escribe el nombre de la organización.")
    if not (limpio(d.admin.nombre, 60) and limpio(d.admin.apellido, 60)) or not correo_valido(correo):
        raise HTTPException(status_code=400, detail="Escribe nombre, apellido y un correo válido para el admin.")
    clave = secrets.token_urlsafe(9)  # contraseña temporal: se muestra UNA vez al configurador maestro
    with conexion() as c:
        if c.execute("SELECT 1 FROM client WHERE lower(name) = lower(%s)", (nombre,)).fetchone():
            raise HTTPException(status_code=409, detail="Ya existe una organización con ese nombre.")
        if c.execute("SELECT 1 FROM app_user WHERE lower(email) = %s", (correo,)).fetchone():
            raise HTTPException(status_code=409, detail="Ya existe una cuenta con el correo del admin.")
        o = c.execute("""INSERT INTO client (name, retention_days, retention_mode, invite_code, max_voceros)
                         VALUES (%s, %s, 'full', %s, %s) RETURNING *""",
                      (nombre, d.retencion_dias, _codigo_nuevo(c), d.max_voceros)).fetchone()
        a = c.execute("""INSERT INTO app_user (client_id, email, display_name, first_name, last_name, password_hash, role)
                         VALUES (%s, %s, %s, %s, %s, %s, 'client_admin') RETURNING id""",
                      (o["id"], correo, f"{limpio(d.admin.nombre, 60)} {limpio(d.admin.apellido, 60)}", limpio(d.admin.nombre, 60),
                       limpio(d.admin.apellido, 60), cifrar(clave))).fetchone()
        _sembrar_temas(c, o["id"], a["id"])
        fila = c.execute(SQL_ORGS.format(extra="WHERE cl.id = %s"), (o["id"],)).fetchone()
    return {"organizacion": _org_maestro(fila), "admin": {"correo": correo, "contrasena_temporal": clave}}


@router.put("/api/maestro/organizaciones/{oid}")
def cambiar_organizacion(oid: str, d: OrganizacionCambio, u=Depends(revisor_maestro)):
    with conexion() as c:
        try:
            o = c.execute("SELECT * FROM client WHERE id = %s", (oid,)).fetchone()
        except Exception:
            o = None
        if not o:
            raise HTTPException(status_code=404, detail="Esa organización no existe.")
        if d.nombre is not None and len(limpio(d.nombre, 150)) >= 2:
            c.execute("UPDATE client SET name = %s WHERE id = %s", (limpio(d.nombre, 150), oid))
        if d.estado:
            c.execute("UPDATE client SET status = %s WHERE id = %s", ("active" if d.estado == "activa" else "suspended", oid))
        if d.max_voceros is not None:
            c.execute("UPDATE client SET max_voceros = %s WHERE id = %s", (d.max_voceros or None, oid))
        fila = c.execute(SQL_ORGS.format(extra="WHERE cl.id = %s"), (oid,)).fetchone()
    return {"organizacion": _org_maestro(fila)}


@router.post("/api/maestro/organizaciones/{oid}/codigo")
def nuevo_codigo_maestro(oid: str, u=Depends(revisor_maestro)):
    with conexion() as c:
        c.execute("UPDATE client SET invite_code = %s WHERE id = %s", (_codigo_nuevo(c), oid))
        fila = c.execute(SQL_ORGS.format(extra="WHERE cl.id = %s"), (oid,)).fetchone()
    if not fila:
        raise HTTPException(status_code=404, detail="Esa organización no existe.")
    return {"organizacion": _org_maestro(fila)}


@router.post("/api/organizacion/codigo")
def nuevo_codigo_admin(u=Depends(admin_actual)):
    """El admin cambia el código de su organización (el viejo deja de servir; las cuentas ya creadas siguen igual)."""
    with conexion() as c:
        c.execute("UPDATE client SET invite_code = %s WHERE id = %s", (_codigo_nuevo(c), u["client_id"]))
        return _org(c, u["client_id"], admin=True)


# ------------------------------------------------------------------ Webhooks (RF-12)
# Cada organización puede indicar una URL https a la que VoxReady avisa (POST JSON) cuando:
#   analisis.completado  terminó y se guardó el informe de una entrevista
#   informe.revisado     una persona del equipo de VoxReady corrigió notas de un informe
#   prueba               el admin presionó «Enviar prueba»
# Firma: cabecera X-VoxReady-Firma: t=<segundos>,v1=<HMAC-SHA256(secreto, "<t>.<cuerpo>") en hex>.
# El aviso no lleva la transcripción ni los comentarios: solo ids, tema, notas y fechas.
class _SinRedirecciones(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_ABRIR_WEBHOOK = urllib.request.build_opener(_SinRedirecciones)


def _webhook_publico(o):
    return {"url": o["webhook_url"] or "", "activo": bool(o["webhook_enabled"]), "secreto": o["webhook_secret"] or ""}


def validar_url_webhook(url):
    """https y a una dirección pública (no a la red interna de Vercel ni a localhost: evita SSRF)."""
    try:
        p = urllib.parse.urlsplit(url)
    except ValueError:
        raise HTTPException(status_code=400, detail="Esa URL no es válida.")
    local_ok = os.getenv("WEBHOOK_PERMITIR_LOCAL") == "1"  # solo para pruebas en tu computador o Docker
    if p.scheme != "https" and not (local_ok and p.scheme == "http"):
        raise HTTPException(status_code=400, detail="La URL debe empezar con https://")
    if not p.hostname or p.username or p.password:
        raise HTTPException(status_code=400, detail="Esa URL no es válida.")
    if local_ok:
        return
    try:
        ips = {i[4][0] for i in socket.getaddrinfo(p.hostname, p.port or 443, proto=socket.IPPROTO_TCP)}
    except OSError:
        raise HTTPException(status_code=400, detail="No encontramos ese dominio. Revisa la URL.")
    for ip in ips:
        a = ipaddress.ip_address(ip.split("%")[0])
        if a.is_private or a.is_loopback or a.is_link_local or a.is_reserved or a.is_multicast or a.is_unspecified:
            raise HTTPException(status_code=400, detail="La URL apunta a una red interna: usa una dirección pública.")


def firmar(secreto, cuerpo, t=None):
    t = int(t or time.time())
    return f"t={t},v1=" + hmac.new(secreto.encode(), f"{t}.".encode() + cuerpo, hashlib.sha256).hexdigest()


def _payload(c, client_id, evento, sid):
    o = c.execute("SELECT id, name FROM client WHERE id = %s", (client_id,)).fetchone()
    datos = {"evento": evento, "fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "organizacion": {"id": str(o["id"]), "nombre": o["name"]}}
    if sid:
        s = c.execute("""SELECT s.id, s.scenario_title, s.started_at, s.finished_at, sc.slug, u.id AS uid, u.email,
                                r.overall_score, r.rubric_version, r.version_no, r.ai_provider,
                                (SELECT lc.status FROM labeling_case lc WHERE lc.session_id = s.id ORDER BY lc.created_at DESC LIMIT 1) AS rev
                         FROM session s JOIN scenario sc ON sc.id = s.scenario_id JOIN app_user u ON u.id = s.user_id
                         LEFT JOIN report r ON r.session_id = s.id AND r.is_current WHERE s.id = %s""", (sid,)).fetchone()
        if s:
            areas = c.execute("""SELECT a.area_key, a.score FROM area_score a JOIN report r ON r.id = a.report_id
                                 WHERE r.session_id = %s AND r.is_current""", (sid,)).fetchall()
            datos.update(
                sesion={"id": str(s["id"]), "escenario": s["slug"], "titulo": s["scenario_title"],
                        "iniciada": s["started_at"].isoformat() if s["started_at"] else None,
                        "terminada": s["finished_at"].isoformat() if s["finished_at"] else None},
                vocero={"id": str(s["uid"]), "correo": s["email"]},
                informe={"nota_global": float(s["overall_score"]) if s["overall_score"] is not None else None,
                         "areas": {a["area_key"]: float(a["score"]) if a["score"] is not None else None for a in areas},
                         "version": s["version_no"], "rubrica": s["rubric_version"],
                         "revisado_por_persona": s["ai_provider"] == "revision_humana",
                         "revision_pendiente": s["rev"] == "pending"})
    return datos


def avisar_webhook(client_id, evento, sid=None, forzar=False):
    """Envía el aviso (máx. 4 s) y lo registra. Nunca lanza error: si falla, queda anotado para el admin."""
    if not client_id:
        return None
    try:
        with conexion() as c:
            o = c.execute("SELECT * FROM client WHERE id = %s", (client_id,)).fetchone()
            if not o or not o["webhook_url"] or not (o["webhook_enabled"] or forzar):
                return None
            id_entrega = str(c.execute("SELECT gen_random_uuid() AS g").fetchone()["g"])
            datos = {"id_entrega": id_entrega, **_payload(c, client_id, evento, sid)}
        cuerpo = json.dumps(datos, ensure_ascii=False).encode()
        req = urllib.request.Request(o["webhook_url"], data=cuerpo, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": f"VoxReady-Webhook/{_CONFIG['version']}",
            "X-VoxReady-Evento": evento, "X-VoxReady-Entrega": id_entrega,
            "X-VoxReady-Firma": firmar(o["webhook_secret"] or "", cuerpo)})
        t0, codigo, error = time.time(), None, None
        try:
            validar_url_webhook(o["webhook_url"])  # se revisa de nuevo: el dominio pudo cambiar de IP
            with _ABRIR_WEBHOOK.open(req, timeout=4) as r:
                codigo = r.status
        except urllib.error.HTTPError as e:
            codigo, error = e.code, f"El servidor respondió {e.code}"
        except HTTPException as e:
            error = e.detail
        except Exception as e:
            error = ("No respondió en 4 s" if "timed out" in str(e) else "No se pudo conectar: " + str(e))[:300]
        ok = codigo is not None and 200 <= codigo < 300
        with conexion() as c:
            c.execute("""INSERT INTO webhook_delivery (id, client_id, event, session_id, url, status_code, ok, error, duration_ms)
                         VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                      (id_entrega, client_id, evento, sid, o["webhook_url"][:500], codigo, ok, error, int((time.time() - t0) * 1000)))
        return {"ok": ok, "codigo": codigo, "error": error, "id_entrega": id_entrega}
    except Exception as e:
        print("Webhook: no se pudo procesar el aviso:", repr(e)[:200])
        return None


class WebhookIn(BaseModel):
    url: str = Field(default="", max_length=500)
    activo: bool = False
    nuevo_secreto: bool = False


@router.put("/api/organizacion/webhook")
def guardar_webhook(d: WebhookIn, u=Depends(admin_actual)):
    url = (d.url or "").strip()
    if url:
        validar_url_webhook(url)
    elif d.activo:
        raise HTTPException(status_code=400, detail="Escribe la URL a la que avisamos.")
    with conexion() as c:
        o = c.execute("SELECT * FROM client WHERE id = %s", (u["client_id"],)).fetchone()
        secreto = o["webhook_secret"]
        if d.nuevo_secreto or (url and not secreto):
            secreto = "whsec_" + secrets.token_urlsafe(24)
        c.execute("UPDATE client SET webhook_url = %s, webhook_enabled = %s, webhook_secret = %s WHERE id = %s",
                  (url or None, bool(url and d.activo), secreto, u["client_id"]))
        return _org(c, u["client_id"], admin=True)


@router.post("/api/organizacion/webhook/prueba")
def probar_webhook(u=Depends(admin_actual)):
    r = avisar_webhook(u["client_id"], "prueba", forzar=True)
    if r is None:
        raise HTTPException(status_code=400, detail="Primero guarda una URL.")
    return r


@router.get("/api/organizacion/webhook/envios")
def envios_webhook(u=Depends(admin_actual)):
    with conexion() as c:
        filas = c.execute("""SELECT id, event, status_code, ok, error, duration_ms, created_at FROM webhook_delivery
                             WHERE client_id = %s ORDER BY created_at DESC LIMIT 20""", (u["client_id"],)).fetchall()
    return {"envios": [{"id": str(f["id"]), "evento": f["event"], "codigo": f["status_code"], "ok": f["ok"], "error": f["error"],
                        "ms": f["duration_ms"], "fecha": ms(f["created_at"])} for f in filas]}
