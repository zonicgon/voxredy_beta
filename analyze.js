// Función serverless de Vercel. La API key vive aquí, nunca en el navegador.
const MODELO = "qwen/qwen3.8-27b"; // modelo con visión de Groq

const INSTRUCCION = `Eres un asistente de nutrición. Analiza la foto.
- Identifica cada alimento o bebida por separado (usa nombres comunes en Chile).
- Estima los gramos de cada uno usando como referencia el plato, cubiertos o manos.
- Entrega valores por 100 g del alimento tal como está preparado.
- Considera aceite, salsas y aderezos probables.
- Si no hay comida, responde hay_comida=false y alimentos=[].
- En "comentario" explica en una frase, en español, qué hace incierta la estimación.
Responde solo con un JSON con esta forma exacta:
{"hay_comida": true, "alimentos": [{"nombre": "texto", "gramos": 0, "kcal_por_100g": 0,
"proteinas_por_100g": 0, "carbohidratos_por_100g": 0, "grasas_por_100g": 0,
"confianza": "alta|media|baja"}], "comentario": "texto"}`;

const numero = (x) => Math.max(0, Number(x) || 0);

// La IA puede equivocarse de formato: dejamos solo datos válidos
function limpiar(d) {
  if (!Array.isArray(d.alimentos)) throw new Error("Respuesta sin lista de alimentos");
  const alimentos = d.alimentos.map((a) => ({
    nombre: String(a.nombre || "Alimento"),
    gramos: numero(a.gramos),
    kcal_por_100g: numero(a.kcal_por_100g),
    proteinas_por_100g: numero(a.proteinas_por_100g),
    carbohidratos_por_100g: numero(a.carbohidratos_por_100g),
    grasas_por_100g: numero(a.grasas_por_100g),
    confianza: ["alta", "media", "baja"].includes(a.confianza) ? a.confianza : "baja",
  }));
  return { hay_comida: alimentos.length > 0, alimentos, comentario: String(d.comentario || "") };
}

export default async function handler(req, res) {
  if (req.method !== "POST") return res.status(405).json({ error: "Usa POST" });

  const key = (process.env.GROQ_API_KEY || "").trim();
  if (!key) return res.status(500).json({ error: "Falta GROQ_API_KEY en Vercel" });

  const { imagen, detalle } = req.body || {};
  if (typeof imagen !== "string" || !imagen || imagen.length > 4_000_000) {
    return res.status(400).json({ error: "Imagen vacía o demasiado grande" });
  }

  const extra = typeof detalle === "string" && detalle.trim()
    ? `\nDato entregado por el usuario sobre la comida: ${detalle.slice(0, 200)}`
    : "";

  try {
    const r = await fetch("https://api.groq.com/openai/v1/chat/completions", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${key}` },
      body: JSON.stringify({
        model: MODELO,
        messages: [{ role: "user", content: [
          { type: "text", text: INSTRUCCION + extra },
          { type: "image_url", image_url: { url: `data:image/jpeg;base64,${imagen}` } },
        ] }],
        response_format: { type: "json_object" },
        reasoning_effort: "none",
        temperature: 0.2,
        max_completion_tokens: 2000,
      }),
      signal: AbortSignal.timeout(30000),
    });

    if (!r.ok) {
      console.error(r.status, await r.text());
      const error = r.status === 429
        ? "Se alcanzó el límite gratuito. Espera un minuto e intenta otra vez."
        : `La IA no pudo responder (error ${r.status}). Toca Diagnóstico.`;
      return res.status(r.status === 429 ? 429 : 502).json({ error });
    }

    const data = await r.json();
    const resultado = limpiar(JSON.parse(data.choices[0].message.content));
    return res.status(200).json({ ...resultado, modelo: MODELO });
  } catch (e) {
    console.error(e);
    return res.status(502).json({ error: "La IA no pudo responder. Intenta otra vez o toca Diagnóstico." });
  }
}
