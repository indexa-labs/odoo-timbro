# odoo-timbro: agent instructions

## Spanish copy

Every msgstr, README or `docs/` line, tour step, receipt, and error that a
person reads in Spanish follows Timbro's Dominican Spanish writing standard:

1. English source strings in Python, XML, and JS are the msgids of each
   module's `i18n/es.po`. A Spanish fix goes in the msgstr; changing the English
   source detaches its translation. A test or tour that asserts the Spanish text
   changes with the msgstr. After changing a translatable string or a README,
   run `tools/export-translations.sh` and translate each new msgid; CI's
   `--check` fails while a catalog is stale or a msgid has no Spanish.
2. Timbro's modes are **Prueba** and **En vivo** ("modo de prueba", "cobrar en
   vivo"), never "modo real", "Activar modo real", "Producción", or "Sandbox".
3. **empresa** only for Odoo's company record (`res.company`); **negocio** for
   the business in Timbro.
4. **link de pago**, never "enlace de pago"; **certificado digital**, never
   "certificado de firma" or "firma digital" for the certificate.
5. **reembolso** for money back after a payment; **devolución** only for
   returned goods.
6. Odoo runs on a computer: **Haz clic en**, never "Pulsa", "Presiona", or "Da
   clic".
7. **tú** everywhere, never "usted" or a formal command such as "Consulte",
   "Descarte", or "Pulse".
8. **punto de venta**, never "TPV".
9. Money as `RD$ 1,250.00`: a comma for thousands and a point for decimals.
10. DGII document types by the name the DGII writes, such as Factura de Crédito
    Fiscal and Factura de Consumo, never by code first.
