// Las reglas, el cálculo exacto del turno y la red, para jugar desde el teléfono.
// Hace la misma cuenta que generalito/agente/turno.py y red_planilla.py
// (tests/test_celular.py compara las decisiones). No usa internet.
"use strict";
const Cerebro = (() => {
  const RANURAS = 115; // resultados posibles de una columna; la planilla guarda uno por casilla
  const ILEGAL = -1e9;

  // --- Dados: 252 tiradas distintas y 210 formas de guardar de 0 a 4 ---
  function combinaciones(n, desde = 1) {
    if (!n) return [[]];
    const r = [];
    for (let v = desde; v <= 6; v++) for (const c of combinaciones(n - 1, v)) r.push([v, ...c]);
    return r;
  }
  const DADOS = combinaciones(5);
  const INDICE = new Map(DADOS.map((d, i) => [d.join(""), i]));
  const GUARDADOS = [0, 1, 2, 3, 4, 5].flatMap((n) => combinaciones(n));
  const INDICE_GUARDADO = new Map(GUARDADOS.map((g, i) => [g.join(""), i]));
  const N_GUARDADOS = 210;
  const contar = (d) => d.reduce((c, v) => (c[v]++, c), [0, 0, 0, 0, 0, 0, 0]);
  const factorial = [1, 1, 2, 6, 24, 120];
  const probabilidad = (r) => contar(r).reduce((p, c) => p / factorial[c], factorial[r.length]) / 6 ** r.length;

  // De cada guardado, a qué tiradas puede llegar y con qué probabilidad
  const LLEGA = GUARDADOS.slice(0, N_GUARDADOS).map((g) =>
    combinaciones(5 - g.length).map((r) => [INDICE.get([...g, ...r].sort().join("")), probabilidad(r)])
  );
  // Lo que se puede guardar soltando un dado más
  const SOLTAR = GUARDADOS.map((g) => [...new Set(g.map((_, k) => INDICE_GUARDADO.get(g.filter((_, i) => i !== k).join(""))))]);

  // --- Casillas ---
  const COLUMNAS = ["Baja", "Sube", "Desordenada", "Servida"];
  const CATEGORIAS = ["1", "2", "3", "4", "5", "6", "Escalera 1-5", "Escalera 2-6", "Full", "Póker", "Menor", "Mayor", "Generala"];
  const POSIBLES = CATEGORIAS.map((_, k) => {
    if (k < 6) return [0, 1, 2, 3, 4, 5].map((c) => c * (k + 1));
    if (k < 8) return [0, 20];
    if (k === 10 || k === 11) return [0, ...Array.from({ length: 26 }, (_, i) => i + 5)];
    const [base, paso] = { 8: [30, 3], 9: [40, 4], 12: [50, 5] }[k];
    return [0, 1, 2, 3, 4, 5, 6].map((a) => (a ? base + paso * a : 0));
  });
  const PRIMERA = [];
  const PUNTOS = [];
  POSIBLES.forEach((v) => { PRIMERA.push(PUNTOS.length); PUNTOS.push(...v); });

  /** Puntos de esa tirada en la categoría; 0 si solo se puede tachar. */
  function puntaje(k, dados) {
    const c = contar(dados), max = Math.max(...c), valor = c.lastIndexOf(max);
    if (k < 6) return c[k + 1] * (k + 1);
    if (k < 8) return [...dados].sort().join("") === (k === 6 ? "12345" : "23456") ? 20 : 0;
    if (k === 8) return max === 3 && c.includes(2) ? 30 + 3 * valor : 0;
    if (k === 9) return max === 4 ? 40 + 4 * valor : 0;
    if (k === 12) return max === 5 ? 50 + 5 * valor : 0;
    return dados.reduce((a, b) => a + b, 0);
  }
  // (categoría, tirada) → ranura, o -1 si solo se puede tachar
  const MAPA = CATEGORIAS.map((_, k) => DADOS.map((d) => {
    const p = puntaje(k, d);
    return p ? PRIMERA[k] + POSIBLES[k].indexOf(p) : -1;
  }));

  // --- La planilla: 52 casillas (columna × 13 + categoría) con su ranura, o -1 si está libre ---
  const vacia = () => new Array(52).fill(-1);
  const puntos = (p, c, k) => (p[c * 13 + k] > 0 ? PUNTOS[p[c * 13 + k]] : 0);
  const sumaNumeros = (p, c) => [0, 1, 2, 3, 4, 5].reduce((s, k) => s + puntos(p, c, k), 0);
  const subtotal = (p, c) => CATEGORIAS.reduce((s, _, k) => s + puntos(p, c, k), 0) + (sumaNumeros(p, c) >= 60 ? 30 : 0);
  const total = (p) => [0, 1, 2, 3].reduce((s, c) => s + subtotal(p, c), 0);
  const llenas = (p) => p.reduce((n, r) => n + (r >= 0), 0);

  /** Categorías donde se puede anotar ahora en la columna. */
  function habilitadas(p, c) {
    const libres = CATEGORIAS.map((_, k) => k).filter((k) => p[c * 13 + k] < 0);
    return c === 0 ? libres.slice(0, 1) : c === 1 ? libres.slice(-1) : libres;
  }
  /** Menor y Mayor se restringen entre sí dentro de la columna. */
  function admite(p, c, k, valor) {
    if (!valor || k < 10 || k > 11) return true;
    const otro = puntos(p, c, 21 - k);
    return !otro || (k === 10 ? valor < otro : valor > otro);
  }
  /** Puntos que se pueden anotar en la casilla con esos dados; 0 si solo se puede tachar. */
  function anotable(p, c, k, dados, servido) {
    if (c === 3 && !servido) return 0;
    const v = puntaje(k, dados);
    return admite(p, c, k, v) ? v : 0;
  }
  function anotar(p, c, k, valor) {
    const nueva = p.slice();
    nueva[c * 13 + k] = PRIMERA[k] + POSIBLES[k].indexOf(valor);
    return nueva;
  }

  // --- La red ---
  let red = null;
  function leerRed(modelo) {
    const texto = atob(modelo.pesos), n = texto.length / 2;
    const todos = new Float32Array(n);
    for (let i = 0; i < n; i++) { // números de 16 bits
      const x = texto.charCodeAt(2 * i) | (texto.charCodeAt(2 * i + 1) << 8);
      const e = (x >> 10) & 31, f = x & 1023;
      todos[i] = (x >> 15 ? -1 : 1) * (e ? 2 ** (e - 15) * (1 + f / 1024) : 2 ** -14 * (f / 1024));
    }
    red = { dims: modelo.dims };
    let i = 0;
    for (const [nombre, largo] of modelo.partes) red[nombre] = todos.subarray(i, (i += largo));
  }
  const relu = (x) => (x > 0 ? x : 0);

  function primeraCapa(p, c) {
    const D = red.dims[0], z = red.b.slice(c * D, (c + 1) * D);
    for (let k = 0; k < 13; k++) {
      const r = p[c * 13 + k];
      if (r < 0) continue;
      const base = (c * RANURAS + r) * D;
      for (let i = 0; i < D; i++) z[i] += red.tabla[base + i];
    }
    return z;
  }
  /** Lo que aporta una columna al conjunto. */
  function parte(c, z, extra, salida) {
    const [D, E, J] = red.dims, resumen = new Float32Array(E);
    for (let e = 0; e < E; e++) resumen[e] = red.bc[c * E + e];
    for (let i = 0; i < D; i++) {
      const a = extra < 0 ? z[i] : z[i] + red.tabla[extra + i];
      if (a <= 0) continue;
      const base = (c * D + i) * E;
      for (let e = 0; e < E; e++) resumen[e] += a * red.wc[base + e];
    }
    for (let e = 0; e < E; e++) {
      if (resumen[e] <= 0) continue;
      const base = (c * E + e) * J;
      for (let j = 0; j < J; j++) salida[j] += resumen[e] * red.wj[base + j];
    }
  }
  function cola(h) {
    const [, , J, F] = red.dims;
    let v = red.b4[0] + red.bdir[0];
    for (let j = 0; j < J; j++) v += relu(h[j]) * red.wdir[j];
    for (let f = 0; f < F; f++) {
      let a = red.b3[f];
      for (let j = 0; j < J; j++) if (h[j] > 0) a += h[j] * red.w3[f * J + j];
      v += relu(a) * red.w4[f];
    }
    return 100 * v;
  }

  /** Cuánto vale cada anotación posible: puntos que suma + lo que la red espera después. */
  function valorar(p) {
    const J = red.dims[2], q = new Float64Array(4 * RANURAS).fill(ILEGAL);
    const zs = [0, 1, 2, 3].map((c) => primeraCapa(p, c));
    const partes = zs.map((z, c) => { const s = new Float32Array(J); parte(c, z, -1, s); return s; });
    const ultima = llenas(p) === 51;
    for (let c = 0; c < 4; c++) {
      const resto = new Float32Array(J);
      for (let j = 0; j < J; j++) resto[j] = red.bj[j] + partes.reduce((s, x, o) => (o === c ? s : s + x[j]), 0);
      const suma = sumaNumeros(p, c);
      for (const k of habilitadas(p, c)) {
        for (let a = 0; a < POSIBLES[k].length; a++) {
          const gana = POSIBLES[k][a], r = PRIMERA[k] + a;
          if (!admite(p, c, k, gana)) continue;
          let v = gana + (k < 6 && suma < 60 && suma + gana >= 60 ? 30 : 0);
          if (!ultima) {
            const h = resto.slice();
            parte(c, zs[c], (c * RANURAS + r) * red.dims[0], h);
            v += cola(h);
          }
          q[c * RANURAS + r] = v;
        }
      }
    }
    return q;
  }

  // --- El turno exacto: los 3 tiros, con todas las tiradas posibles ---
  function resolver(p) {
    const q = valorar(p);
    let tachar = ILEGAL;
    for (let c = 0; c < 4; c++) for (const k of PRIMERA) tachar = Math.max(tachar, q[c * RANURAS + k]);
    const normal = new Float64Array(252).fill(tachar), servida = new Float64Array(252);
    for (let d = 0; d < 252; d++) {
      let s = ILEGAL;
      for (let k = 0; k < 13; k++) {
        const r = MAPA[k][d];
        if (r < 0) continue;
        normal[d] = Math.max(normal[d], q[r], q[RANURAS + r], q[2 * RANURAS + r]);
        s = Math.max(s, q[3 * RANURAS + r]);
      }
      servida[d] = Math.max(s, normal[d]);
    }
    const esperado = (serv, norm) => LLEGA.map((llega, g) => {
      const v = g ? norm : serv; // no guardar nada es un tiro servido
      let e = 0;
      for (const [d, prob] of llega) e += prob * v[d];
      return e;
    });
    const mejor = (e) => { // de cada tirada, el valor de su mejor forma de guardar
      const m = new Float64Array(462);
      m[0] = e[0];
      for (let g = 1; g < 462; g++) {
        let v = g < N_GUARDADOS ? e[g] : ILEGAL;
        for (const h of SOLTAR[g]) v = Math.max(v, m[h]);
        m[g] = v;
      }
      return m.subarray(N_GUARDADOS);
    };
    const guardar3 = esperado(servida, normal), seguir = mejor(guardar3);
    const guardar2 = esperado(servida.map((v, d) => Math.max(v, seguir[d])), normal.map((v, d) => Math.max(v, seguir[d])));
    const seguir1 = mejor(guardar2);
    let valor = 0;
    for (const [d, prob] of LLEGA[0]) valor += prob * Math.max(servida[d], seguir1[d]);
    return { q, guardar: [guardar2, guardar3], valor };
  }

  /** Las jugadas posibles con esos dados, de la mejor a la peor, con el puntaje final que espera. */
  function opciones(p, tablas, dados, tiro, servido) {
    const ya = total(p), lista = [];
    for (let c = 0; c < 4; c++) {
      for (const k of habilitadas(p, c)) {
        const v = anotable(p, c, k, dados, servido);
        for (const gana of v ? [v, 0] : [0]) {
          const r = PRIMERA[k] + POSIBLES[k].indexOf(gana);
          lista.push({ tipo: "anotar", c, k, puntos: gana, valor: ya + tablas.q[c * RANURAS + r] });
        }
      }
    }
    if (tiro < 3) {
      const vistos = new Set(), orden = [...dados].sort();
      for (let m = 0; m < 31; m++) {
        const guarda = orden.filter((_, i) => (m >> i) & 1), clave = guarda.join("");
        if (vistos.has(clave)) continue;
        vistos.add(clave);
        lista.push({ tipo: "tirar", guarda, valor: ya + tablas.guardar[tiro - 1][INDICE_GUARDADO.get(clave)] });
      }
    }
    return lista.sort((a, b) => b.valor - a.valor);
  }

  return { COLUMNAS, CATEGORIAS, leerRed, vacia, puntos, sumaNumeros, subtotal, total, llenas, habilitadas, puntaje, anotable, anotar, resolver, opciones };
})();
if (typeof module !== "undefined") module.exports = Cerebro;
