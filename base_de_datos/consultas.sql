-- VoxReady · Consultas para mirar la base en Neon (SQL Editor). Solo leen: no cambian nada.
-- Las horas salen en hora de Chile.

-- 1) Todas las entrevistas
SELECT to_char(s.created_at AT TIME ZONE 'America/Santiago', 'DD-MM-YYYY HH24:MI') AS fecha,
       u.display_name AS vocero, s.scenario_title AS tema,
       CASE s.status WHEN 'completed' THEN 'Terminada' WHEN 'in_progress' THEN 'En curso'
                     WHEN 'abandoned' THEN 'Incompleta' ELSE s.status END AS estado,
       jsonb_array_length(s.transcript) / 2 AS respuestas,
       r.overall_score AS nota
FROM session s
JOIN app_user u ON u.id = s.user_id
LEFT JOIN report r ON r.session_id = s.id AND r.is_current
ORDER BY s.created_at DESC;

-- 2) Notas por área
SELECT to_char(s.created_at AT TIME ZONE 'America/Santiago', 'DD-MM HH24:MI') AS fecha,
       u.display_name AS vocero, s.scenario_title AS tema, r.overall_score AS global,
       max(a.score) FILTER (WHERE a.area_key = 'expression') AS expresion,
       max(a.score) FILTER (WHERE a.area_key = 'voice_tone') AS tono_voz,
       max(a.score) FILTER (WHERE a.area_key = 'coherence')  AS coherencia,
       max(a.score) FILTER (WHERE a.area_key = 'empathy')    AS empatia
FROM session s
JOIN app_user u ON u.id = s.user_id
JOIN report r ON r.session_id = s.id AND r.is_current
LEFT JOIN area_score a ON a.report_id = r.id
GROUP BY s.id, s.created_at, u.display_name, s.scenario_title, r.overall_score
ORDER BY s.created_at DESC;

-- 3) Transcripción de la última entrevista
SELECT m.n AS turno,
       CASE m.msg->>'role' WHEN 'assistant' THEN 'Periodista' ELSE 'Vocero' END AS quien,
       m.msg->>'content' AS texto
FROM (SELECT transcript FROM session ORDER BY created_at DESC LIMIT 1) s,
     jsonb_array_elements(s.transcript) WITH ORDINALITY AS m(msg, n)
ORDER BY m.n;

-- 4) Usuarios
SELECT display_name AS nombre, email AS correo,
       CASE role WHEN 'spokesperson' THEN 'Vocero' WHEN 'client_admin' THEN 'Admin' ELSE role END AS rol,
       to_char(last_login_at AT TIME ZONE 'America/Santiago', 'DD-MM-YYYY HH24:MI') AS ultimo_ingreso,
       next_session_date AS proxima_sesion,
       (SELECT count(*) FROM session s WHERE s.user_id = u.id) AS entrevistas
FROM app_user u ORDER BY created_at;

-- 5) Temas
SELECT s.title AS tema, s.slug, s.status AS estado,
       CASE WHEN s.template_slug IS NULL THEN 'Propio' WHEN s.is_modified THEN 'Ejemplo editado' ELSE 'Ejemplo' END AS origen,
       count(i.*) FILTER (WHERE i.kind = 'key_message') AS mensajes_clave,
       count(i.*) FILTER (WHERE i.kind = 'red_line')    AS lineas_rojas,
       count(i.*) FILTER (WHERE i.kind = 'dossier')     AS datos_periodista
FROM scenario s LEFT JOIN scenario_item i ON i.scenario_id = s.id
GROUP BY s.id ORDER BY s.sort_order, s.created_at;

-- 6) Resumen
SELECT (SELECT count(*) FROM app_user) AS usuarios,
       (SELECT count(*) FROM scenario WHERE status = 'active') AS temas_activos,
       (SELECT count(*) FROM session WHERE status = 'completed') AS terminadas,
       (SELECT count(*) FROM session WHERE status = 'abandoned') AS incompletas,
       (SELECT round(avg(overall_score), 1) FROM report WHERE is_current) AS nota_promedio;

-- 7) Revisión humana: casos y correcciones (v60)
SELECT to_char(lc.created_at AT TIME ZONE 'America/Santiago', 'DD-MM HH24:MI') AS fecha,
       s.scenario_title AS tema, lc.reason AS motivo, lc.status AS estado,
       x.area_key AS area, x.ai_score AS nota_ia, x.corrected_score AS nota_corregida, x.comment AS comentario
FROM labeling_case lc
JOIN session s ON s.id = lc.session_id
LEFT JOIN labeling_correction x ON x.labeling_case_id = lc.id
ORDER BY lc.created_at DESC, x.area_key;
