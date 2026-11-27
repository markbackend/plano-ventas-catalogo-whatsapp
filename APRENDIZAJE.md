# Lo que aprendí para armar este plano

Investigado el 27-11-2026. Base: la guía propia (`conocimiento/`, temas 05, 12, 16 y 17), los planos
`plano-turnos-whatsapp` (revisado hoy contra la doc de Meta) y `plano-mercadopago-pagos`, y la documentación oficial
de Meta y de Mercado Pago.

## WhatsApp Cloud API (Meta)

Reutilizo el cliente del plano de turnos (`whatsapp.py`), cuyos límites se verificaron hoy en la doc oficial:

- **Listas** (https://developers.facebook.com/docs/whatsapp/cloud-api/messages/interactive-list-messages): hasta
  10 filas en total, título de fila 24 caracteres, descripción 72, id de fila 200, texto del botón 20, cuerpo 4096.
  Consecuencia: un catálogo de 40 productos se pagina (9 filas + "Ver más").
- **Botones** (https://developers.facebook.com/docs/whatsapp/cloud-api/messages/interactive-reply-buttons-messages):
  máximo 3, título 20 caracteres y únicos, id 256, cuerpo 1024.
- **Imagen con texto** (para la foto del producto): `type: "image"`, `image.link` (URL pública HTTPS) y
  `image.caption`. Meta descarga la imagen de esa URL: tiene que ser pública. El caption lo corto a 1024 por las
  dudas (no pude confirmar el máximo exacto del caption en la doc nueva).
- **Ventana de 24 h**: dentro de ella se manda cualquier mensaje; fuera, solo plantillas aprobadas. Afecta a dos
  avisos de este plano:
  1. "Tu pedido fue enviado" puede salir días después de la compra → si Meta responde el error **131047**, se usa la
     plantilla `PLANTILLA_ESTADO_PEDIDO` (si está configurada).
  2. El aviso al dueño por WhatsApp: el número del dueño tiene que haberle escrito al bot en las últimas 24 h, o se
     necesita plantilla (`PLANTILLA_AVISO_DUENO`). Por eso hay también aviso por webhook (n8n, Make, Slack) y el panel.
- **Precios**: desde el 1-oct-2026 Meta cobra también los mensajes de servicio y las plantillas utility dentro de la
  ventana (1.000 mensajes de servicio gratis por número por mes, según el plano de turnos). Un bot de ventas manda
  muchas listas: avisarle al cliente que cada conversación tiene costo y mirar la tarifa vigente de Argentina.
- **Webhook**: verificación GET con `hub.challenge`; firma `X-Hub-Signature-256` = HMAC-SHA256 del cuerpo crudo con
  el app secret, comparada como bytes con `compare_digest`; 200 rápido y procesar en segundo plano; deduplicar por
  id de mensaje (Meta reintenta).

### Catálogo nativo de WhatsApp (Commerce Manager) y mensajes `order`

Fuentes:
- https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/messages/order/
- https://developers.facebook.com/documentation/business-messaging/whatsapp/catalogs/multi-product-messages/

- Meta tiene su propio catálogo: mensajes `product_list` con hasta **30 productos** en secciones; el cliente arma
  el carrito dentro de WhatsApp y manda un mensaje `type: "order"` con
  `order.catalog_id`, `order.text` y `order.product_items[]` = `{product_retailer_id, quantity, item_price, currency}`.
  La doc dice que `item_price` es entero pero el ejemplo trae `7.99`: lo leo como decimal.
- Requiere cargar el catálogo en Commerce Manager y conectarlo al número. Los `product_list` solo se pueden mandar
  dentro de una conversación abierta (no como notificación) y el encabezado de texto es obligatorio.
- **Decisión de diseño**: el plano usa listas y botones comunes (andan sin Commerce Manager, con el catálogo en un
  CSV o en Google Sheets). Pero si el cliente ya tiene el catálogo de Meta, el plano **acepta los mensajes `order`**:
  busca cada `product_retailer_id` como SKU en su catálogo, carga el carrito con **sus** precios (nunca con
  `item_price`, que viene del usuario) y sigue con envío y pago. Para eso el SKU del CSV tiene que ser igual al
  "content ID" del producto en Meta.
- Usuarios con nombre de usuario pueden llegar sin `from` (solo `from_user_id`). Igual que en turnos, el plano los
  ignora y lo deja en el log.

## Mercado Pago (Checkout Pro)

Fuentes:
- https://www.mercadopago.com.ar/developers/es/reference/online-payments/checkout-pro-preferences/create-preference/post
- Guía `conocimiento/05-integraciones.md` y `plano-mercadopago-pagos` (89 pruebas, firma x-signature y lecciones).

- `POST https://api.mercadopago.com/checkout/preferences` con `items[]` (`id`, `title`, `quantity`, `currency_id`,
  `unit_price`), `external_reference` (mi referencia del pedido), `notification_url` (mi webhook), `back_urls`,
  `auto_return: "approved"`, `expires` y `expiration_date_to`. La respuesta trae `id`, `init_point` (link de pago) y
  `sandbox_init_point`.
- Fechas de vencimiento en el ejemplo oficial: ISO con milisegundos y zona (`2022-11-17T10:37:52.000-05:00`).
- **Confirmación**: nunca por la URL de vuelta. El webhook trae `data.id` (id del pago) → se valida la firma
  `x-signature` (`ts=...,v1=...`, HMAC-SHA256 del manifest `id:<data.id>;request-id:<x-request-id>;ts:<ts>;`) → se
  consulta `GET /v1/payments/{id}` y se usa lo que dice la API (`status`, `external_reference`,
  `transaction_amount`, `currency_id`).
- Lecciones del plano de pagos que aplico: verificar que **monto y moneda pagados coincidan** con el pedido (si no,
  no se marca pagado y se avisa al dueño); API de MP caída al procesar el aviso → **503** para que reintente; pago
  inexistente → 200 para que no reintente; un rechazo tardío no pisa un pedido ya pagado.

## Google Sheets como catálogo

- Lo más simple para el dueño: que edite una planilla. Sin API ni credenciales: con la planilla compartida como
  "cualquiera con el enlace puede ver" (o publicada), la URL `https://docs.google.com/spreadsheets/d/<ID>/export?format=csv&gid=<GID>`
  devuelve la hoja como CSV. **No es una API documentada por Google** (lo confirman foros y herramientas como
  Apify, no la doc oficial): si deja de andar, la alternativa oficial es la Sheets API v4 con cuenta de servicio
  (tema 16: 300 lecturas por minuto por proyecto, compartir la planilla con el email de la cuenta de servicio),
  como en `plano-google-calendar-sheets`.
- Sheets no es una base: el dueño mueve columnas y escribe precios como `$ 12.500,50`. El plano lee **por nombre de
  encabezado** (sin importar mayúsculas ni acentos), acepta precios en formato argentino, valida cada fila e informa
  los errores con número de fila. Si la planilla viene rota (ninguna fila válida o falla la descarga), **no toca el
  catálogo** que ya tenía.

## Reglas propias que aplico (de la guía)

- **Stock**: se descuenta **solo al confirmarse el pago**, con un `UPDATE ... SET stock = stock - ? WHERE sku = ? AND
  stock >= ?` por ítem dentro de una transacción `BEGIN IMMEDIATE` (tema 12, error 4: con leer-chequear-escribir se
  vendían 10 con stock 5). Si al pagar ya no alcanza (dos clientes pagaron la última unidad), el pago no se pierde:
  el pedido queda pagado con la marca "falta stock" y se avisa al dueño.
- **Stock y planilla**: si el dueño cambia el stock en la planilla, al sincronizar se aplica **la diferencia** contra
  el último valor importado. Así las ventas hechas por el bot no se "deshacen" al resincronizar una planilla vieja.
- **Dinero en centavos** (int); el precio se copia al pedido al confirmarlo (si después cambia, el pedido conserva el
  suyo). Los precios salen del catálogo del servidor, nunca de lo que manda el usuario.
- **Fechas en UTC** con `Z` en la base; la zona del negocio solo para mostrar.
- **Ids que vienen del chat son datos del usuario**: un pedido solo se muestra si es de ese teléfono.
- **Idempotencia**: un pedido = una preferencia (clave de idempotencia = referencia del pedido); el pago se procesa
  una sola vez aunque el webhook llegue repetido (transición de estado condicionada `WHERE estado = 'nuevo'`).

## Revisión externa (27-11-2026): contra la doc vigente

- Confirmado: límites de listas y botones, caption de imagen 1024, error 131047, Graph API v27.0 (4-nov-2026) es la
  última, cobro de mensajes de servicio desde el 1-oct-2026 con 1.000 gratis por número por mes (sin medio de pago,
  Meta deja de entregarlos), mensaje `order`, firma `X-Hub-Signature-256`, manifest de `x-signature` de Mercado Pago
  y la lista de estados de un pago (`pending`, `approved`, `authorized`, `in_process`, `in_mediation`, `rejected`,
  `cancelled`, `refunded`, `charged_back`).
- Corregido en el README: el usuario del sistema necesita también `business_management` y estar asignado a la WABA.
- `from` puede faltar (BSUID en `from_user_id` desde abril de 2026; se puede responder por BSUID desde julio de 2026).
  Sigue sin implementar.
- La regla "data.id alfanumérico en minúsculas" de la firma de Mercado Pago ya no aparece en la doc actual. Los ids de
  pago son números, así que no cambia nada para este plano.
- Los efectivos (Rapipago, Pago Fácil) tienen su propio `date_of_expiration`; si se pagan después, Mercado Pago
  devuelve la plata. Un pago iniciado antes del vencimiento de la preferencia puede acreditarse después: por eso un
  pedido cancelado POR VENCIMIENTO acepta el pago (uno cancelado por el dueño queda "para revisar").
- Reembolsos y contracargos: llegan como cambio del pago (tema "Pagos"), y además hay temas propios para contracargos
  y reclamos. El plano consulta el pago en cada aviso y marca "para revisar" si figura `refunded`, `charged_back` o
  `in_mediation`.
- Google Sheets: `/export?format=csv` sigue sin documentación oficial; "Publicar en la web" como CSV (`pub?output=csv`)
  sí está documentado y el plano lo acepta tal cual.

## Qué no pude confirmar

- Largo máximo y caracteres permitidos de `external_reference` (la página no los muestra sin desplegar atributos;
  una búsqueda indica 64 caracteres, letras, números, guiones). Uso 22 caracteres `[A-Za-z0-9_-]`.
- Si `X-Idempotency-Key` aplica a la creación de preferencias (la referencia no lo lista; el plano de pagos lo manda
  igual y no molesta).
- Si `expiration_date_to` se respeta con `expires: false` (el ejemplo oficial los combina). El plano manda
  `expires: true`.
- El endpoint `export?format=csv` de Google Sheets no está documentado oficialmente.
- Nada se probó contra las APIs reales (no hay cuentas en este plano): WhatsApp con un cliente falso y Mercado Pago
  con `httpx.MockTransport` usando el formato de la documentación.
