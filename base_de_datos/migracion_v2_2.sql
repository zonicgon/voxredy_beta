-- =====================================================================
-- VoxReady · Migración del modelo v2.1 → v2.2 (página v61)
-- ---------------------------------------------------------------------
-- NO borra nada: solo agrega columnas y tablas. Se puede correr sobre la base que ya
-- tienes en Neon (con tus usuarios y entrevistas) y se puede correr más de una vez.
--   * client.invite_code        código de invitación de cada organización (RNF-07)
--   * client.webhook_*          a dónde avisar cuando termina un análisis (RF-12)
--   * client.max_voceros         tope de voceros que fija el configurador maestro (m1)
--   * webhook_delivery           registro de cada aviso enviado (para el admin)
--   * platform_setting           ajustes del configurador maestro (m2): pesos de la rúbrica, etc.
--   * purge_expired_sessions()   también borra el registro de avisos de más de 30 días
-- =====================================================================
BEGIN;

ALTER TABLE client ADD COLUMN IF NOT EXISTS invite_code     varchar(16);
ALTER TABLE client ADD COLUMN IF NOT EXISTS webhook_url     varchar(500);
ALTER TABLE client ADD COLUMN IF NOT EXISTS webhook_secret  varchar(80);
ALTER TABLE client ADD COLUMN IF NOT EXISTS webhook_enabled boolean NOT NULL DEFAULT false;
ALTER TABLE client ADD COLUMN IF NOT EXISTS max_voceros     int CHECK (max_voceros IS NULL OR max_voceros BETWEEN 1 AND 10000);

-- la organización demo conserva un código fácil; las demás reciben uno al azar
UPDATE client SET invite_code = 'VOXDEMO' WHERE id = '00000000-0000-4000-8000-000000000001' AND invite_code IS NULL;
UPDATE client SET invite_code = upper(substr(md5(random()::text || id::text), 1, 8)) WHERE invite_code IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS client_invite_code_unico ON client (upper(invite_code));

CREATE TABLE IF NOT EXISTS webhook_delivery (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id    uuid NOT NULL REFERENCES client(id) ON DELETE CASCADE,
    event        varchar(40)  NOT NULL,                 -- analisis.completado, informe.revisado, prueba
    session_id   uuid REFERENCES session(id) ON DELETE SET NULL,
    url          varchar(500) NOT NULL,
    status_code  int,
    ok           boolean NOT NULL DEFAULT false,
    error        varchar(300),
    duration_ms  int,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS webhook_delivery_client ON webhook_delivery (client_id, created_at DESC);

CREATE TABLE IF NOT EXISTS platform_setting (
    key         varchar(40) PRIMARY KEY,               -- p. ej. 'rubrica', 'microlecciones'
    value       jsonb NOT NULL,
    updated_by  uuid REFERENCES app_user(id) ON DELETE SET NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION purge_expired_sessions() RETURNS integer AS $$
DECLARE
    borradas integer;
BEGIN
    DELETE FROM session
     WHERE expires_at < now()
        OR (status = 'abandoned' AND NOT jsonb_path_exists(transcript, '$[*] ? (@.role == "user")'));
    GET DIAGNOSTICS borradas = ROW_COUNT;
    DELETE FROM password_reset WHERE expires_at < now() OR used_at IS NOT NULL;
    DELETE FROM webhook_delivery WHERE created_at < now() - interval '30 days';
    RETURN borradas;
END;
$$ LANGUAGE plpgsql;

COMMIT;

-- Comprobación: debe mostrar 13 tablas y el código de cada organización
SELECT (SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE') AS tablas,
       (SELECT string_agg(name || ': ' || invite_code, ' · ') FROM client) AS codigos;
