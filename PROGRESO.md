# Progreso del plano (por si me cortan)

- [x] Paso 0: carpeta vacía, se empieza de cero (27-11-2026).
- [x] Paso 1: leí conocimiento/INDICE.md y los temas 05, 12, 16; planos turnos-whatsapp (whatsapp.py, app.py,
      almacen.py, config.py, simulador) y mercadopago-pagos (mercadopago.py, firma.py). Doc oficial de Meta
      (mensaje `order`, multi-product) y de Mercado Pago (crear preferencia). APRENDIZAJE.md escrito.
- [x] Paso 2: construir (paquete `ventas/`: whatsapp, config, negocio, catalogo, almacen, pagos, firma_mp, avisos,
      tienda, chat, servicios, app). catalogo.csv y negocio.json de ejemplo (uniformes escolares + libros).
- [x] Paso 3: 138 pruebas pasando; demo.py (~1 s) y ventas/simulador.py.
- [x] Paso 4: relectura (5 bugs arreglados, tests/test_revision.py), revisar_entrega.py (solo marcaba un valor de
      prueba y la falta de README), servidor real en :8791 con 4 pedidos OK (apagado), instalación limpia en
      salidas/instalacion-limpia: 143 pasan, demo 1,3 s.
- [x] Paso 5: README, PLANO.json, ESTADO.json, LICENSE, .gitignore, .env.example, Procfile. revisar_entrega.py:
      "sin problemas".
- [x] Paso 6: git init -b main, identidad local markbackend, commit y remote origin (sin push).

## Revisión (27-11-2026, revisor externo)

**Instalación limpia**: `git clone` del commit en `salidas/revision`, venv nuevo y `pip install -r requirements.txt`
siguiendo el README tal cual. 143 pruebas pasan, `demo.py` anda. Servidor real con uvicorn y `.env` armado como dice
el README (ADMIN_CLAVE + MODO_DEMO=si): compra por `/demo/chat` con búsqueda "buso", retiro, link, aprobación en
`/pago-simulado`, API con Bearer (con Basic da 401, como debe), cambio a enviado, panel 401 sin clave y 200 con clave,
webhook sin firma 401. Los pasos del README funcionaron; no hubo que cambiar instrucciones de instalación.

**Bugs encontrados** (cada uno con su prueba en `tests/test_revision3.py`, escrita antes del arreglo y fallando):

1. Pago devuelto, con contracargo o en disputa (`refunded`, `charged_back`, `in_mediation`) de un pedido ya pagado:
   se trataba como "pendiente" y el pedido seguía pagado sin marca (el dueño podía despachar sin cobrar). Ahora queda
   "para revisar" y se avisa al dueño una sola vez aunque el aviso se repita (`Almacen.marcar_revisar`).
2. Pago en efectivo acreditado después de que la tarea periódica canceló el pedido por vencimiento: quedaba "para
   revisar" aunque el cliente pagó a tiempo. Ahora se acepta y descuenta stock (con "falta stock" si no alcanza). Un
   pedido cancelado por el dueño sigue rechazando el pago (prueba de control), y un monto distinto no lo revive.
3. Pedido de retiro marcado "enviado / listo": en "mis pedidos", el panel y la plantilla decía "Enviado". Ahora
   "Listo para retirar" (`tienda.texto_estado`).
4. Producto cuyo nombre no tiene letras ni números (ej. "★★★"): quedaba con id vacío y su opción no abría nada.
   Ahora es error de fila con su número.
5. `GET /admin/api/pedidos?estado=&antes_de=` (como lo documenta el README y lo arma n8n) respondía 422.
6. `Avisos.enviados_webhook` guardaba cada aviso en memoria para siempre: ahora los últimos 100.

**Contra la doc oficial** (Meta, Mercado Pago y Google, vigente al 27-11-2026): ver la sección "Revisión externa" de
APRENDIZAJE.md. Se corrigió el README: permisos del usuario del sistema (`business_management` y asignarlo a la WABA),
detalle del cobro de mensajes de servicio, BSUID (usuarios sin teléfono) y "Publicar en la web" de Google Sheets
como alternativa documentada.

**Pruebas**: antes 143 pasan; después 153 pasan, 0 fallan. Demo OK.

**Revisado sin cambios**: descuento atómico de stock, firmas de Meta y Mercado Pago, CSRF, escape de HTML, pedidos
ajenos por el chat, montos en centavos con Decimal, fechas UTC en la base, inyección SQL (todo parametrizado; los
`IN (...)` solo arman marcadores `?`).

**Sigue sin probar**: APIs reales de Meta y Mercado Pago (no hay cuentas), un reembolso real, catálogo de Commerce
Manager, usuarios con BSUID, Procfile en un PaaS.
