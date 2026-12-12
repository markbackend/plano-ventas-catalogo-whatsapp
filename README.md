# Bot de ventas por WhatsApp con catálogo, carrito y pedidos

Bot para vender por WhatsApp: el cliente busca o recorre el catálogo con listas y botones, elige talle y color,
arma el carrito, elige envío o retiro, recibe un link de pago y después consulta el estado de su pedido. El dueño
recibe un aviso con cada pedido pagado y los maneja desde un panel web con clave (pagado, enviado, entregado).

Usa la **API oficial de WhatsApp (Cloud API de Meta)**, no WhatsApp Web ni librerías no oficiales. El catálogo sale de
un **CSV o de una planilla de Google Sheets** que el dueño edita. El pago es **Mercado Pago Checkout Pro** (o un pago
simulado para probar).

Hecho en Python 3.12 + FastAPI + SQLite. Funciona completo sin internet ni cuentas (WhatsApp y pagos simulados), para
probarlo y adaptarlo antes de conectar el número y la cuenta reales.

## Para qué tipo de cliente

Tiendas chicas y medianas que hoy venden por WhatsApp o Instagram respondiendo a mano: indumentaria y uniformes
(talles y colores), librerías y editoriales, accesorios, cosmética, productos de almacén, artesanías. Sirve cuando el
cliente tiene entre 10 y unos pocos cientos de productos y quiere dejar de pasar precios y datos de pago uno por uno.

Pedidos reales de Workana que cubre:

- "Bot de ventas de libros por WhatsApp con catálogo"
- "Uniformes escolares: que los padres pidan por WhatsApp eligiendo talle"
- "Automatizar las compras que llegan por Instagram y WhatsApp con link de pago"
- "Catálogo en WhatsApp conectado a mi planilla de stock"

## Qué hace

- **Catálogo desde CSV o Google Sheets**: una fila por variante (talle/color) con precio, stock, foto y descripción.
  Se lee por nombre de columna (acepta "Código", "Talla", "Imagen", "Cantidad"... y precios como `$ 12.500,50`).
  Las filas con errores se informan con su número en el panel; si la planilla viene rota, **no se toca** el catálogo
  que había. Botón "Actualizar desde la planilla" en el panel y refresco automático opcional.
- **Búsqueda tolerante a errores de tipeo**: "buso" encuentra "Buzo", "remras" encuentra "Remera", "pantalom",
  "pantalón" y "PANTALON" encuentran "Pantalón deportivo". Sin acentos ni mayúsculas, con singular/plural. Cualquier
  texto que no sea un comando se toma como búsqueda.
- **Listas y botones de WhatsApp**: menú, categorías, productos (con "Ver más" cuando hay más de 10, el máximo de
  WhatsApp), foto del producto, talles y colores con stock (los agotados no aparecen; "quedan 2" cuando hay poco),
  cantidad con botones 1/2/3 o escrita.
- **Carrito**: sumar, quitar, vaciar. Siempre con precio y stock **actuales**: si algo se agotó o cambió de precio
  antes de pagar, se avisa y se ajusta.
- **Envío o retiro**: costo de envío fijo, gratis desde un monto, o retiro en el local con dirección y horario.
- **Resumen y link de pago**: el pedido se guarda con el precio del momento y recibe un link que vence (48 h por
  defecto; después se cancela solo). Doble toque en "Confirmar" no crea dos pedidos.
- **Stock**: se descuenta **solo cuando se confirma el pago**, de forma atómica (`UPDATE ... WHERE stock >= ?` dentro
  de una transacción `BEGIN IMMEDIATE`). Probado con 10 pagos simultáneos para 5 unidades: se descuentan exactamente
  5. Si dos clientes pagan la última unidad, el pago no se pierde: el segundo pedido queda pagado con la marca
  **"falta stock"** y se avisa al dueño.
- **Pagos seguros**: el pago se confirma consultando la API (nunca por la URL de vuelta). Se verifica que **monto y
  moneda** coincidan; un pago repetido no descuenta dos veces; un pago que llega para un pedido que canceló el dueño o
  que ya estaba pagado queda **"para revisar"** y se avisa. Un pago en efectivo (Rapipago, Pago Fácil) que se acredita
  después de que el pedido se canceló por vencimiento **se acepta** (el cliente pagó a tiempo). Si un pago aprobado
  después se devuelve, tiene contracargo o entra en disputa, el pedido queda "para revisar" y se avisa al dueño
  antes de que despache.
- **Aviso al dueño** por WhatsApp (con plantilla si pasaron 24 h) y/o por un webhook (n8n, Make, Zapier, Slack).
- **Pase a una persona**: el cliente escribe "persona" o "asesor" (o lo elige del menú); el bot avisa al dueño y se
  queda en silencio con ese cliente 12 h o hasta que el dueño lo "devuelva al bot" desde el panel.
- **Estados del pedido**: nuevo (esperando pago) → pagado → enviado (o "listo para retirar") → entregado, o cancelado
  (devuelve el stock). El cliente los consulta escribiendo "mis pedidos" y recibe un aviso en cada cambio, con el
  código de seguimiento si se cargó.
- **Catálogo nativo de WhatsApp (opcional)**: si el cliente ya tiene el catálogo cargado en Meta, el bot acepta los
  pedidos que se arman ahí (mensaje `order`) y los pasa al mismo carrito, **con los precios propios**, no los que
  manda el mensaje.
- **Panel /admin** con clave: pedidos filtrados por estado, detalle con historial, botones para marcar pagado
  (transferencia o efectivo), enviado con seguimiento, entregado o cancelado; catálogo con stock bajo; clientes
  esperando atención humana. También una **API JSON** con token para conectarlo a otra cosa.
- **Seguridad**: firma `X-Hub-Signature-256` de Meta y `x-signature` de Mercado Pago, dedupe de mensajes repetidos,
  límite de mensajes por minuto, CSRF en los formularios del panel, todo lo que escribe el cliente se escapa en el
  HTML, cada pedido solo lo ve su dueño (un número de pedido que llega por el chat se verifica contra el teléfono).

## Probarlo en 1 minuto (sin cuentas ni claves)

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
.venv/Scripts/python.exe demo.py
```

La demo (1-2 segundos) muestra dos clientes: búsqueda con errores de tipeo, talles, carrito, envío, link de pago,
pago aprobado con descuento de stock y aviso al dueño, pedido desde el catálogo de WhatsApp con retiro y pago
rechazado, cambio de estado desde el panel y pase a una persona.

Para chatear vos con el bot por consola (usa `datos/simulador.db`):

```powershell
.venv/Scripts/python.exe -m ventas.simulador
```

Para ver el panel con datos de prueba: copiá `.env.example` a `.env`, poné `ADMIN_CLAVE=una-clave-larga-123` y
`MODO_DEMO=si`, arrancá el servidor (abajo) y mandá mensajes con `POST /demo/chat` desde `http://127.0.0.1:8000/docs`.
Los links de pago simulados abren una página con "Aprobar pago" / "Rechazar pago".

## PRIMERA VEZ CON EL CLIENTE

Orden recomendado (unas 2-4 h repartidas en 1-3 días, casi todo esperando a Meta y Mercado Pago):

1. **Pedirle al cliente, todo junto en un solo mensaje** (15 min de él):
   - la planilla del catálogo (o permiso de lectura a su Google Sheets) y fotos con link público;
   - costo de envío, desde cuánto es gratis, dirección y horario de retiro;
   - acceso como administrador a su Business Manager (business.facebook.com) o que él haga los pasos 2 y 3
     con vos en una videollamada; el número que va a usar el bot;
   - en Mercado Pago: que cree una aplicación en "Tus integraciones" y te pase las credenciales **de prueba**;
   - el teléfono donde quiere recibir los avisos de pedidos.
2. **Meta** (30-60 min + espera): app tipo Empresa con WhatsApp, usuario del sistema con
   `whatsapp_business_messaging` y `whatsapp_business_management` asignado a la cuenta de WhatsApp, token
   permanente. Plantillas Utility si las quiere (`PLANTILLA_ESTADO_PEDIDO` con 2 variables, `PLANTILLA_AVISO_DUENO`
   con 1): la aprobación puede tardar de minutos a un día, mandarlas temprano.
3. **Completar** `.env`, `negocio.json` y el catálogo. Si algo tiene un valor absurdo (teléfono sin 549, "habilitado":
   "no", precio 4.5 en vez de "4.500", plantilla con mayúsculas...) el sistema no arranca y dice el valor exacto a
   poner ("Arreglo: poné ...").
4. **Correr el verificador** (solo lectura, no manda nada):

   ```powershell
   .venv/Scripts/python.exe -m ventas.verificar
   ```

   Revisa el número, el token (permisos y vencimiento), las plantillas (existen en el idioma, aprobadas, cantidad
   de variables), que la app reciba los mensajes de la cuenta, la cuenta de Mercado Pago (y que la moneda coincida)
   y, si el servidor ya está publicado, `/salud` y el webhook. Cada FALTA trae el paso exacto. Repetir hasta que no
   quede ninguna.
5. **Publicar** (túnel o servidor con https), registrar el webhook en Meta, volver a correr el verificador y hacer
   una compra completa con el número de prueba y una tarjeta de prueba de Mercado Pago (30 min).
6. Recién ahí: número real, credenciales de producción de Mercado Pago y mostrarle el panel.

Si Meta responde un error al enviar, el log dice qué significa y qué hacer (códigos 190, 100, 131030, 131047,
132000, 132001, etc.).

## Instalar y configurar

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
copy .env.example .env      # y completarlo
.venv/Scripts/python.exe -m uvicorn ventas.app:crear_app_por_defecto --factory --port 8000
```

Panel: `http://127.0.0.1:8000/admin` (usuario cualquiera, clave `ADMIN_CLAVE`). Documentación de la API:
`http://127.0.0.1:8000/docs`. Al arrancar, el log dice qué falta configurar (también `GET /salud`).

Variables principales (todas explicadas en `.env.example`):

| Variable | Para qué |
|---|---|
| `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID` | Enviar mensajes. Sin ellos el bot responde solo en el log. |
| `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN` | Validar los avisos de Meta y registrar el webhook. |
| `CATALOGO_ORIGEN` | `catalogo.csv` o el link de la planilla de Google. |
| `PAGOS_MODO` | `simulado` (no cobra) o `mercadopago`. |
| `MP_ACCESS_TOKEN`, `MP_WEBHOOK_SECRET`, `URL_PUBLICA` | Mercado Pago real (URL pública https). |
| `DUENO_TELEFONO`, `AVISO_WEBHOOK_URL` | Dónde le llegan los avisos al dueño. |
| `ADMIN_CLAVE` | Clave del panel (12 caracteres o más). |

### negocio.json

```json
{
  "nombre": "Uniformes Escuela Modelo",
  "moneda": "ARS",
  "envio": {"habilitado": true, "costo": "4.500", "gratis_desde": "80.000", "detalle": "CABA y GBA, 48 a 72 h"},
  "retiro": {"habilitado": true, "direccion": "Av. Siempreviva 742, CABA", "horario": "lunes a viernes de 10 a 18"},
  "atencion_humana": "lunes a viernes de 9 a 18",
  "bienvenida": ""
}
```

`gratis_desde: 0` = el envío nunca es gratis. Se puede deshabilitar envío o retiro (no los dos). `bienvenida` vacío
usa "Hola {nombre}! Soy el asistente de ventas de {negocio}".

### Catálogo (CSV o Google Sheets)

Una fila por variante. Obligatorias: `sku`, `producto`, `precio`. Opcionales: `categoria`, `talle`, `color`,
`variante`, `stock` (vacío = 0), `foto` (link https público), `descripcion`, `activo` (`no` la oculta).

```csv
sku,producto,categoria,talle,color,precio,stock,foto,descripcion,activo
REM-AZ-10,Remera escolar,Remeras,10,Azul,"12.500",8,https://.../remera.jpg,Algodón peinado,si
REM-AZ-12,Remera escolar,Remeras,12,Azul,"13.200",2,,,si
```

- Las filas con el mismo `producto` forman un producto con varias variantes. La foto y la descripción se toman de la
  primera fila que las tenga.
- **Google Sheets**: compartir la planilla como "cualquiera con el enlace puede ver" y poner el link en
  `CATALOGO_ORIGEN` (sirve el link de edición, con `#gid=` si es otra pestaña). Se descarga como CSV. También sirve
  el link de "Archivo > Compartir > Publicar en la web" en formato CSV (`.../pub?output=csv`), que sí está
  documentado por Google.
- **Stock y planilla**: al resincronizar se aplica la **diferencia** con lo que decía la planilla la vez anterior.
  Si la planilla decía 10 y el bot vendió 3, el stock queda en 7 aunque la planilla siga diciendo 10; si el dueño la
  sube a 15, queda en 12. Así las ventas no se pierden al resincronizar.
- Lo que desaparece de la planilla se **desactiva** (no se borra: hay pedidos que lo nombran).
- Las fotos tienen que ser links https públicos (Meta las descarga). Las de `catalogo.csv` son de ejemplo.

## Mercado Pago

Con `PAGOS_MODO=mercadopago`, cada pedido crea una **preferencia de Checkout Pro** (`POST /checkout/preferences`)
con los productos, el envío, `external_reference` (una referencia aleatoria del pedido, no adivinable),
`notification_url = URL_PUBLICA/pagos/webhook`, vencimiento y clave de idempotencia. El link que recibe el cliente
es el `init_point`.

Cuando Mercado Pago avisa al webhook: se valida la firma `x-signature` (con `MP_WEBHOOK_SECRET`, rechazando avisos
de más de 10 minutos), se **consulta el pago** con `GET /v1/payments/{id}` y se usa lo que dice la API. Si la API no
responde, el webhook contesta 503 para que Mercado Pago reintente.

Pasos en la cuenta del cliente: crear una aplicación en "Tus integraciones", copiar el access token (primero el de
**prueba**), configurar Webhooks con la URL `https://<dominio>/pagos/webhook`, evento "Pagos", y copiar la clave
secreta a `MP_WEBHOOK_SECRET`. Probar con usuarios y tarjetas de prueba antes de pasar a producción.

### Conectarlo con plano-mercadopago-pagos

Si el cliente ya usa (o quiere) el servicio de pagos de `plano-mercadopago-pagos` (reembolsos, avisos por email,
varios orígenes de venta), este bot puede delegarle los cobros:

1. Escribir una clase `PagosPorServicio` en `ventas/pagos.py` con la misma interfaz que `PagosMercadoPago`:
   `crear_link(pedido, items, vence)` llama al endpoint de órdenes de ese servicio (con `pedido["referencia"]` como
   referencia y los ítems en centavos) y devuelve su link; `consultar(pago_id)` consulta la orden/pago en ese
   servicio.
2. En `plano-mercadopago-pagos`, configurar su aviso por webhook para que, al aprobarse un pago, llame a un endpoint
   nuevo de este bot (por ejemplo `POST /pagos/aviso-servicio` con un secreto compartido en un encabezado) que
   ejecute `tienda.procesar_pago(...)`. La regla no cambia: con el id recibido se consulta el estado, no se confía en
   el cuerpo del aviso.
3. Elegirlo en `servicios.py` con `PAGOS_MODO=servicio`.

Son 2-4 horas. Conviene cuando hay más de un canal de venta (web + WhatsApp) cobrando contra la misma cuenta; para
solo WhatsApp alcanza con el modo `mercadopago` de este plano.

## WhatsApp (Meta)

1. En developers.facebook.com: app de tipo "Empresa" con el producto WhatsApp. Al principio sirve el número de
   prueba de Meta (solo manda a los destinatarios que se agregan y verifican en esa pantalla).
2. Token permanente: usuario del sistema en la configuración del negocio con permisos `whatsapp_business_messaging`,
   `whatsapp_business_management` y `business_management`, **asignado a la cuenta de WhatsApp (WABA)** (si no, Meta
   responde error 200). El token de la pantalla "API Setup" vence en horas.
3. Webhook: URL `https://<dominio>/webhook`, token de verificación = `WHATSAPP_VERIFY_TOKEN`, suscribirse a
   `messages`.
4. Plantillas (opcionales, categoría Utility): `PLANTILLA_ESTADO_PEDIDO` con 2 variables (número y estado, ej. "Tu
   pedido #{{1}} cambió de estado: {{2}}. Gracias por tu compra.") y `PLANTILLA_AVISO_DUENO` con 1 variable. Se usan
   solo si pasaron más de 24 h desde el último mensaje de esa persona (error 131047).
5. Costos: Meta cobra por mensaje. Desde el 1-oct-2026 también los mensajes de servicio (1.000 gratis por número por
   mes; sin medio de pago cargado, Meta deja de entregarlos). Un bot de ventas manda varias listas por compra: hay que
   decírselo al cliente.

## Endpoints

| Método y ruta | Qué hace |
|---|---|
| `GET /salud` | Estado, modo de WhatsApp y de pagos, cantidad de productos. |
| `GET /webhook` | Verificación de Meta (`hub.challenge`). |
| `POST /webhook` | Mensajes de WhatsApp (firma obligatoria). Responde 200 y procesa en segundo plano. |
| `POST /pagos/webhook` | Avisos de Mercado Pago (firma obligatoria, solo en modo `mercadopago`). |
| `GET /pago/resultado` | Adonde vuelve el comprador. No confirma nada. |
| `GET/POST /pago-simulado/{ref}` | Pago de prueba (solo en modo `simulado`; con WhatsApp real pide la clave del panel). |
| `GET /admin/pedidos`, `/admin/pedidos/{id}`, `/admin/catalogo`, `/admin/atencion` | Panel (Basic: cualquier usuario + `ADMIN_CLAVE`). |
| `GET /admin/api/pedidos?estado=&antes_de=&limite=` | Pedidos en JSON, del más nuevo al más viejo, paginado por id. |
| `GET /admin/api/pedidos/{id}` | Detalle con renglones e historial. |
| `POST /admin/api/pedidos/{id}/estado` | `{"estado": "pagado|enviado|entregado|cancelado", "seguimiento": "", "avisar_cliente": true}` |
| `POST /admin/api/catalogo/sincronizar` | Vuelve a leer el CSV o la planilla. |
| `POST /demo/chat` | Solo con `MODO_DEMO=si`: chatear sin WhatsApp. |

La API JSON usa `Authorization: Bearer <ADMIN_CLAVE>` (no acepta Basic, para que un formulario de otro sitio no
pueda usarla con la clave guardada en el navegador).

## Pruebas

```powershell
.venv/Scripts/python.exe -m pytest
```

202 pruebas, sin internet (base SQLite temporal, reloj inyectado, WhatsApp falso que valida los límites de Meta en
cada mensaje, Mercado Pago y Google Sheets con `httpx.MockTransport`):

- `test_catalogo.py`: precios en formato argentino, CSV con sinónimos, `;`, cp1252 y BOM, errores por fila, Google
  Sheets (link, 404, planilla privada, más de 3 MB, sin red), stock por diferencia, búsqueda con 14 consultas
  (errores de tipeo, acentos, plurales, mayúsculas).
- `test_chat.py`: flujo completo, paginación, stock insuficiente, carrito que cambió, precios que cambiaron, pedidos
  ajenos, pase a persona, mensajes repetidos, límite por minuto, opciones manipuladas, mensaje `order`, 8 clientes a
  la vez.
- `test_pagos.py`: descuento atómico (10 pagos simultáneos, stock 5), webhook repetido, monto distinto, pago de
  cancelado, falta de stock, estados y avisos (con plantilla fuera de las 24 h), vencimientos, preferencia de Mercado
  Pago con el formato de la doc, errores 404/500/timeout.
- `test_app.py`: firmas de Meta y Mercado Pago (inválida, vieja, cuerpo cambiado), 413, 503 para que reintente, panel
  con clave y CSRF, XSS escapado, API paginada, mass assignment rechazado.
- `test_whatsapp.py`: el ejemplo oficial del mensaje `order`, límites de listas y botones, 429 con `Retry-After`,
  131047.
- `test_revision.py`: los bugs de la segunda vuelta.
- `test_primera_vez.py`: usuarios sin teléfono (BSUID: lectura, envío con `recipient`, compra completa por el
  webhook, panel), errores de Meta explicados, el verificador con respuestas de error reales de Meta (190, 100, token
  sin permiso o temporal, plantillas en otro idioma / pendientes / con otra cantidad de variables, app no suscrita,
  Mercado Pago 401 y de otro país) y la validación de `negocio.json`, catálogo y `.env` con el valor exacto a poner.
- `test_revision3.py`: los de la revisión externa (reembolso/contracargo/disputa, pago acreditado después del
  vencimiento, "listo para retirar", producto sin nombre válido, filtros vacíos de la API, memoria de los avisos).

## Desplegar

- Necesita **HTTPS público** (Meta y Mercado Pago no mandan avisos a http ni a localhost). Para probar con el número
  de prueba: un túnel (cloudflared o ngrok) a `localhost:8000`.
- PaaS (Render, Railway, Fly.io): incluye `Procfile` (`uvicorn ... --host 0.0.0.0 --port $PORT`). **Disco
  persistente** para `datos/` (SQLite) y un plan que **no se duerma** (si el servidor duerme, se pierden avisos).
- VPS: `uvicorn` detrás de Caddy o nginx con systemd. Una sola instancia (SQLite).
- Backup diario de `datos/ventas.db` fuera del servidor (`sqlite3 ventas.db ".backup copia.db"`).
- La tarea que cancela pedidos vencidos y refresca el catálogo corre dentro del servidor cada 5 minutos.

## Estructura

```
ventas/
  app.py          servidor, webhooks, panel /admin y API JSON
  chat.py         la conversación (pantallas, opciones, estados de la charla)
  tienda.py       reglas: buscar, carrito, pedido, pagos, estados, avisos
  catalogo.py     lectura del CSV / Google Sheets y búsqueda con errores de tipeo
  almacen.py      SQLite: productos, variantes, carritos, pedidos, historial
  pagos.py        PagosSimulados y PagosMercadoPago (misma interfaz)
  firma_mp.py     firma x-signature de Mercado Pago (de plano-mercadopago-pagos)
  whatsapp.py     Cloud API: avisos, firma, envíos (de plano-turnos-whatsapp, con imagen y order)
  avisos.py       avisos al dueño y al cliente (texto, plantilla o webhook)
  negocio.py      negocio.json y dinero (centavos, precios argentinos)
  config.py       variables de entorno
  servicios.py    arma todo (servidor, demo, simulador, pruebas)
  simulador.py    chat por consola
  verificar.py    primera conexión real: revisa el .env contra Meta y Mercado Pago (solo lectura)
catalogo.csv      catálogo de ejemplo (uniformes escolares y libros)
negocio.json      datos del negocio de ejemplo
demo.py           demo de punta a punta
tests/            202 pruebas
```

## CÓMO ADAPTARLO A UN CLIENTE

1. Copiar el plano a `trabajos/<id>/` y crear el venv (ver "Instalar"). Seguir "PRIMERA VEZ CON EL CLIENTE".
2. Pedirle el catálogo en una planilla. Ajustar los encabezados si hace falta (se aceptan sinónimos) y probarlo con
   `POST /admin/api/catalogo/sincronizar` o el botón del panel: los errores salen con número de fila.
3. Completar `negocio.json`: nombre, costo de envío y desde cuánto es gratis, dirección y horario de retiro.
4. Probar la conversación con el simulador (`python -m ventas.simulador`) con productos reales: que la búsqueda
   encuentre lo que el cliente espera (ver `PALABRAS_VACIAS` en `catalogo.py` si alguna palabra molesta).
5. Ajustar textos en `chat.py` (todos los mensajes están ahí) al tono del negocio.
6. Mercado Pago: credenciales de **prueba**, `PAGOS_MODO=mercadopago`, webhook configurado, una compra con tarjeta de
   prueba. Recién después las credenciales de producción.
7. WhatsApp: número de prueba de Meta + túnel, recorrer una compra completa; después el número real, el token
   permanente y las plantillas si las quiere.
8. Desplegar con disco persistente, `ADMIN_CLAVE` larga, `MODO_DEMO=no`, y mostrarle el panel.
9. Si pide algo de esto, cotizarlo aparte: cupones de descuento, cálculo de envío por código postal o con una API de
   correo, varias sucursales, factura electrónica (ARCA), sincronizar el stock de vuelta a la planilla, respuestas
   con IA a preguntas libres (ver `plano-chatbot-ia-whatsapp`).

## Qué preguntarle al cliente

- ¿Cuántos productos y variantes tiene? ¿Dónde lleva hoy el stock (planilla, sistema, de memoria)? ¿Quién lo
  actualiza y cada cuánto?
- ¿Ya tiene WhatsApp Business API o usa la app de WhatsApp Business en el celular? ¿Qué número quiere usar para el
  bot? (Si ese número ya está en la app, hay que revisar con él cómo se conecta a la API antes de empezar.)
- ¿Tiene cuenta de Mercado Pago a su nombre? ¿Acepta también transferencia o efectivo (se marcan a mano en el panel)?
- ¿Envíos a dónde y con qué costo? ¿Gratis desde un monto? ¿Retiro en el local, dónde y en qué horario?
- ¿Quién recibe los avisos de pedidos y en qué número? ¿Quién atiende cuando un cliente pide hablar con una persona?
- ¿Tiene fotos de los productos en algún lado público (web, Drive público, Instagram no sirve)?
- ¿Sabe que Meta cobra por mensaje? (Mostrarle la tarifa vigente de su país.)

## Qué no se probó

- **Nada contra las APIs reales**: no hay cuenta de Meta ni de Mercado Pago en este plano. WhatsApp se probó con un
  cliente falso que valida los límites de la documentación y con `httpx.MockTransport` (formato exacto de los
  envíos, 429, 131047); Mercado Pago con `MockTransport` usando el formato de la doc (preferencia, consulta del pago,
  firma). La primera vez con un cliente: número de prueba de Meta, credenciales de prueba de Mercado Pago y una
  compra completa antes de publicar.
- Las fotos de `catalogo.csv` apuntan a `example.com`: con WhatsApp real hay que poner links públicos de verdad.
- La exportación a CSV de Google Sheets (`/export?format=csv`) no es una API documentada por Google: anda con
  planillas compartidas por enlace, pero podría cambiar. La alternativa oficial (Sheets API con cuenta de servicio)
  está en `plano-google-calendar-sheets`.
- El mensaje `order` del catálogo nativo se probó con el ejemplo de la documentación de Meta, no con un catálogo real
  de Commerce Manager. Requiere que el SKU sea igual al "content ID" del producto en Meta.
- Usuarios de WhatsApp que llegan solo con nombre de usuario (sin teléfono): desde abril de 2026 Meta manda
  `from_user_id` (BSUID) y `from` puede faltar. El bot los atiende usando el BSUID como identificador y les responde
  con `"recipient": "<BSUID>"` en vez de `"to"` (formato de la doc oficial "business-scoped user IDs", consultada el
  12-12-2026; vigente desde julio de 2026). En el panel figuran como "usuario de WhatsApp US.xxx" sin link wa.me.
  Probado solo con el ejemplo de la doc. Si ese usuario después aparece con teléfono, queda como otro cliente (otro
  carrito e historial).
- `python -m ventas.verificar` se probó con respuestas que imitan la Graph API y Mercado Pago, no contra las reales.
  La revisión de permisos usa `debug_token`; si Meta no la permite con un token de usuario del sistema, sale como
  AVISO (no frena) y las plantillas se revisan poniendo `WHATSAPP_WABA_ID`.
- Reembolsos y contracargos: el bot los detecta cuando Mercado Pago avisa un cambio del pago (tema "Pagos"). Mercado
  Pago también tiene temas aparte para contracargos y reclamos que este plano no escucha: el dueño igual tiene que
  mirar su cuenta. No se probó con un reembolso real.
- Una sola instancia (SQLite). El stock no se reserva al armar el carrito (a pedido del negocio típico: se descuenta
  al pagar); por eso puede haber pedidos pagados con "falta stock" que el dueño resuelve.
- Probado en Windows 11 con Python 3.12; el `Procfile` es para Linux y no se probó en un PaaS.

## Licencia

MIT, ver `LICENSE`.
