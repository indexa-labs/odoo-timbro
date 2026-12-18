# Configurar Odoo para una empresa dominicana

Esta guía cubre lo que pasa fuera de las pantallas de Odoo: los trámites con la
DGII antes de empezar, el despliegue de Odoo, los reportes mensuales, la
operación diaria y qué hacer cuando algo falla. Dentro de Odoo, cada pantalla
te guía; [En Odoo](#3-en-odoo) dice qué hacer en cada paso.

Está escrita para la persona dueña del negocio o su contador. Necesitas acceso
de administrador en Odoo y acceso a la Oficina Virtual (OFV) de la DGII.

## 1. Antes de empezar: lo que pide la DGII

Estos trámites los haces fuera de Odoo. Sin ellos, Odoo no puede numerar tus
facturas.

1. Ten tu RNC, tu clave de la Oficina Virtual y tus obligaciones al día.
2. Si vas a emitir comprobantes de la serie B, solicita en la Oficina Virtual
   la autorización de las secuencias que vas a usar:
   - Factura de Crédito Fiscal (B01), para vender a clientes con RNC o cédula
     que necesitan crédito fiscal.
   - Factura de Consumo (B02), para el consumidor final.
   - Nota de Crédito (B04), para devoluciones y correcciones. Cada nota de
     crédito usa su propia secuencia B04, así que necesita su propia
     autorización.
3. Ten a mano la respuesta de la DGII con el tipo de NCF, el rango concedido,
   la fecha de autorización y, para B01, la fecha de vencimiento. Puedes adjuntar
   el PDF y escribir la referencia en Odoo, pero ambos datos son opcionales.

La secuencia B01 tiene fecha de vencimiento; la autorización de la DGII la
indica. Según el artículo 9 de la Norma General 06-2018, las secuencias B02 y
B04 no vencen.

La DGII fijó plazos para que cada grupo de contribuyentes pase a la
facturación electrónica. El Aviso 06-26 da a los pequeños, micro y no
clasificados hasta el 15 de noviembre de 2026. Confirma con la DGII a qué
grupo pertenece tu RNC.

Para emitir facturas electrónicas (e-CF) necesitas además un certificado
digital para procedimientos tributarios de un proveedor autorizado por el
INDOTEL, completar la certificación de la DGII como emisor electrónico y
solicitar las secuencias de e-NCF. Timbro te acompaña en esos pasos desde
Portal Timbro (<https://app.timbro.do>).

Decide también qué edición usarás. Odoo Community basta para facturar y vender
con NCF y genera los formatos 607 y 608. El formato 606, los estados
financieros y la conciliación bancaria están en Odoo Enterprise; ver
[Community frente a Enterprise](#6-community-frente-a-enterprise).

## 2. Instalar los módulos y proteger el acceso

Estos módulos funcionan en **Odoo 20.0** (Community o Enterprise), en **Odoo.sh**
o en un **servidor propio**. **Odoo Online no admite módulos de terceros que
incluyan código Python.**

Al activar `l10n_do_timbro`, Odoo configura tu empresa dominicana en **Facturación ›
Configuración › República Dominicana (DGII) › Configura tu empresa para
facturar**. Los módulos de Timbro quedan instalados pero inactivos hasta que
conectes la empresa; hasta tu fecha de solo e-CF, la serie B funciona sin esa
conexión.

### En Odoo.sh

1. En tu repositorio de Odoo.sh, agrega `https://github.com/indexa-labs/odoo-dominicana.git`
   y `https://github.com/indexa-labs/odoo-timbro.git` como submódulos de Git en la
   rama `20.0`.
2. Odoo.sh instala automáticamente el `requirements.txt` del submódulo
   `odoo-timbro` al construir la rama (`timbro-invoices[integration]>=0.25.0,<0.26`
   y `timbro-payments[integration]>=0.25.0,<0.26`). Si copias las carpetas
   directamente sin submódulo, agrega esas dos líneas al `requirements.txt` en
   la raíz de tu repositorio de Odoo.sh.
3. Sube los cambios para que Odoo.sh construya la rama, actualiza la lista de
   aplicaciones e instala **Timbro e-CF Invoicing** (`l10n_do_timbro`).

### En un servidor propio

1. Clona ambos repositorios en la ruta de módulos de Odoo:

   ```sh
   git clone --branch 20.0 https://github.com/indexa-labs/odoo-dominicana.git /mnt/extra-addons/odoo-dominicana
   git clone --branch 20.0 https://github.com/indexa-labs/odoo-timbro.git /mnt/extra-addons/odoo-timbro
   ```

2. Instala los paquetes de Python en el entorno de Python de tu servidor de Odoo:

   ```sh
   pip install -r /mnt/extra-addons/odoo-timbro/requirements.txt
   ```

3. Agrega `/mnt/extra-addons/odoo-dominicana` y `/mnt/extra-addons/odoo-timbro` a
   `addons_path` en tu archivo `odoo.conf` y reinicia Odoo. Si tu servidor está
   detrás de un proxy HTTPS, activa `proxy_mode = True` para que Odoo reconozca
   su dirección HTTPS pública.
4. En Odoo, activa el modo desarrollador, actualiza la lista de aplicaciones e
   instala **Timbro e-CF Invoicing** (`l10n_do_timbro`).

### Antes de conectar con Timbro

1. Entra a Odoo desde su dirección HTTPS definitiva como administrador. Cada vez
   que inicias sesión como administrador, Odoo guarda esa dirección como su
   dirección pública (`web.base.url`), y Timbro la usa para volver a Odoo.
2. Si creaste una base nueva con usuario `admin`, cambia ese usuario por tu
   correo electrónico en **Ajustes › Usuarios y empresas › Usuarios**. En **Mis
   preferencias › Seguridad**, cambia la contraseña y haz clic en **Habilitar la
   A2F**.
3. Para que Odoo envíe facturas por correo, configura tu servidor de correo
   saliente en **Ajustes › Ajustes generales › Correos electrónicos**.
4. En tu proveedor de hospedaje, activa copias de seguridad automáticas de la
   base de datos y de los archivos adjuntos, y conecta tu propio dominio antes
   de conectar Timbro. Si cambias de dominio después, entra otra vez como
   administrador desde el dominio nuevo, desconecta Timbro y conéctalo de
   nuevo; la conexión nueva empieza en modo de prueba.

## 3. En Odoo

Entra como administrador y abre **Facturación › Configuración › República
Dominicana (DGII) › Configura tu empresa para facturar**. La página es para
quien administra Odoo, porque sus pasos cambian los datos de la empresa. Si el equipo de Timbro preparó tu
Odoo, esa página se abre sola al iniciar sesión. Antes de tu primera factura
confirmada, una factura nueva también te lleva a ella: mientras falte algo, la
factura dice «Antes de tu primera factura, termina de configurar tu empresa.» y
ofrece **Configurar tu empresa**. Después, entra a la página desde el menú.

La página es una lista de pasos en orden. Cada paso dice **Listo** o **Falta**,
y mientras falta explica qué hacer. El botón resaltado es el siguiente paso. Cada paso
se abre en una ventana; al guardar, vuelves a la página y el paso se actualiza.
**Revisar ajustes contables**, **Revisar diarios** y **Ajustes de Timbro** abren
una página completa: para volver, haz clic en «Configura tu empresa para
facturar» en la ruta de navegación, arriba a la izquierda.
Cuando todo está listo, la página dice «Tu empresa ya puede facturar» y ofrece
**Crear factura**. Si facturas con NCF de la serie B, también dice hasta qué día
puedes usarlos.

| Paso | Qué haces |
| --- | --- |
| Conectar con Timbro | Solo con la facturación electrónica de Timbro. Antes, crea tu negocio en Portal Timbro con el mismo RNC y sube allí tu certificado digital; nunca lo subes en Odoo. En la página, haz clic en **Conectar**, inicia sesión en Timbro y aprueba el negocio. Timbro te devuelve a la página. Mientras tu empresa todavía puede usar NCF de la serie B, el paso dice **Pendiente** e indica antes de qué día conectarlo. Desde tu fecha de solo e-CF, o cuando termina una contingencia registrada, dice **Falta**. |
| Datos de la empresa | Haz clic en **Editar datos de la empresa** y completa el RNC, el nombre como está registrado en la DGII y el régimen tributario. Odoo sugiere el nombre registrado cuando escribes el RNC. |
| Contabilidad | El catálogo de cuentas dominicano ya deja lista la contabilidad. Si falta el ITBIS, haz clic en **Elegir el ITBIS**. Tu contador puede revisar el resto con **Revisar ajustes contables** y **Revisar diarios**. |
| NCF de la serie B | Junto a la Factura de Consumo o la Factura de Crédito Fiscal, haz clic en **Agregar NCF**, copia el rango y las fechas de la respuesta de la DGII y haz clic en **Usar estos NCF**. El botón aparece cuando los datos de la empresa están listos. Basta con la Factura de Consumo: la Factura de Crédito Fiscal queda en **Opcional**, y la agregas si le vendes a clientes con RNC. Con Timbro conectado, este paso queda en **Opcional**: los NCF de la serie B sirven para una contingencia. |
| Facturación electrónica | Solo con Timbro conectado. Si Timbro todavía necesita algo, haz clic en **Terminar en Timbro**, termínalo allí y, al volver, haz clic en **Revisar ahora**. En modo de prueba, la página dice «Ya puedes hacer facturas de prueba. No tienen valor fiscal hasta que cambies a modo en vivo.»; cuando estés listo, haz clic en **Cambiar a modo en vivo**. **Ajustes de Timbro** muestra la lista completa de lo que pide Timbro. |
| Fecha de solo e-CF | Arriba de la página, una línea dice desde cuándo solo podrás emitir facturas electrónicas. Sin una fecha propia, tu empresa usa la fecha general de la DGII, el 15 de noviembre de 2026, cuando termina la prórroga para los contribuyentes pequeños, micro y no clasificados. Los contribuyentes clasificados como Grandes Locales y Medianos emiten solo e-CF desde el 1 de noviembre de 2026: si tu empresa es uno de ellos, haz clic en **Revisar la fecha y la contingencia** y registra esa fecha. Confirma la fecha de tu empresa con la DGII o con tu contador. Desde esa fecha, Odoo numera Facturas de Crédito Fiscal y Facturas de Consumo de la serie B solo durante una contingencia registrada. |
| Tipo de ingreso | Elige el tipo de ingreso de tus ventas en **Facturación › Configuración › Ajustes**, sección **República Dominicana (DGII)**. |
| Clientes y suplidores | Escribe el RNC o la cédula en el campo «RNC» del contacto o en «Cliente» de una factura; Odoo sugiere el contribuyente de la DGII. |
| Productos | Crea tus productos y servicios en **Ventas › Productos › Productos**. |
| Vender y facturar | Haz una cotización en **Ventas › Órdenes › Cotizaciones**, o una factura en **Facturación › Clientes › Facturas**. |
| Compras y gastos | Haz una solicitud de cotización en **Compras › Órdenes › Solicitudes de cotización**, o registra una factura recibida en **Facturación › Proveedores › Facturas**. |
| Punto de venta | Abre **Punto de venta** y elige una plantilla de tienda. |

Si al confirmar una factura falta algo, Odoo te ofrece un botón para resolverlo,
como **Agregar RNC** o **Agregar NCF**, que abre la misma ventana de la página y
te devuelve a la factura. Si la fecha de solo e-CF no permite numerar una factura
en borrador, Odoo muestra el motivo arriba, antes de que la confirmes.

Los estados se calculan con los datos guardados: puedes salir de la página y
volver sin perder lo que hiciste. Un diario configurado no confirma una afiliación
para cobrar con tarjeta. Los datos de cada producto, cliente y suplidor se revisan
al registrar la operación.

La facturación electrónica reutiliza el estado y la lista de configuración de Timbro.
**Prueba** y **En vivo** tienen requisitos distintos; una conexión no confirma que puedas
facturar en vivo.

Al registrar una secuencia de la serie B, copia el rango y la fecha de autorización de la
respuesta de la DGII. Si ya usaste algunos números fuera de Odoo, indica el
primer número que todavía no usaste; puede ser mayor que el inicio del rango.
Odoo muestra una vista previa del próximo NCF. La fecha de vencimiento solo se
usa para B01. El PDF y la referencia de la DGII son opcionales. Activar una
secuencia no crea ni confirma una factura. Odoo usa el próximo número cuando
confirmas una factura con ese tipo de NCF.

### Serie E y autorizaciones de la serie B

Con `l10n_do_timbro`, la página «Configura tu empresa para facturar» muestra
los pasos de Timbro, y **Ajustes de Timbro** abre la **Lista de configuración**
completa. En modo en vivo, **Registrar secuencia de e-NCF**
guarda en Timbro las secuencias concedidas por la DGII; Timbro confirma cuándo
están listas. Los NCF de la serie B los agregas por separado en Odoo, con **Agregar NCF**.

Al conectar la empresa, Odoo propone comprobantes de la serie E. Las cajas
que creaste antes de conectar pasan a la serie E, salvo las que tienen una
sesión abierta o ya vendieron con la serie B, que siguen con la serie B. Puedes
cambiarla en los ajustes de cada caja, en **Serie fiscal**. La conexión por sí
sola no habilita la emisión: cada tipo de comprobante debe estar listo, y las
facturas en modo de prueba no tienen valor fiscal.

Conserva rangos B autorizados para una contingencia que impida emitir e-CF.
Según el [instructivo de contingencia de la DGII, octubre de 2026](https://dgii.gov.do/cicloContribuyente/facturacion/comprobantesFiscalesElectronicosE-CF/Documentacin%20sobre%20eCF/Instructivos%20sobre%20Facturaci%C3%B3n%20Electr%C3%B3nica/Instructivo%20de%20Contingencia%20de%20FE.pdf):

- Si técnicamente no puedes emitir e-CF, declara la contingencia en la OFV,
  regístrala con su fecha de inicio y su referencia en **Facturación ›
  Configuración › República Dominicana (DGII) › Fecha de solo e-CF y
  contingencia**, y usa comprobantes B autorizados. Esta contingencia tiene un
  máximo de 15 días calendario. Cuando declares la salida en la OFV, borra la
  fecha de inicio y la referencia en esa misma ventana: hasta que las borres o
  pase el día 15, Odoo sigue numerando facturas de la serie B. Después, hay
  hasta 30 días calendario para enviar a la DGII los e-CF que reemplazan esos B,
  sin enviarlos al receptor.
- Si falta conectividad, el instructivo prevé emitir e-CF sin conexión y
  remitirlos al recuperarla, dentro del plazo indicado por la DGII.
- Si los sistemas de la DGII no reciben o procesan e-CF, conserva los documentos
  E y envíalos cuando se restablezca la comunicación.

Este asistente registra configuración. No declara contingencias, no cambia
facturas E a B automáticamente ni implementa la emisión sin conexión o el
reemplazo posterior de comprobantes B. Antes de operar en contingencia,
coordina esos pasos con tu contador y tu proveedor de facturación.

### Primera venta y cobro en efectivo

Antes de empezar, guarda los datos de la empresa y agrega los NCF del tipo de
factura que vas a emitir. Este recorrido usa la serie B sin conectar
Timbro, así que funciona solo antes de la fecha de solo e-CF de tu empresa o
durante una contingencia registrada. Si la empresa está conectada, sigue los
requisitos de la serie E descritos arriba.

1. En **Ventas › Productos › Productos**, crea el artículo o servicio. Revisa
   el precio de venta, el costo y los impuestos de venta y compra que propone
   Odoo. Para facturar al confirmar la venta, el producto debe usar la política
   de facturación **Cantidad ordenada**.
2. En **Ventas › Órdenes › Cotizaciones**, haz clic en **Nuevo**, elige o crea
   el cliente y agrega el producto desde **Catálogo**. Revisa cantidad, precio,
   impuesto y total antes de confirmar.
3. Haz clic en **Crear factura** y luego en **Crear borrador**. Revisa el tipo
   de comprobante y confirma la factura. Si faltan NCF, usa **Agregar NCF**:
   al usarlos, vuelves a la factura, que sigue en borrador hasta que la
   confirmes. Si Odoo responde «Desde el … esta empresa
   solo emite facturas electrónicas…», sigue esa fila en
   [Errores comunes](#7-errores-comunes).
4. Cuando hayas recibido el efectivo, haz clic en **Pagar**, elige **Caja**,
   comprueba el importe y haz clic en **Crear pago**. La factura debe mostrar
   **Pagado** y una cantidad por pagar de RD$ 0.00.

Odoo propone las cuentas de ingreso y los impuestos desde el producto y la
configuración contable. No necesitas crear otra cuenta para cada venta.

### Primera compra y pago por transferencia

1. En **Compras**, crea una solicitud de cotización. Elige o crea el suplidor
   con su país y RNC, agrega el producto y revisa el costo y el impuesto. Si
   el catálogo de un suplidor nuevo no muestra productos, quita el filtro
   **Proveedor**, como indica la pantalla.
2. Confirma la orden. Cuando recibas los productos, usa **Recibir** y comprueba
   la cantidad recibida. La facturación de productos configurados por cantidad
   recibida depende de ese paso.
3. En **Facturación › Proveedores › Facturas**, haz clic en **Nuevo**. En
   **Autocompletar**, elige la orden de compra: Odoo trae el suplidor, los productos, las cuentas,
   los precios y los impuestos.
4. Escribe la fecha de la factura y el **Número de Documento** que entregó el
   suplidor. Revisa el tipo de comprobante, el tipo de bienes y servicios
   comprados y el total; después, confirma. Una factura recibida usa el NCF del
   suplidor, no un número de tus autorizaciones de venta.
5. Cuando hayas hecho la transferencia, haz clic en **Pagar**, comprueba que
   el diario sea **Banco**, revisa el importe y la fecha y haz clic en
   **Crear pago**. Esta acción registra el pago; no envía dinero desde tu banco.

La factura puede mostrar **Pagado** y saldo pendiente de RD$ 0.00 mientras el
diario **Banco** conserva el importe en **Pagos pendientes**. El primer estado
confirma que el pago cubre la deuda con el suplidor; falta cotejarlo con el
movimiento del banco. La conciliación bancaria requiere Enterprise en esta
distribución. En Community, **Transacciones** abre una lista de estados de
cuenta sin acciones para crearlos o conciliarlos. No registres otro pago para
intentar vaciar esa lista; revisa la edición necesaria antes de iniciar la
operación bancaria. [Community frente a Enterprise](#6-community-frente-a-enterprise)
detalla ese alcance.

## 4. Presentar los reportes mensuales

| Formato | Qué reporta | Dónde en Odoo | Edición |
| --- | --- | --- | --- |
| 607 | Ventas | **Facturación › Reportes › República Dominicana (DGII) › 607 Ventas** | Community |
| 608 | Comprobantes anulados | **Facturación › Reportes › República Dominicana (DGII) › 608 Comprobantes anulados** | Community |
| 606 | Compras | **Contabilidad › Revisión › Auditoría de diario**, en el diario de compras, con **Generate 606 DGII** | Solo Enterprise |

Elige el mes (el asistente abre en el mes anterior) y haz clic en **Descargar
TXT**. El archivo se llama `DGII_F_607_<RNC>_<AAAAMM>.txt`, o `608`. Odoo no
envía nada a la DGII: sube el archivo en la Oficina Virtual. La DGII pide los
formatos 606, 607 y 608 dentro de los primeros 15 días del mes siguiente,
también en un mes sin operaciones.

En el 607, las facturas de consumo menores de RD$ 250,000.00 no van en el
archivo. El asistente muestra cuántas son y su monto en el «Resumen de facturas
de consumo», con su base sin ITBIS; registra esos totales en la Oficina
Virtual. Una factura sin NCF no aparece en el 607.

El 608 lista los NCF de facturas canceladas. No puedes anular en Odoo una
factura B confirmada, así que el 608 suele salir sin líneas; descárgalo y
preséntalo igual. Si el asistente dice que una factura cancelada necesita su
motivo, ábrela, elige su «Motivo de anulación» y vuelve a descargarlo.

En Community no hay 606. Prepáralo con la herramienta de la DGII a partir de
las facturas de tus suplidores, o usa Enterprise. Odoo tampoco genera la
declaración del ITBIS (IT-1) ni las de retenciones (IR-17) y pagos al exterior
(609); preséntalas en la Oficina Virtual.

## 5. Operación diaria

- **Secuencias.** En **Autorizaciones de NCF serie B**, la columna «Siguiente»
  muestra el próximo número de cada secuencia. Solicita y registra la
  siguiente antes de que una se agote o de que una B01 venza: cuando una se
  agota, Odoo sigue con la siguiente autorización activa del mismo tipo.
- **NCF emitidos.** No puedes anular en Odoo un NCF asignado a una factura
  confirmada. Corrige con una nota de crédito.
- **Fondo de caja.** El dinero para dar cambio sale del banco o del dueño, así
  que regístralo como una entrada a la caja, no como parte del conteo. La
  primera vez, abre la caja con «Efectivo de apertura» en RD$ 0.00 y, en el
  menú de la caja, elige **Entrada/salida de efectivo › Entrada de efectivo**
  con el monto del fondo. Tu contador pasa esa entrada a la cuenta de donde
  salió el dinero. Desde entonces, cada apertura espera el efectivo que quedó
  al cerrar. Si escribes el fondo en «Efectivo de apertura», Odoo no sabe de
  dónde salió y lo registra como un sobrante de caja.
- **Copias de la base de datos.** Cada autorización pertenece a la base de
  datos que la activó. Una copia de prueba no numera con ellas, para no
  repetir NCF.

## 6. Community frente a Enterprise

| Necesidad | Community | Enterprise |
| --- | --- | --- |
| Facturar con NCF B01, B02 y B04 | Sí | Sí |
| e-CF con Timbro | Sí | Sí |
| Punto de venta con NCF y e-CF | Sí | Sí |
| Formatos 607 y 608 | Sí | Sí |
| Formato 606 | No | Sí, con `l10n_do_reports`; `l10n_do_fiscal_reports` agrega las retenciones hechas al pagar y la forma de pago de cada factura |
| Estados financieros y libro mayor | No | Sí |
| Conciliación bancaria e importación de estados de cuenta | No | Sí |
| Seguimiento de cobros, activos fijos y presupuestos | No | Sí |

Con Enterprise, el menú **Facturación** pasa a llamarse **Contabilidad**, y las
rutas de esta guía empiezan por **Contabilidad ›**. Enterprise necesita una
suscripción de Odoo y su código en el servidor.

## 7. Errores comunes

| Mensaje | Qué hacer |
| --- | --- |
| La caja muestra «No quedan NCF para la …» o «… no se registró» | No entregues la mercancía ni cobres, ni hagas el reembolso de una devolución. Una persona administradora agrega los NCF que faltan. Si la orden quedó pendiente, ábrela en la caja en **Órdenes** (filtro «Pago»), haz clic en **Cargar orden** y valídala otra vez. No puedes cerrar la caja mientras haya una orden así. |
| «No hay una autorización B02 activa para el RNC de esta empresa…» | En Facturación, haz clic en **Agregar NCF**, copia el rango y las fechas de la DGII y haz clic en **Usar estos NCF**. El mismo mensaje aparece para B01 y B04. En el punto de venta, sigue la fila anterior. Si la empresa está conectada a Timbro y la caja no necesita la serie B, cambia en sus ajustes la **Serie fiscal** a **Serie E (e-CF)**. |
| La caja muestra «Esta caja no puede hacer ventas de la serie B hoy…» o «Esta caja podía hacer ventas de la serie B solo hasta el …» | No entregues la mercancía ni cobres. Cierra la sesión y ábrela otra vez. Al abrirla, Odoo dice lo que necesita la empresa. Si la empresa está conectada a Timbro, vende en una caja de la serie E. |
| La caja muestra «Esta caja no puede hacer devoluciones de la serie B hoy…» o «Esta caja podía hacer devoluciones de la serie B solo hasta el …» | No recibas la mercancía ni hagas el reembolso en la caja. Haz la nota de crédito desde la factura de la venta, en Facturación. |
| «Desde el … esta empresa solo emite facturas electrónicas…» o «La contingencia ante la DGII declarada el … cubrió…» | Emite una factura electrónica. Solo si la empresa técnicamente no puede emitir e-CF, declara la contingencia en la OFV y regístrala en **Facturación › Configuración › República Dominicana (DGII) › Fecha de solo e-CF y contingencia**. La factura tiene que tener fecha dentro de la contingencia, y tienes que confirmarla dentro de ella. Haz la nota de crédito de una venta de la caja desde la factura de la venta, en Facturación. |
| «Esta factura tiene fecha del …» | Hoy la empresa todavía puede numerar facturas de la serie B, pero no con esa fecha. Cambia la fecha de la factura a uno de los días que indica el mensaje y confírmala otra vez. |
| «La autorización B01 venció…» | Haz clic en **Agregar NCF**, en el mensaje o en la página **Configura tu empresa para facturar**, copia el rango y las fechas de la nueva autorización B01 y haz clic en **Usar estos NCF**. |
| «La factura B01 de crédito fiscal requiere que el cliente tenga un RNC o una cédula dominicanos válidos.» | Agrega el RNC o la cédula al cliente, o cambia el tipo a Factura de Consumo (B02). |
| «Activa los documentos LATAM en este diario antes de registrar la factura.» | El diario de la factura o de la tienda no usa comprobantes fiscales. Elige el diario «Ventas». |
| «Esta autorización pertenece a otra copia de la base de datos de Odoo…» | Estás en una copia de la base de datos. Emite desde la base de datos original. |
| «Con la serie fiscal B o E, el cajero tiene que registrar la propina antes del pago, así que desactiva «Agregar propina después del pago».» | En los ajustes del punto de venta, desactiva «Agregar propina después del pago». |
| «Desconecta Timbro antes de cambiar el RNC…» | El RNC está ligado a la integración. Haz clic en **Desconectar**, cambia el RNC y conecta de nuevo. |
| Una factura electrónica no se confirma y ofrece **Abrir ajustes de Timbro** | Termina lo que indica la **Lista de configuración** de Timbro. |
