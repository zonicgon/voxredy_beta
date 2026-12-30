// Diagnóstico de la conexión con Groq. Abre https://TU-APP.vercel.app/api/diagnostico
// Nunca muestra la clave. Bórralo cuando todo funcione (cada visita gasta cuota).
const MODELO = "qwen/qwen3.8-27b"; // el mismo de analyze.js
const BASE = "https://api.groq.com/openai/v1";
const IMAGEN = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAoHBwgHBgoICAgLCgoLDhgQDg0NDh0VFhEYIx8lJCIfIiEmKzcvJik0KSEiMEExNDk7Pj4+JS5ESUM8SDc9Pjv/2wBDAQoLCw4NDhwQEBw7KCIoOzs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozv/wAARCABAAEADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD2aiiigAoqtf6jZ6XbNc31zHbxD+J2xk4JwB3OAeBzXG6h8VNPgl2WFhNdKGIZ5HEQOOhXgkg89QKiU4x3Z0UcLWr/AMONzu6K4C1+LFo8pF5pU0Me3hoZRIc+mCF4685rstM1nTtZgM2nXcdwo+8FOGXkgZU8joeo5ojUjLZjrYSvQV6kbIu0UUVZzBVbUb+DS9PnvrltsUCF25GT6AZ7k8D3IqzXCfFTUJINKs7BNwW5lZ3YPgEIB8pHcZYH/gIqJy5YtnRhaPt60afc4TxF4ivPEeoG5uTsjTIhgU5WJf6k9z3+gAGTRRXmNtu7PuYQjTioxVkgq7pGr3miagl9YybJE4IPKuvdWHcH/wCv1FUqKSdtUOUVJOMldM960DWoNf0iLUIF2b8q8ZYExsOoOPzHTgg4Ga0q8y+FOoSLfX2mncY3iE6/PwpUhTgep3Dn/ZH4em16dOfPFM+IxtBUK8oLboFcB8WLWR7HTrwFfLileJhnnLAEY9vkP6V39UtZ0yLWdIudOmO1Z0wG5+VuqtgEZwQDjvinUjzRaJwlZUK8aj2R4BRV3V9IvNE1B7G+j2SJyCOVdezKe4P/ANbqKpV5bVtGfcxkpJSi7phRRU9nZ3OoXcVpaQtNPK21EXqf8B79qBtpK7O0+FNrI+sX14CvlxW4iYZ5yzAjHt8h/SvUax/C2gjw7ocdkWV5ixkmdc4Zz6Z7AADtnGcDNbFenSjywSZ8Tjq6r4iU47dAooorQ4jN1rQNO1+2EGoQb9mTHIpw8ZIxkH+hyOBkHFcJqHwpu1lzpuowyRlj8twChUdhlQdx9Tgf4em0VnKnGW6Ouhja9BWhLTseXWvwp1J5SLzUbWGPbw0IaQ59MELx15zXc6D4W0rw6rGyiYzOu155W3OwznHoB9AM4Gc4rYoojShHVIqvjsRXXLOWnYKKKK0OI//Z";

const escapar = (t) => String(t).replace(/[&<>"]/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

function consejo(estado) {
  if (estado === 401) return "La clave no es válida. Crea otra en console.groq.com/keys, cámbiala en Vercel y haz Redeploy.";
  if (estado === 403) return "Groq rechazó el permiso. Revisa tu cuenta en console.groq.com.";
  if (estado === 404) return "Ese modelo no está disponible. Hay que cambiarlo en api/analyze.js.";
  if (estado === 429) return "Límite gratuito alcanzado. Espera un minuto.";
  if (estado >= 500) return "Falla temporal de Groq. Prueba en unos minutos.";
  if (estado === 400) return "Groq rechazó la solicitud. Lee el mensaje de arriba.";
  return "No hubo respuesta de Groq (red o tiempo de espera). Intenta otra vez.";
}

async function llamar(ruta, key, cuerpo) {
  const inicio = Date.now();
  let estado = 0, mensaje = "", data = null;
  try {
    const r = await fetch(BASE + ruta, {
      method: cuerpo ? "POST" : "GET",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${key}` },
      body: cuerpo && JSON.stringify(cuerpo),
      signal: AbortSignal.timeout(25000),
    });
    estado = r.status;
    data = await r.json();
    mensaje = data.error?.message || "";
  } catch (e) {
    mensaje = `${e.name}: ${e.message}`;
  }
  return { ok: estado === 200 && !!data, estado, mensaje, data, seg: ((Date.now() - inicio) / 1000).toFixed(1) };
}

function resultado(nombre, r, extraOk = "") {
  const mensaje = r.mensaje.slice(0, 400);
  return {
    ok: r.ok,
    nombre,
    texto: r.ok
      ? `Funciona (${r.seg} s). ${extraOk}`
      : `Error ${r.estado || "de conexión"} (${r.seg} s): ${mensaje}\n→ ${consejo(r.estado)}`,
  };
}

async function probarFoto(key) {
  const r = await llamar("/chat/completions", key, {
    model: MODELO,
    messages: [{ role: "user", content: [
      { type: "text", text: 'De qué color es el círculo? Responde en JSON: {"color": "texto"}' },
      { type: "image_url", image_url: { url: `data:image/jpeg;base64,${IMAGEN}` } },
    ] }],
    response_format: { type: "json_object" },
    reasoning_effort: "none",
    max_completion_tokens: 100,
  });
  const texto = r.data?.choices?.[0]?.message?.content || "";
  if (r.ok) {
    try { JSON.parse(texto); } catch {
      r.ok = false;
      r.mensaje = "Groq respondió, pero no en el formato esperado.";
    }
  }
  return resultado(`Foto con ${MODELO}`, r, `Respuesta: ${texto}`);
}

export default async function handler(req, res) {
  const original = process.env.GROQ_API_KEY || "";
  const key = original.trim();
  const pasos = [];

  if (!key) {
    pasos.push({ ok: false, nombre: "Clave en Vercel",
      texto: "No existe GROQ_API_KEY. Agrégala en Settings → Environment Variables y haz Redeploy." });
  } else {
    const rara = original !== key || /["'\s=]/.test(key);
    pasos.push({ ok: !rara, nombre: "Clave en Vercel",
      texto: rara
        ? "La clave tiene espacios, comillas, saltos de línea o un signo =. Pega solo la clave y haz Redeploy."
        : `Existe (${key.length} caracteres).` });

    const lista = await llamar("/models", key);
    pasos.push(resultado("Conexión con Groq", lista));
    if (lista.ok) pasos.push(await probarFoto(key));
  }

  const funciona = pasos.some((p) => p.ok && p.nombre.startsWith("Foto"));
  let html = `<!doctype html><html lang="es"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Diagnóstico</title>
<body style="font-family:system-ui;max-width:600px;margin:auto;padding:16px;overflow-wrap:anywhere">
<h1>${funciona ? "✅ La IA está funcionando" : "❌ La IA no está funcionando"}</h1>`;
  for (const p of pasos) {
    html += `<h3>${p.ok ? "✅" : "❌"} ${escapar(p.nombre)}</h3><p style="white-space:pre-wrap">${escapar(p.texto)}</p>`;
  }
  if (key) html = html.split(key).join("[clave oculta]");

  res.setHeader("Content-Type", "text/html; charset=utf-8");
  res.setHeader("Cache-Control", "no-store");
  return res.status(200).send(html);
}
