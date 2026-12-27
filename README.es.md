<p>
  <a href="https://timbro.do">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/assets/wordmark-on-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="docs/assets/wordmark-on-light.svg">
      <img alt="Timbro" src="docs/assets/wordmark-on-light.svg" width="180">
    </picture>
  </a>
</p>

[Read in English](README.md) | Español

# Timbro para Odoo

Módulos oficiales de [Timbro](https://timbro.do) para [Odoo 20](https://github.com/odoo/odoo) (Community o Enterprise).
[Timbro](https://timbro.do) es una plataforma dominicana para facturación electrónica (e-CF) ante la DGII y cobros en línea o por QR (Timbro Checkout).
Estos módulos requieren una cuenta en [Portal Timbro](https://app.timbro.do) y conectan tu base de datos de Odoo con ella ([documentación de Timbro](https://timbro.do/docs)).

## ¿Qué repositorio necesitas?

| Qué quieres hacer | Repositorios que debes instalar |
| --- | --- |
| Usar Odoo en República Dominicana por tu cuenta, sin cuenta en Timbro (NCF serie B, impuestos, reportes 607 y 608 en Community y mejoras al 606 en Enterprise) | Solo [indexa-labs/odoo-dominicana](https://github.com/indexa-labs/odoo-dominicana/blob/20.0/README.es.md) |
| Emitir facturas electrónicas (e-CF) ante la DGII con Timbro | Ambos: [indexa-labs/odoo-dominicana](https://github.com/indexa-labs/odoo-dominicana/blob/20.0/README.es.md) e `indexa-labs/odoo-timbro` |
| Cobrar en línea o por QR en el punto de venta con Timbro Checkout (sin e-CF) | Solo `indexa-labs/odoo-timbro` |

## Elige qué instalar

Solo necesitas instalar uno o dos módulos principales. Odoo instala automáticamente los módulos auxiliares y puentes que correspondan a tu base de datos.

| Tu objetivo | Módulo que debes instalar | Se instala automáticamente con él |
| --- | --- | --- |
| Facturación electrónica (e-CF) | **Timbro e-CF Invoicing** (`l10n_do_timbro`) | `timbro`, `l10n_do_fiscal` y los puentes de e-CF para punto de venta, restaurante y quiosco que apliquen |
| Cobros con Timbro Checkout (sin e-CF) | **Timbro Checkout Payments** (`payment_timbro`) | `timbro` y los puentes de QR para punto de venta y quiosco que apliquen |
| Facturación electrónica y Timbro Checkout | Instala `l10n_do_timbro` y `payment_timbro` | Todo lo anterior, más `payment_timbro_invoicing` |

Consulta el [catálogo completo de módulos](docs/referencia.md#catálogo-de-módulos) para ver los 9 módulos y sus reglas exactas de instalación automática.

## Requisitos

- **Odoo 20.0** (Community o Enterprise).
- **Odoo.sh o un servidor propio.** Odoo Online no admite módulos de terceros que incluyan código Python.
- **Una cuenta de Timbro** en [Portal Timbro](https://app.timbro.do). Todo negocio nuevo empieza en modo de prueba, donde las facturas no tienen valor fiscal y los pagos con tarjeta no usan dinero real.

## Instalar

### En Odoo.sh

1. Agrega `https://github.com/indexa-labs/odoo-timbro.git` (rama `20.0`) como submódulo de Git en tu repositorio de Odoo.sh.
   Si vas a emitir e-CF, agrega también `https://github.com/indexa-labs/odoo-dominicana.git` (rama `20.0`).
   La rama `20.0` sigue la versión más reciente para Odoo 20; si quieres despliegues repetibles, fija una etiqueta de lanzamiento (en GitHub Releases) en ambos submódulos.
2. Agrega `timbro-sdk[integration]>=0.1.0,<0.2` (o `-r odoo-timbro/requirements.txt`) al archivo `requirements.txt` en la raíz de tu repositorio de Odoo.sh.
   Odoo.sh lee las dependencias de Python desde el `requirements.txt` de la raíz del proyecto y no de forma automática desde los submódulos.
3. Sube los cambios a Odoo.sh.
4. Actualiza la lista de aplicaciones e instala **Timbro e-CF Invoicing** (`l10n_do_timbro`), **Timbro Checkout Payments** (`payment_timbro`) o ambos.

### En un servidor propio

1. Clona la rama `20.0` (o fija una etiqueta de lanzamiento si quieres despliegues repetibles) en tu ruta de módulos. Omite `odoo-dominicana` si solo usas Timbro Checkout sin e-CF.

   ```sh
   git clone --branch 20.0 https://github.com/indexa-labs/odoo-dominicana.git /mnt/extra-addons/odoo-dominicana
   git clone --branch 20.0 https://github.com/indexa-labs/odoo-timbro.git /mnt/extra-addons/odoo-timbro
   ```

2. Instala los SDK de Timbro desde PyPI en el entorno de Python de tu servidor de Odoo:

   ```sh
   pip install -r /mnt/extra-addons/odoo-timbro/requirements.txt
   ```

3. Agrega ambas carpetas a `addons_path` en `odoo.conf` y reinicia Odoo.
   Odoo impide la instalación mientras falte un paquete de Python requerido e indica cuál falta.
4. Activa el modo desarrollador, haz clic en **Actualizar lista de aplicaciones** e instala **Timbro e-CF Invoicing** (`l10n_do_timbro`), **Timbro Checkout Payments** (`payment_timbro`) o ambos.

## Conectar tu negocio

Cada empresa de Odoo se conecta con su negocio en Timbro (con el mismo RNC) mediante una sola integración.
Esa misma integración emite facturas electrónicas y cobra con Timbro Checkout.

1. Abre [Portal Timbro](https://app.timbro.do), confirma tu negocio y sube tu certificado digital. El certificado solo lo subes en Timbro, nunca en Odoo.
2. En Odoo, abre **Facturación › Configuración › Ajustes › Timbro** y haz clic en **Conectar**. Inicia sesión en Timbro y aprueba el negocio con el RNC de tu empresa.
   Timbro te devuelve a Odoo en **modo de prueba**.
3. Cuando Odoo muestre «Listo para facturar», confirma una factura de prueba. Si solo cobras con Checkout, publica el proveedor **Timbro Checkout**.
4. Cuando estés listo para **modo en vivo**, activa el modo en vivo de la integración en Portal Timbro, en **Ajustes › Integraciones**.
   Vuelve a Odoo, haz clic en **Cambiar a modo en vivo** y registra tu secuencia de e-NCF desde la lista de configuración.

## Más información

- [Referencia operativa (español)](docs/referencia.md): Catálogo completo de 9 módulos, bases de datos existentes con asientos confirmados, varias empresas, HTTPS y webhooks, `ODOO_TIMBRO_BASE_URL`, reglas de redondeo, retenciones y quiosco, y copias de base de datos (`neutralize.sql`).
- [Operational reference (English)](docs/reference.md): La misma referencia en inglés.
- [Guía de configuración](docs/guia-de-configuracion.md): Trámites con la DGII, reportes mensuales y operación diaria de una empresa nueva.
- [Documentación de Timbro](https://timbro.do/docs) y [Portal Timbro](https://app.timbro.do).

## Soporte

Este repositorio publica versiones etiquetadas para Odoo 20.0.
Si encuentras un error o quieres proponer una mejora, abre un issue en <https://github.com/indexa-labs/odoo-timbro/issues> o escríbenos a [hola@timbro.do](mailto:hola@timbro.do).
Incluye la versión de Odoo, la versión del módulo y los pasos para reproducir el problema.

## Licencia

LGPL-3.0-or-later. Consulta [LICENSE](LICENSE).
