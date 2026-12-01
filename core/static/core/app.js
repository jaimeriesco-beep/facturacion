// Buscador de cliente: escribe el RUT (con o sin puntos y guion) o parte del nombre.
(function () {
  const selector = document.getElementById("id_cliente");
  if (!selector) return;
  const todas = [...selector.options].map((o) => ({ valor: o.value, texto: o.text }));
  const simple = (t) => t.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
  const soloRut = (t) => t.replace(/[.\-\s]/g, "").toLowerCase();
  const buscador = document.createElement("input");
  buscador.type = "search";
  buscador.placeholder = "Buscar por RUT o nombre";
  buscador.autocomplete = "off";
  buscador.style.marginBottom = "6px";
  selector.parentNode.insertBefore(buscador, selector);
  const aviso = document.createElement("div");
  aviso.className = "ayuda";
  selector.parentNode.insertBefore(aviso, selector.nextSibling);

  buscador.addEventListener("input", () => {
    const texto = buscador.value.trim();
    const elegido = selector.value;
    const porRut = /\d/.test(texto) ? soloRut(texto) : null;
    const calzan = todas.filter((o) => !o.valor || !texto || simple(o.texto).includes(simple(texto))
      || (porRut && soloRut(o.texto).includes(porRut)));
    selector.innerHTML = "";
    calzan.forEach((o) => selector.add(new Option(o.texto, o.valor)));
    const reales = calzan.filter((o) => o.valor);
    if (texto && reales.length === 1) selector.value = reales[0].valor;       // calce único: queda cargado
    else if (reales.some((o) => o.valor === elegido)) selector.value = elegido;
    else selector.value = "";
    aviso.textContent = !texto ? "" : reales.length === 0 ? "Ningún cliente guardado calza con esa búsqueda."
      : reales.length === 1 ? "Cliente cargado." : reales.length + " clientes calzan: elige uno de la lista.";
  });
  buscador.addEventListener("keydown", (e) => { if (e.key === "Enter") e.preventDefault(); });
})();

// Editor de líneas de detalle: agregar filas, autocompletar desde el producto y totales en vivo.
(function () {
  const tabla = document.querySelector("#lineas");
  if (!tabla) return;
  const cuerpo = tabla.querySelector("tbody");
  const total = document.querySelector('input[name$="-TOTAL_FORMS"]');
  const productos = JSON.parse(document.getElementById("productos-js").textContent);
  const soloExento = tabla.dataset.soloExento === "1";
  const iva = Number(tabla.dataset.iva);
  const pesos = (n) => "$" + Math.round(n).toLocaleString("es-CL");
  // Igual que en el servidor: coma decimal; el punto solo separa miles (1.250,5).
  function leer(texto) {
    let t = (texto || "").replace(/\s/g, "");
    if (!t) return 0;
    if (t.includes(".")) {
      const grupos = t.split(",")[0].replace("-", "").split(".");
      if (!/^\d{1,3}$/.test(grupos[0]) || !grupos.slice(1).every((g) => /^\d{3}$/.test(g))) return NaN;
      t = t.replace(/\./g, "");
    }
    if (!/^-?\d*,?\d*$/.test(t)) return NaN;
    return Number(t.replace(",", "."));
  }
  // Redondeo legal a pesos enteros (50 centavos o más sube), sin el ruido de los decimales binarios.
  const pesoEntero = (n) => Math.round(Number(n.toFixed(6)));
  const campo = (fila, nombre) => fila.querySelector(`[name$="-${nombre}"]`);

  function recalcular() {
    let neto = 0, exento = 0;
    cuerpo.querySelectorAll("tr").forEach((fila) => {
      const borrar = campo(fila, "DELETE");
      if (borrar && borrar.checked) return;
      const valores = ["cantidad", "precio", "descuento"].map((n) => {
        const casilla = campo(fila, n), v = leer(casilla.value);
        casilla.classList.toggle("invalido", Number.isNaN(v));
        return Number.isNaN(v) ? 0 : v;
      });
      const monto = pesoEntero(valores[0] * valores[1] * (100 - valores[2]) / 100);
      if (soloExento || campo(fila, "exento").checked) exento += monto; else neto += monto;
    });
    const impuesto = Math.round(neto * iva / 100);
    document.getElementById("t-neto").textContent = pesos(neto);
    document.getElementById("t-exento").textContent = pesos(exento);
    document.getElementById("t-iva").textContent = pesos(impuesto);
    document.getElementById("t-total").textContent = pesos(neto + exento + impuesto);
  }

  cuerpo.addEventListener("change", (e) => {
    if (e.target.name && e.target.name.endsWith("-producto")) {
      const p = productos[e.target.value];
      if (p) {
        const fila = e.target.closest("tr");
        campo(fila, "descripcion").value = p.descripcion;
        campo(fila, "precio").value = p.precio;
        campo(fila, "exento").checked = p.exento || soloExento;
      }
    }
    recalcular();
  });
  cuerpo.addEventListener("input", recalcular);
  // Basurero de cada línea: la marca para eliminar al guardar y la saca de la vista.
  cuerpo.addEventListener("click", (e) => {
    const boton = e.target.closest(".quitar-linea");
    if (!boton) return;
    const fila = boton.closest("tr");
    campo(fila, "DELETE").checked = true;
    fila.hidden = true;
    recalcular();
  });

  document.getElementById("agregar-linea").addEventListener("click", () => {
    const html = document.getElementById("linea-vacia").innerHTML
      .replace(/__prefix__/g, total.value);
    cuerpo.insertAdjacentHTML("beforeend", html);
    total.value = Number(total.value) + 1;
  });
  recalcular();
})();

// Casillas numéricas: un punto usado como decimal (14.5) se cambia por coma (14,5) al salir.
document.addEventListener("focusout", (e) => {
  const c = e.target;
  if (!c.matches || !c.matches("input[data-decimal]")) return;
  const v = c.value.trim();
  if (/^-?\d+\.\d+$/.test(v) && !/^-?\d{1,3}(\.\d{3})+$/.test(v)) {
    c.value = v.replace(".", ",");
    c.dispatchEvent(new Event("input", { bubbles: true }));
  }
});


// Menú de perfil: se cierra al hacer clic fuera o con Escape.
(function () {
  const menu = document.querySelector(".menu-perfil");
  if (!menu) return;
  document.addEventListener("click", (e) => { if (menu.open && !menu.contains(e.target)) menu.open = false; });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") menu.open = false; });
})();


// Menú lateral: cada grupo abre sus subcategorías en un panel a la derecha (en el celular, hacia abajo).
(function () {
  const grupos = [...document.querySelectorAll("[data-grupo]")];
  if (!grupos.length) return;
  const escritorio = () => matchMedia("(min-width: 901px)").matches;
  let espera;
  function abrir(g) {
    grupos.forEach((o) => { if (o !== g) cerrar(o); });
    g.classList.add("abierto");
    g.querySelector(".grupo-boton").setAttribute("aria-expanded", "true");
  }
  function cerrar(g) {
    g.classList.remove("abierto");
    g.querySelector(".grupo-boton").setAttribute("aria-expanded", "false");
  }
  grupos.forEach((g) => {
    const boton = g.querySelector(".grupo-boton");
    boton.addEventListener("click", () => (g.classList.contains("abierto") ? cerrar(g) : abrir(g)));
    g.addEventListener("mouseenter", () => {
      if (!escritorio()) return;
      clearTimeout(espera);
      // Si ya hay otro panel abierto, se espera un instante: así se puede cruzar en diagonal
      // por encima de otras categorías camino al panel sin que cambie.
      const otro = grupos.some((o) => o !== g && o.classList.contains("abierto"));
      if (otro) espera = setTimeout(() => abrir(g), 260);
      else abrir(g);
    });
    g.addEventListener("mouseleave", () => {
      if (!escritorio()) return;
      clearTimeout(espera);
      espera = setTimeout(() => cerrar(g), 260);
    });
    g.querySelector(".submenu").addEventListener("keydown", (e) => { if (e.key === "Escape") { cerrar(g); boton.focus(); } });
  });
  document.addEventListener("click", (e) => { if (escritorio() && !e.target.closest("[data-grupo]")) grupos.forEach(cerrar); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") grupos.forEach(cerrar); });
  // En el celular, el grupo de la página actual parte abierto.
  if (!escritorio()) grupos.filter((g) => g.classList.contains("actual")).forEach(abrir);
})();

// Subir varios archivos: zona para arrastrar, se pueden agregar archivos en varias tandas
// (incluso de carpetas distintas) y quitar los que sobran antes de subir.
(function () {
  document.querySelectorAll('input[type="file"][multiple]').forEach((input) => {
    if (typeof DataTransfer === "undefined") return;
    const elegidos = new DataTransfer();
    const zona = document.createElement("div");
    zona.className = "zona-archivos";
    zona.innerHTML = '<p><strong>Arrastra aquí los archivos</strong> o <button type="button" class="chico">Elegir archivos</button></p>' +
      '<p class="ayuda">Puedes agregar varios, en una o en varias tandas.</p><ul class="lista-archivos"></ul>';
    input.classList.add("input-oculto");
    input.required = false;
    input.after(zona);
    const lista = zona.querySelector(".lista-archivos");
    const tamano = (b) => b > 1048576 ? (b / 1048576).toFixed(1).replace(".", ",") + " MB" : Math.max(1, Math.round(b / 1024)) + " KB";
    const pintar = () => {
      input.files = elegidos.files;
      lista.innerHTML = "";
      Array.from(elegidos.files).forEach((f, i) => {
        const li = document.createElement("li");
        li.innerHTML = '<span class="nombre"></span><span class="suave"></span><button type="button" class="icono-accion" aria-label="Quitar">✕</button>';
        li.querySelector(".nombre").textContent = f.name;
        li.querySelector(".suave").textContent = tamano(f.size);
        li.querySelector("button").addEventListener("click", () => { elegidos.items.remove(i); pintar(); });
        lista.appendChild(li);
      });
      zona.classList.toggle("con-archivos", elegidos.files.length > 0);
      const boton = input.form && input.form.querySelector('button[type="submit"].primario');
      if (boton) {
        boton.dataset.texto = boton.dataset.texto || boton.textContent;
        const n = elegidos.files.length;
        boton.textContent = n > 1 ? `${boton.dataset.texto} (${n} archivos)` : boton.dataset.texto;
      }
    };
    const agregar = (archivos) => {
      const ya = new Set(Array.from(elegidos.files).map((f) => f.name + f.size));
      Array.from(archivos).forEach((f) => { if (!ya.has(f.name + f.size)) elegidos.items.add(f); });
      pintar();
    };
    zona.querySelector("button").addEventListener("click", () => {
      const tanda = document.createElement("input");
      tanda.type = "file"; tanda.multiple = true; tanda.accept = input.accept;
      tanda.className = "input-oculto";
      // Dentro de la página: Safari no siempre avisa la elección si el selector no está en el documento.
      zona.appendChild(tanda);
      tanda.addEventListener("change", () => { agregar(tanda.files); tanda.remove(); });
      tanda.click();
    });
    ["dragenter", "dragover"].forEach((ev) => zona.addEventListener(ev, (e) => { e.preventDefault(); zona.classList.add("encima"); }));
    ["dragleave", "drop"].forEach((ev) => zona.addEventListener(ev, () => zona.classList.remove("encima")));
    zona.addEventListener("drop", (e) => { e.preventDefault(); agregar(e.dataTransfer.files); });
    if (input.form) input.form.addEventListener("submit", (e) => {
      if (!elegidos.files.length) { e.preventDefault(); zona.classList.add("falta"); }
    });
  });
})();
