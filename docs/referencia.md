[Read in English](reference.md) | Español | [Volver al README](../README.es.md)

# Timbro para Odoo: Referencia operativa

Referencia detallada de los 9 módulos LGPL-3 en `indexa-labs/odoo-timbro` para Odoo 20.0.
Para la instalación rápida y el primer enlace con Timbro, empieza en el [README](../README.es.md).

## Catálogo de módulos

| Módulo | Qué hace | Se instala automáticamente |
| --- | --- | --- |
| `timbro` | Conecta una empresa de Odoo con su negocio en Timbro: la integración, el modo de prueba o en vivo, el webhook y la detección de copias. | Al instalar `l10n_do_timbro` o `payment_timbro` |
| `l10n_do_timbro` | Emite los e-CF desde Facturación con Timbro. | Instalación manual (arrastra `timbro` y `l10n_do_fiscal`) |
| `l10n_do_timbro_pos` | Emite el e-CF de cada venta del punto de venta, con cualquier método de pago; no necesita Checkout. | Con `point_of_sale` y `l10n_do_timbro` (arrastra `l10n_do_pos`) |
| `l10n_do_timbro_pos_restaurant` | Conserva el cliente y el comprobante de cada cuenta al dividir una mesa. | Con `l10n_do_timbro_pos` y `pos_restaurant` |
| `l10n_do_timbro_pos_self_order` | Imprime el e-CF en el ticket del quiosco de Odoo. | Con `l10n_do_timbro_pos` y `l10n_do_pos_self_order` |
| `payment_timbro` | Cobra facturas en línea con Timbro Checkout y reembolsa desde Odoo. No necesita facturación electrónica. | Instalación manual (arrastra `timbro`) |
| `payment_timbro_invoicing` | Cuando tu cliente paga en línea una factura completa que ya tiene su e-CF aceptado, cobra el monto de ese e-CF y vincula la Nota de Crédito (E34) al reembolso. | Con `l10n_do_timbro` y `payment_timbro` |
| `pos_timbro` | Cobra con un QR de Checkout en el punto de venta. | Con `point_of_sale` y `payment_timbro` |
| `pos_self_order_timbro` | Cobra con un QR de Checkout en el quiosco de Odoo. | Con `pos_timbro` y `pos_self_order` |

## Qué pasa al instalar

Puedes instalar estos módulos en la base de datos de Odoo 20.0 que ya usas, con sus clientes, diarios, impuestos y asientos confirmados.
No hay ruta de actualización desde versiones anteriores del conector.

En una empresa dominicana nueva, la instalación prepara estos valores sin cambiar lo que ya configuraste:

- Los diarios de ventas y compras que todavía no tienen asientos activan comprobantes fiscales.
- Una factura de cliente nueva propone el «Comprobante por defecto» del cliente. Si está vacío, propone Factura de Crédito Fiscal (`E31`) cuando el cliente tiene RNC o cédula, y Factura de Consumo (`E32`) en los demás casos, incluso para clientes del exterior. La Factura de Exportación (`E46`) se propone solo si es su comprobante por defecto. El punto de venta aplica la misma regla.
- Los impuestos ITBIS 18 %, ITBIS 16 %, tasa cero, exento y propina legal del plan contable reciben su indicador de facturación e-CF o código de impuesto adicional, y sus retenciones de ITBIS e ISR de compras quedan marcadas como retenciones.
- Odoo crea el contacto «Consumidor final», sin RNC. Una sucursal usa el de su empresa principal.
- El tipo de ingreso por defecto es «01».

### Base de datos que ya tiene asientos confirmados

Odoo no permite activar comprobantes fiscales en un diario con asientos confirmados. La instalación conserva tu historial sin e-NCF retroactivos:

- Si el diario de ventas por defecto ya tiene asientos, Odoo crea el diario **Facturas fiscales** (código `FISC`, o `FISC2` si ya existe) con comprobantes fiscales y lo pone primero.
- Los diarios de compras con asientos confirmados siguen sin comprobantes fiscales. Para emitir un Comprobante de Compras (`E41`), crea un diario de compras con comprobantes fiscales.
- Las cajas del punto de venta cuyo diario de facturas tiene asientos pasan a **Facturas fiscales** (salvo si usan otra moneda). Las ventas ya cobradas no cambian.
- Los impuestos de ventas sin indicador de facturación e-CF ni código de impuesto adicional aparecen en **Facturación › Configuración › Ajustes › República Dominicana (DGII)**, en «Impuestos de ventas por clasificar».
- La instalación falla mientras una caja dominicana tenga una sesión abierta. Cierra la sesión antes de instalar los módulos.

## Conexión, seguridad y varias empresas

- **Clave privada y Desconectar:** Odoo genera la clave de la integración en el servidor y solo envía la parte pública a Timbro. La clave privada se guarda en un campo que solo leen los administradores del sistema; nunca se muestra ni se envía al navegador. Quien tenga una copia de la base de datos también puede obtenerla. **Desconectar** la borra de Odoo; Timbro sigue mostrando la integración, que ya no puede firmar, hasta que la quites en **Ajustes › Integraciones**.
- **HTTPS y `web.base.url`:** Timbro te devuelve a la dirección de Odoo (`web.base.url`), que debe usar HTTPS. Odoo guarda esa dirección cuando inicias sesión como administrador, así que inicia sesión desde la dirección HTTPS definitiva antes de conectar. Si Odoo está detrás de un proxy, activa `proxy_mode = True` para que reconozca la dirección HTTPS.
- **Webhooks y consultas periódicas:** Si `web.base.url` usa HTTPS, al conectar Odoo registra en Timbro un webhook propio de la empresa. Timbro avisa al instante cuando la DGII acepta o rechaza una factura y cuando un cliente paga con Checkout. Sin HTTPS (por ejemplo, en un servidor local), Odoo consulta el estado periódicamente.
- **Validación de RNC:** Odoo indica a Timbro el RNC de tu empresa, así que Timbro solo te deja aprobar el negocio con ese RNC. Si tu empresa todavía no tiene RNC, eliges el negocio en Timbro y la empresa toma su RNC. Para cambiar el RNC después, primero haz clic en **Desconectar**.
- **Varias empresas:** Conecta cada empresa de Odoo con el negocio de Timbro que tiene su mismo RNC. Los ajustes de Timbro muestran tus otras empresas en **Otras empresas**, cada una con su botón **Conectar**. Los links de Odoo a Portal Timbro llevan el RNC de la empresa, así que Portal Timbro abre ese negocio.
- **Lista de configuración y e-CF de prueba:** Los ajustes muestran una lista con lo que Timbro todavía necesita para emitir cada tipo de e-CF, en modo de prueba y en modo en vivo. Odoo la actualiza con **Revisar ahora**, cada 12 horas y cuando Timbro avisa que la DGII aceptó o rechazó una factura. En modo de prueba, **Enviar un e-CF de prueba** emite una Factura de Consumo (`E32`) en el ambiente de pruebas de la DGII y muestra su respuesta.
- **Tasas de cambio de la DGII:** Con la integración activa, Odoo registra cada día la tasa de cambio de referencia de la DGII para el dólar y el euro, si esas monedas están activas, en **Facturación › Configuración › Contabilidad › Monedas**. Si ya hay una tasa para ese día, Odoo la conserva.
- **Conflicto con otros módulos de e-CF:** Mientras esté instalado otro módulo de facturación electrónica dominicana (`l10n_do_edi`, `l10n_do_ecf_invoicing` o `l10n_do_accounting`), Odoo no confirma facturas electrónicas y las pendientes esperan, para no enviar cada factura dos veces. Los pagos con Checkout no se ven afectados.

### Dirección de la API

Odoo llama a `https://api.timbro.do` por defecto. Para otro ambiente (como el de pruebas de integración), define la variable de entorno `ODOO_TIMBRO_BASE_URL` en tu servidor de Odoo. No existe un ajuste en pantalla:

```sh
ODOO_TIMBRO_BASE_URL=https://api.timbro.dev
```

Donde no puedas definir variables de entorno, escribe `timbro_base_url` en la sección `[options]` de `odoo.conf`. Odoo 20 avisa en cada arranque que es una opción desconocida, aunque la guarda y el módulo de Timbro la lee. Si defines las dos, la variable de entorno tiene prioridad.

## Facturación, punto de venta y pagos en línea

- **Facturación:** Cuando la integración está lista, confirmar una factura la envía a Timbro y Odoo consulta su estado cada minuto (además del webhook cuando usas HTTPS). Cuando Timbro confirma la emisión, Odoo adjunta el XML firmado y el PDF fiscal a la factura y actualiza su número con el e-NCF.
- **Notas de crédito y de débito:** Usa los asistentes **Nota de crédito** y **Nota de débito** sobre una factura aceptada. Ambos piden el motivo y el tipo de corrección.
- **Líneas y precios:** Los precios admiten hasta cuatro decimales. Timbro redondea una vez por grupo de impuesto. Usa el método **Redondeo por impuesto** en los ajustes de Facturación para que los totales coincidan al centavo con Odoo.
- **Propina legal y retenciones:** La propina legal del 10 % aplica en pesos dominicanos (`DOP`). Un Comprobante de Compras (`E41`) retiene el 100 % del ITBIS. Las retenciones de servicios profesionales se aplican al pagar con el grupo `15% Serv.`.
- **Punto de venta:** En la configuración del punto de venta, elige **Serie E (e-CF)** en **Serie fiscal** para usar `l10n_do_timbro_pos`. Cada venta crea una factura de Odoo (al «Consumidor final» si es anónima) y emite su e-CF. Una devolución crea la Nota de Crédito (`E34`) de la factura original aceptada.
- **Pagos por QR y quiosco:** Con `pos_timbro`, crea un método de pago **QR** con el proveedor **Timbro Checkout** y agrégalo a la caja. En el quiosco de Odoo, `pos_self_order_timbro` cobra con ese QR y `l10n_do_timbro_pos_self_order` imprime el e-CF en el ticket. Antes de pagar, el quiosco rechaza pedidos de `RD$ 250,000.00` o más porque la DGII pide el RNC o la cédula del comprador.
- **Pagos en línea:** `payment_timbro` agrega el proveedor de pago **Timbro Checkout** usando la misma integración de la empresa. Publícalo en **Facturación › Configuración › Pagos en línea** para cobrar facturas desde el portal de clientes de Odoo. Con `l10n_do_timbro` instalado, `payment_timbro_invoicing` cobra el e-CF aceptado de la factura y vincula la Nota de Crédito (`E34`) al reembolso que pidas desde la transacción de pago en Odoo.

## Copiar o restaurar una base de datos

Una copia de Odoo (duplicada o restaurada como copia) recibe un identificador nuevo.
Odoo lo detecta, detiene los envíos y cobros en la copia y muestra «Esta base de datos es una copia» con el botón **Conectar** para registrar su propia integración sin usar la clave de la original.

Antes de abrir una copia a otras personas, ejecuta los scripts de neutralización:

```sh
psql "$DATABASE_URL" -f timbro/data/neutralize.sql
psql "$DATABASE_URL" -f l10n_do_timbro/data/neutralize.sql
```
