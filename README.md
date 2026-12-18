# Timbro para Odoo

Módulos LGPL-3 para Odoo 20.0 (Community o Enterprise) que envían las facturas de
tu negocio dominicano a Timbro y cobran con Timbro Checkout. Timbro firma cada
e-CF, lo envía a la DGII y te devuelve el XML firmado y el PDF.

| Módulo | Qué hace |
| --- | --- |
| `timbro` | Conecta tu empresa en Odoo con tu negocio en Timbro: la integración, el modo de prueba o en vivo, el webhook y la detección de copias. Lo usan `l10n_do_timbro` y `payment_timbro`. |
| `l10n_do_timbro` | Emite los e-CF desde Facturación con Timbro. |
| `l10n_do_timbro_pos` | Emite el e-CF de cada venta del punto de venta, con cualquier método de pago. |
| `l10n_do_timbro_pos_restaurant` | Conserva el cliente y el comprobante de cada cuenta al dividir una mesa. |
| `l10n_do_timbro_pos_self_order` | Imprime el e-CF en el ticket del quiosco de Odoo. |
| `payment_timbro` | Cobra facturas en línea con Timbro Checkout y reembolsa desde Odoo. No necesita facturación electrónica. |
| `payment_timbro_invoicing` | Cuando tu cliente paga en línea una factura completa que ya tiene su e-CF aceptado, cobras con Checkout el monto de ese e-CF, y el reembolso de ese pago lleva la Nota de Crédito (E34). |
| `pos_timbro` | Cobra con un QR de Checkout en el punto de venta. |
| `pos_self_order_timbro` | Cobra con un QR de Checkout en el quiosco de Odoo. |

Odoo instala `timbro` al activar `l10n_do_timbro` o `payment_timbro`, e instala
`l10n_do_fiscal` al activar `l10n_do_timbro`. Para cobrar con Checkout sin
facturación electrónica, instala `payment_timbro`. `payment_timbro_invoicing`
se instala solo cuando `l10n_do_timbro` y `payment_timbro` están instalados.
`l10n_do_timbro_pos` se instala solo, junto con `l10n_do_pos`, cuando
`point_of_sale` y `l10n_do_timbro` lo están, y no necesita Checkout.
`pos_timbro` se instala solo cuando `point_of_sale` y `payment_timbro` lo están,
`pos_self_order_timbro` cuando `pos_timbro` y `pos_self_order` lo están,
`l10n_do_timbro_pos_restaurant` cuando `l10n_do_timbro_pos` y `pos_restaurant`
lo están, y `l10n_do_timbro_pos_self_order` cuando `l10n_do_timbro_pos` y
`l10n_do_pos_self_order` lo están.

Puedes instalarlos en la base de datos de Odoo 20.0 que ya usas, con sus
clientes, diarios, impuestos y asientos confirmados; ver [Al instalar](#al-instalar).
No hay ruta de actualización desde versiones anteriores del conector.

Para los trámites con la DGII, los reportes mensuales y la operación diaria de
una empresa nueva, sigue la [guía de configuración](docs/guia-de-configuracion.md).

## Instalar

Estos módulos funcionan en **Odoo 20.0** (Community o Enterprise), en **Odoo.sh**
o en un **servidor propio**. **Odoo Online no admite módulos de terceros que
incluyan código Python.**

Para emitir facturas electrónicas (`l10n_do_timbro`), necesitas también la
localización base de [indexa-labs/odoo-dominicana](https://github.com/indexa-labs/odoo-dominicana)
en la rama `20.0`, que aporta `l10n_do_fiscal`, `l10n_do_pos` y
`l10n_do_pos_self_order`. Si solo vas a cobrar en línea o en caja con Timbro
Checkout (`payment_timbro` y `pos_timbro`) sin facturación electrónica, basta con
este repositorio.

### En Odoo.sh

1. Agrega el repositorio `https://github.com/indexa-labs/odoo-timbro.git` (rama
   `20.0`) como submódulo de Git en tu repositorio de Odoo.sh. Si vas a emitir
   e-CF, agrega también `https://github.com/indexa-labs/odoo-dominicana.git`
   (rama `20.0`).
2. Odoo.sh instala automáticamente el `requirements.txt` del submódulo
   `odoo-timbro` al construir la rama (`timbro-invoices[integration]>=0.25.0,<0.26`
   y `timbro-payments[integration]>=0.25.0,<0.26`). Si copias las carpetas
   directamente sin submódulo, agrega esas dos líneas al `requirements.txt` en
   la raíz de tu repositorio de Odoo.sh.
3. Sube los cambios a Odoo.sh, actualiza la lista de aplicaciones e instala
   **Timbro e-CF Invoicing** (`l10n_do_timbro`) o **Timbro Checkout Payments**
   (`payment_timbro`).

### En un servidor propio

1. Clona este repositorio (y `odoo-dominicana` si vas a emitir e-CF) en la ruta
   de módulos de Odoo:

   ```sh
   git clone --branch 20.0 https://github.com/indexa-labs/odoo-dominicana.git /mnt/extra-addons/odoo-dominicana
   git clone --branch 20.0 https://github.com/indexa-labs/odoo-timbro.git /mnt/extra-addons/odoo-timbro
   ```

2. Instala los SDK de Timbro desde PyPI en el entorno de Python de tu servidor de
   Odoo antes de activar los módulos:

   ```sh
   pip install -r /mnt/extra-addons/odoo-timbro/requirements.txt
   ```

3. Agrega ambas carpetas a `addons_path` en tu archivo `odoo.conf` y reinicia
   Odoo.
4. Activa el modo desarrollador, haz clic en **Actualizar lista de aplicaciones**
   e instala **Timbro e-CF Invoicing** (`l10n_do_timbro`) o **Timbro Checkout
   Payments** (`payment_timbro`).

Odoo rechaza la instalación mientras falte un paquete de Python requerido e
indica cuál falta.

## Conectar tu negocio

Cada empresa de Odoo se conecta con su negocio en Timbro como una integración.
La misma integración emite facturas electrónicas y cobra con Timbro Checkout.

1. En Portal Timbro (<https://app.timbro.do>), confirma tu negocio y sube tu
   certificado digital. El certificado solo lo subes en Timbro, nunca en Odoo.
2. En Odoo, abre **Facturación › Configuración › Ajustes › Timbro** y haz clic en
   **Conectar**. Inicia sesión en Timbro y aprueba el negocio con el RNC de tu
   empresa. Timbro te devuelve a Odoo, que queda conectado en modo de prueba:
   las facturas van al ambiente de pruebas de la DGII, sin valor fiscal, y los
   pagos con tarjeta no usan dinero real.
3. Cuando veas «Listo para facturar», confirma una factura. Si solo cobras con
   Checkout, publica el proveedor Timbro Checkout.
4. Para pasar a modo en vivo, el dueño o un administrador del negocio conecta la
   facturación en vivo de la integración en Portal Timbro, en **Ajustes ›
   Conexiones**. Luego haz clic en **Cambiar a modo en vivo** en Odoo. Con el
   modo en vivo, la lista de configuración ofrece **Registrar secuencia de
   e-NCF**.

Odoo genera la clave de la integración y la guarda solo en el servidor; a Timbro
solo envía la parte pública. Timbro te devuelve a la dirección de Odoo
(`web.base.url`), que debe usar HTTPS. Odoo guarda esa dirección cuando inicias
sesión como administrador, así que inicia sesión desde la dirección HTTPS antes
de conectar. Si Odoo está detrás de un proxy, activa `proxy_mode` para que
reconozca la dirección HTTPS.

Odoo indica a Timbro el RNC de tu empresa, así que Timbro solo te deja aprobar el
negocio con ese RNC. Si tu empresa todavía no tiene RNC, eliges el negocio en
Timbro y la empresa toma su RNC. Para cambiar el RNC de la empresa, primero haz
clic en **Desconectar**.

Si tu base de datos tiene varias empresas, conecta cada una con el negocio de
Timbro que tiene su mismo RNC. Los ajustes de Timbro muestran tus otras empresas
en **Otras empresas**, cada una con su botón **Conectar**. Los links de Odoo a
Portal Timbro llevan el RNC de la empresa, así que Portal Timbro abre ese
negocio.

Si la dirección de Odoo (`web.base.url`) usa HTTPS, al conectar Odoo registra en
Timbro un webhook propio de la empresa. Timbro avisa al instante cuando la DGII
acepta o rechaza una factura y cuando un cliente paga con Checkout. Sin HTTPS,
por ejemplo en un servidor local, Odoo consulta el estado periódicamente.

Odoo guarda la clave privada en un campo que solo leen los administradores del
sistema; nunca la muestra ni la envía al navegador. Quien tenga una copia de la
base de datos también puede obtenerla. **Desconectar** la borra de Odoo; Timbro
sigue mostrando la integración, que ya no puede firmar, hasta que la quites en
**Ajustes › Conexiones**.

Los ajustes muestran también una **lista de configuración** con lo que Timbro
todavía necesita para emitir cada tipo de e-CF, en modo de prueba y en modo en
vivo. Odoo la actualiza con **Revisar ahora**, cada 30 minutos y cuando Timbro
avisa que la DGII aceptó o rechazó una factura. En modo de prueba, **Enviar un
e-CF de prueba** emite una Factura de Consumo (E32) en el ambiente de pruebas de
la DGII y muestra su respuesta.

Con la integración activa, Odoo registra cada día la tasa de cambio de
referencia de la DGII para el dólar y el euro, si esas monedas están activas, en
**Facturación › Configuración › Contabilidad › Monedas**. Si ya hay una tasa
para ese día, Odoo la conserva.

Mientras esté instalado otro módulo de facturación electrónica dominicana
(`l10n_do_edi`, `l10n_do_ecf_invoicing` o `l10n_do_accounting`), Odoo no confirma
facturas electrónicas y las pendientes esperan, para no enviar cada factura dos
veces. Los pagos con Checkout no se ven afectados.

### Dirección de la API

Odoo llama a `https://api.timbro.do`. Para otro ambiente, como el de pruebas de
integración, define su dirección en la variable de entorno `ODOO_TIMBRO_BASE_URL`
del servidor de Odoo; no existe un ajuste en pantalla:

```sh
ODOO_TIMBRO_BASE_URL=https://api.timbro.dev
```

Donde no puedas definir variables de entorno, escribe `timbro_base_url` en la
sección `[options]` del archivo de configuración. Odoo 20 avisa en cada arranque
que es una opción desconocida, aunque la guarda y el módulo de Timbro la lee. Si
defines las dos, la variable de entorno tiene prioridad.

## Al instalar

Cada negocio dominicano queda preparado sin cambiar lo que ya configuraste:

- Los diarios de ventas y compras que todavía no tienen asientos usan
  comprobantes fiscales. Una factura de cliente propone el «Comprobante por
  defecto» del cliente. Si está vacío, propone la Factura de Crédito Fiscal
  (E31) cuando el cliente tiene RNC o cédula y la Factura de Consumo (E32) en
  los demás casos, también para un cliente del exterior; la Factura de
  Exportación (E46) se propone solo si es su comprobante por defecto. El punto
  de venta aplica la misma regla.
- Los impuestos ITBIS 18 %, ITBIS 16 %, tasa cero, exento y la propina legal del
  plan contable reciben su clasificación DGII, y sus retenciones de ITBIS e ISR de
  compras quedan clasificadas como retenciones.
- Odoo crea el contacto «Consumidor final», sin RNC. Una sucursal usa el de su
  empresa principal.
- El tipo de ingreso es «01».

### Una base de datos que ya tiene datos

Odoo no permite activar los comprobantes fiscales en un diario con asientos
confirmados, así que la instalación no cambia tu historial. Lo que ya está
confirmado queda como está, sin e-NCF, y desde la próxima venta todo sale
fiscal:

- Si el diario de ventas que Odoo propone en una factura nueva ya tiene
  asientos, Odoo crea el diario **Facturas fiscales** (código `FISC`, o `FISC2`
  si ese código ya existe) con los comprobantes fiscales y lo pone primero.
- Los diarios de compras con asientos confirmados siguen sin comprobantes
  fiscales. Para emitir un Comprobante de Compras (E41), crea un diario de
  compras con comprobantes fiscales.
- Las cajas del punto de venta cuyo diario de facturas tiene asientos pasan a
  **Facturas fiscales** (salvo si usan otra moneda). Las ventas ya cobradas no
  cambian.
- Los impuestos de ventas sin clasificación DGII aparecen en **Facturación ›
  Configuración › Ajustes › República Dominicana (DGII)**, en «Impuestos de
  ventas por clasificar».
- La instalación falla mientras una caja dominicana tenga una sesión abierta:
  cierra la sesión antes de instalar los módulos.

## Facturar

Odoo confirma facturas electrónicas cuando la integración con Timbro está lista
y consulta el resultado de los comprobantes enviados cada minuto (además de
recibir el webhook cuando usas HTTPS). Al confirmar, Odoo guarda el envío,
adjunta el XML firmado y el PDF fiscal a la factura cuando Timbro confirma la
emisión y actualiza el número de la factura con el e-NCF.

- **Notas de crédito y de débito.** Usa los asistentes **Nota de crédito** y
  **Nota de débito** sobre una factura aceptada; piden el motivo y el tipo de
  corrección.
- **Líneas y precios.** Los precios admiten hasta cuatro decimales. Timbro
  redondea una vez por grupo de impuesto; usa el método **Redondeo por
  impuesto** en los ajustes de Facturación para que los totales coincidan al
  centavo con Odoo.
- **Propina legal y retenciones.** La propina legal del 10 % aplica en pesos
  dominicanos. Un Comprobante de Compras (E41) retiene el 100 % del ITBIS y las
  retenciones de servicios profesionales se aplican al pagar con el grupo
  `15% Serv.`.

## Punto de venta

En la configuración del punto de venta, elige **Serie E (e-CF)** en **Serie
fiscal** para usar `l10n_do_timbro_pos`. Cada venta del punto de venta crea una
factura de Odoo (al «Consumidor final» si es anónima) y emite su e-CF desde la
factura. Una devolución crea la Nota de Crédito (E34) de la factura original
aceptada.

Con `pos_timbro`, crea un método de pago **QR** con el proveedor **Timbro
Checkout** y agrégalo a la caja para cobrar con QR en pantalla y en el
mostrador. En el quiosco de Odoo, `pos_self_order_timbro` cobra con ese mismo QR
y `l10n_do_timbro_pos_self_order` imprime el e-CF en el ticket; antes de pagar,
el quiosco rechaza pedidos de RD$ 250,000.00 o más porque la DGII pide el RNC o
la cédula del comprador.

## Pagos en línea

`payment_timbro` agrega el proveedor de pago **Timbro Checkout** con la misma
integración de la empresa. Publícalo en **Facturación › Configuración › Pagos
en línea** para cobrar facturas desde el portal de clientes de Odoo. Con
`l10n_do_timbro` instalado, `payment_timbro_invoicing` cobra el e-CF aceptado de
la factura y vincula la Nota de Crédito (E34) al reembolso que pidas desde la
transacción de pago en Odoo.

## Copiar una base de datos

Una copia de Odoo (duplicada o restaurada como copia) recibe un identificador
nuevo. Odoo lo detecta, detiene los envíos y cobros en la copia y muestra «Esta
base de datos es una copia» con el botón **Conectar** para registrar su propia
integración sin usar la clave de la original.

Antes de abrir una copia a otras personas, ejecuta los scripts de
neutralización:

```sh
psql "$DATABASE_URL" -f timbro/data/neutralize.sql
psql "$DATABASE_URL" -f l10n_do_timbro/data/neutralize.sql
```

## Soporte

Este repositorio publica versiones etiquetadas para Odoo 20.0. Si encuentras un
error o quieres proponer una mejora, abre un issue en
<https://github.com/indexa-labs/odoo-timbro/issues> o escríbenos a
[hola@timbro.do](mailto:hola@timbro.do). Incluye la versión de Odoo, la versión
del módulo y los pasos para reproducir el problema.

## Licencia

LGPL-3.0-or-later. Consulta [LICENSE](LICENSE).
