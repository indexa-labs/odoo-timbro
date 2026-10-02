import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import {
    SelectionPopup,
} from "@point_of_sale/app/components/popups/selection_popup/selection_popup";
import {
    TextInputPopup,
} from "@point_of_sale/app/components/popups/text_input_popup/text_input_popup";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";
import { ControlButtons } from "@point_of_sale/app/screens/product_screen/control_buttons/control_buttons";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { GeneratePrinterData } from "@point_of_sale/app/utils/printer/generate_printer_data";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";
import { TicketScreen } from "@point_of_sale/app/screens/ticket_screen/ticket_screen";
import { TimbroCheckoutDialog } from "./checkout_dialog";

const DOCUMENTS = [
    { id: "32", label: _t("Consumidor final · E32") },
    { id: "31", label: _t("Crédito fiscal · E31") },
    { id: "45", label: _t("Gubernamental · E45") },
    { id: "44", label: _t("Regímenes especiales · E44") },
    { id: "46", label: _t("Exportación · E46") },
];
const IDENTIFIED_BUYER_DOCUMENTS = new Set(["31", "45"]);
const CHECKOUT_UNAVAILABLE_DOCUMENTS = new Set(["44", "46"]);
const REQUIRED_LINE_TREATMENTS = { 44: "exempt", 46: "zero_rated" };
const DOMESTIC_TAX_ID = /^[0-9]{9}([0-9]{2})?$/;
const ITBIS_RATES = { itbis_18: 0.18, itbis_16: 0.16 };
const ADDITIONAL_TAX_RATES = { "001": 0.1, "002": 0.02, "003": 0.16, "004": 0.1, "005": 0.17 };
const TAX_INCLUSIVE_DOCUMENTS = new Set(["31", "32", "33", "34", "45"]);
const FOREIGN_IDENTIFIER_MAX_LENGTH = 20;
const E_SERIES = "e";

function hasESeriesRoute(record) {
    return record?.l10n_do_pos_fiscal_family === E_SERIES;
}

const EXPORTER_KINDS = [
    { id: "national_exporter", label: _t("Exportador nacional") },
    { id: "free_zone_business", label: _t("Empresa de zona franca") },
];

const SPECIAL_REGIME_BASIS_KINDS = [
    { id: "special_law", label: _t("Ley especial") },
    { id: "ratified_contract", label: _t("Contrato ratificado") },
    { id: "ratified_agreement", label: _t("Acuerdo ratificado") },
];

const GOVERNMENT_ENTITY_KINDS = [
    { id: "central_government", label: _t("Gobierno central") },
    { id: "decentralized_or_autonomous", label: _t("Descentralizada o autónoma") },
    { id: "social_security", label: _t("Seguridad social") },
    { id: "other_noncommercial_government", label: _t("Otra entidad gubernamental no comercial") },
];

const ELIGIBILITY_PROMPTS = {
    44: {
        kinds: SPECIAL_REGIME_BASIS_KINDS,
        kindField: "timbro_special_regime_basis_kind",
        kindTitle: _t("Base legal del régimen especial"),
        referenceField: "timbro_special_regime_authority_reference",
        referenceTitle: _t("Referencia de autoridad del régimen especial"),
        referencePlaceholder: _t("Referencia requerida para E44"),
    },
    45: {
        kinds: GOVERNMENT_ENTITY_KINDS,
        kindField: "timbro_government_entity_kind",
        kindTitle: _t("Entidad gubernamental"),
        referenceField: "timbro_government_authority_reference",
        referenceTitle: _t("Referencia de autoridad gubernamental"),
        referencePlaceholder: _t("Referencia requerida para E45"),
    },
    46: {
        kinds: EXPORTER_KINDS,
        kindField: "timbro_exporter_kind",
        kindTitle: _t("Clasificación de exportador"),
        referenceField: "timbro_export_authority_reference",
        referenceTitle: _t("Referencia de autoridad de exportación"),
        referencePlaceholder: _t("Referencia requerida para E46"),
    },
};

const CHECKOUT_ACTIVE_STATES = new Set([
    "reserved",
    "creating",
    "collecting",
    "reconciling",
    "releasing",
]);

// The native empty pos.order field list exposes stored projections to the ORM serializer.
// Their source and outcome remain server-owned, so POS sync must reload them from Odoo.
const SERVER_OWNED_FISCAL_FIELDS = new Set([
    "l10n_do_pos_fiscal_family",
    "timbro_operation_id",
    "timbro_operation_status",
    "timbro_fiscal_number",
    "timbro_accepted_at",
    "timbro_signed_document_status",
    "timbro_signed_document_sha256",
    "timbro_signed_document_artifact_id",
    "timbro_printed_representation_status",
    "timbro_printed_representation_sha256",
    "timbro_printed_representation_artifact_id",
    "timbro_printed_representation_profile",
    "timbro_printed_representation_profile_version",
    "timbro_printed_representation_result_code",
    "timbro_printed_representation_size",
    "timbro_printed_representation_page_count",
    "timbro_artifact_archive_status",
    "timbro_last_error_code",
    "timbro_last_error_message",
    "timbro_last_attempt_at",
    "timbro_source_id",
    "timbro_source_version",
]);

function checkoutErrorMessage(error) {
    return (
        error?.data?.message ||
        error?.message ||
        _t("No se pudo preparar el cobro con QR")
    );
}

patch(PosStore.prototype, {
    async checkTimbroSaleReadiness(order) {
        if (
            !hasESeriesRoute(order) ||
            order.isRefund ||
            order.finalized ||
            order.isTimbroCheckoutLocked()
        ) {
            return true;
        }
        try {
            return await this.data.call("pos.config", "check_timbro_sale_readiness", [
                [this.config.id],
                order.timbro_document_code || "32",
                this.session.id,
            ]);
        } catch (error) {
            this.dialog.add(AlertDialog, {
                title: _t("Revisa la factura"),
                body: error?.data?.message || _t("Connect to Odoo to check invoicing before collecting payment"),
            });
            return false;
        }
    },
    async pay() {
        const order = this.getOrder();
        const hasElectronicPayment = order?.payment_ids.some((payment) => payment.isElectronic());
        if (
            order && order.canPay() && !hasElectronicPayment &&
            !(await this.checkTimbroSaleReadiness(order))
        ) {
            return;
        }
        return super.pay(...arguments);
    },
    getDefaultPartnerId() {
        const partnerId =
            hasESeriesRoute(this.session) && this.config.company_id.timbro_final_consumer_partner_id?.id;
        return partnerId || super.getDefaultPartnerId(...arguments);
    },
    async afterProcessServerData() {
        await super.afterProcessServerData(...arguments);
        const warning = this.config._timbro_readiness_warning;
        if (warning) {
            this.notification.add(warning, {
                title: _t("Facturación electrónica"),
                type: "warning",
                sticky: true,
            });
        }
    },
});

/**
 * Timbro's totals: one rounding per ITBIS rate and per additional tax. With
 * tax-inclusive amounts an ITBIS bucket's base is its gross divided by 1 + rate,
 * and the bucket cannot reconcile unless base plus rounded tax equals the gross.
 */
function timbroFiscalTotals(lines, taxInclusive, round) {
    let billable = 0;
    const itbisAmounts = {};
    const additionalBases = {};
    for (const line of lines) {
        const amount = taxInclusive && line.gross !== null ? line.gross : line.net;
        if (line.treatment) {
            itbisAmounts[line.treatment] = (itbisAmounts[line.treatment] || 0) + amount;
        } else {
            billable += amount;
        }
        for (const code of line.codes) {
            const divided =
                taxInclusive && (code === "001" || (code !== "005" && line.treatment === "itbis_18"));
            additionalBases[code] = (additionalBases[code] || 0) + (divided ? amount / 1.18 : amount);
        }
    }
    let tax = 0;
    for (const [treatment, amount] of Object.entries(itbisAmounts)) {
        const rate = ITBIS_RATES[treatment];
        const base = taxInclusive ? round(amount / (1 + rate)) : amount;
        const itbis = round(base * rate);
        if (taxInclusive && round(base + itbis - amount) !== 0) {
            return null;
        }
        billable += base;
        tax += itbis;
    }
    for (const [code, base] of Object.entries(additionalBases)) {
        tax += round(base * ADDITIONAL_TAX_RATES[code]);
    }
    return { tax, total: billable + tax };
}

patch(PosOrder.prototype, {
    serializeForORM() {
        const values = super.serializeForORM(...arguments);
        for (const field of SERVER_OWNED_FISCAL_FIELDS) {
            delete values[field];
        }
        return values;
    },
    setup(vals) {
        super.setup(...arguments);
        const refundedFamilies = [
            ...new Set(
                (this.lines || [])
                    .map((line) => line.refunded_orderline_id?.order_id?.l10n_do_pos_fiscal_family)
                    .filter(Boolean)
            ),
        ];
        const hasSavedFamily = Object.prototype.hasOwnProperty.call(vals || {}, "l10n_do_pos_fiscal_family");
        const sessionFamily = this.session
            ? this.session.l10n_do_pos_fiscal_family
            : this.config.l10n_do_pos_fiscal_family;
        this.l10n_do_pos_fiscal_family = hasSavedFamily
            ? vals.l10n_do_pos_fiscal_family
            : this.isRefund && refundedFamilies.length === 1
              ? refundedFamilies[0]
              : sessionFamily || false;
        if (hasESeriesRoute(this) && !this.isRefund && !this.timbro_document_code) {
            this.timbro_document_code = this.hasTimbroDomesticTaxId() ? "31" : "32";
        }
        this.timbro_checkout_attempt_id = vals.checkout_attempt_id || false;
        this.timbro_checkout_state = vals.checkout_attempt_state || false;
        this.timbro_checkout_payment_status = vals.checkout_payment_status || false;
        this.timbro_checkout_url = vals.checkout_url || false;
        this.timbro_checkout_locked = Boolean(vals.checkout_locked);
    },
    hasTimbroBuyerTaxId() {
        return Boolean(this.partner_id?.vat);
    },
    isTimbroForeignBuyer() {
        return Boolean(this.partner_id?.timbro_foreign_buyer);
    },
    hasTimbroDomesticTaxId() {
        return this.hasTimbroBuyerTaxId() && !this.isTimbroForeignBuyer();
    },
    hasTimbroValidDomesticTaxId() {
        return (
            this.hasTimbroDomesticTaxId() && DOMESTIC_TAX_ID.test(this.partner_id.vat.replace(/[- ]/g, ""))
        );
    },
    hasTimbroForeignIdentifier() {
        return (
            this.hasTimbroBuyerTaxId() &&
            this.isTimbroForeignBuyer() &&
            this.partner_id.vat.length <= FOREIGN_IDENTIFIER_MAX_LENGTH
        );
    },
    getTimbroSpecialRegimeBuyerKind() {
        return this.partner_id?.timbro_commercial_e44_buyer_kind || false;
    },
    allowsTimbroCheckout() {
        return !CHECKOUT_UNAVAILABLE_DOCUMENTS.has(this.timbro_document_code);
    },
    getTimbroDocumentChoices() {
        const domestic = this.hasTimbroDomesticTaxId();
        const specialRegime = Boolean(this.getTimbroSpecialRegimeBuyerKind());
        const foreign = this.isTimbroForeignBuyer();
        return DOCUMENTS.filter(
            (item) =>
                (domestic || !IDENTIFIED_BUYER_DOCUMENTS.has(item.id)) &&
                (specialRegime || item.id !== "44") &&
                (foreign || item.id !== "46")
        );
    },
    /**
     * Mirrors the connector: Timbro must reproduce Odoo's tax and total from net
     * prices or, when every ITBIS line has its ITBIS included, from gross prices.
     */
    hasTimbroReconcilableTotals() {
        const fiscalPosition = this.fiscal_position_id;
        const round = (amount) => this.currency.round(amount);
        const lines = [];
        let nonBillable = 0;
        for (const line of this.lines) {
            const taxes = fiscalPosition
                ? fiscalPosition.getTaxesAfterFiscalPosition(line.tax_ids)
                : line.tax_ids;
            const baseTaxes = taxes.filter((tax) => tax.l10n_do_fiscal_tax_treatment);
            const treatment = baseTaxes.length === 1 && baseTaxes[0].l10n_do_fiscal_tax_treatment;
            if (treatment === "non_billable") {
                nonBillable += line.priceIncl;
                continue;
            }
            const details = line.prices;
            const baseTaxIds = new Set(baseTaxes.map((tax) => tax.id));
            const baseTaxAmount = details.taxes_data
                .filter((taxData) => baseTaxIds.has(taxData.tax.id))
                .reduce((sum, taxData) => sum + taxData.raw_tax_amount_currency, 0);
            lines.push({
                treatment: ITBIS_RATES[treatment] ? treatment : false,
                net: round(details.raw_total_excluded_currency),
                gross:
                    ITBIS_RATES[treatment] && baseTaxes[0].price_include
                        ? round(details.raw_total_excluded_currency + baseTaxAmount)
                        : null,
                codes: taxes
                    .map(
                        (tax) =>
                            tax.timbro_special_regime_additional_code ||
                            (tax.l10n_do_fiscal_additional_tax === "legal_tip" && "001")
                    )
                    .filter(Boolean),
            });
        }
        const expectedTax = round(this.amountTaxes);
        const expectedTotal = round(this.priceIncl - nonBillable);
        const itbisLines = lines.filter((line) => line.treatment);
        const representations = [false];
        if (
            TAX_INCLUSIVE_DOCUMENTS.has(this.timbro_document_code) &&
            itbisLines.length &&
            itbisLines.every((line) => line.gross !== null)
        ) {
            representations.unshift(true);
        }
        return representations.some((taxInclusive) => {
            const totals = timbroFiscalTotals(lines, taxInclusive, round);
            return (
                totals &&
                this.currency.isZero(totals.tax - expectedTax) &&
                this.currency.isZero(totals.total - expectedTotal)
            );
        });
    },
    hasTimbroLineTaxesFor(code) {
        const treatment = REQUIRED_LINE_TREATMENTS[code];
        const fiscalPosition = this.fiscal_position_id;
        return this.lines.every((line) => {
            const taxes = fiscalPosition
                ? fiscalPosition.getTaxesAfterFiscalPosition(line.tax_ids)
                : line.tax_ids;
            const baseTaxes = taxes.filter((tax) => tax.l10n_do_fiscal_tax_treatment);
            const additionalTaxes = taxes.filter((tax) => !tax.l10n_do_fiscal_tax_treatment);
            if (baseTaxes.length !== 1 || baseTaxes[0].l10n_do_fiscal_tax_treatment !== treatment) {
                return false;
            }
            if (code === "44") {
                return additionalTaxes.every(
                    (tax) =>
                        tax.timbro_special_regime_additional_code &&
                        tax.l10n_do_fiscal_additional_tax === "none"
                );
            }
            return additionalTaxes.length === 0;
        });
    },
    setPartner(partner) {
        super.setPartner(...arguments);
        if (!hasESeriesRoute(this) || this.isRefund) {
            return;
        }
        if (this.timbro_document_code === "44" && this.getTimbroSpecialRegimeBuyerKind()) {
            return;
        }
        if (this.timbro_document_code === "46" && this.isTimbroForeignBuyer()) {
            return;
        }
        if (!this.hasTimbroDomesticTaxId()) {
            this.setTimbroDocumentCode("32");
        } else if (this.timbro_document_code !== "45") {
            this.setTimbroDocumentCode("31");
        }
    },
    getTimbroDocumentLabel() {
        return DOCUMENTS.find((item) => item.id === this.timbro_document_code)?.label || _t("Tipo de factura");
    },
    setTimbroDocumentCode(code) {
        this.assertEditable();
        this.timbro_document_code = code;
        if (code !== "45") {
            this.timbro_government_entity_kind = false;
            this.timbro_government_authority_reference = false;
        }
        if (code !== "44") {
            this.timbro_special_regime_basis_kind = false;
            this.timbro_special_regime_authority_reference = false;
        }
        if (code !== "46") {
            this.timbro_exporter_kind = false;
            this.timbro_export_authority_reference = false;
        }
        this.setToInvoice(true);
    },
    getTimbroBlockingIssue() {
        const code = this.timbro_document_code;
        if (!code) {
            return _t("Elige el tipo de factura antes de cobrar.");
        }
        if (code === "31" && !this.hasTimbroDomesticTaxId()) {
            return _t(
                "Para crédito fiscal, el cliente necesita un RNC o una cédula. Búscalo o elige Consumidor final."
            );
        }
        if (code === "45" && !this.hasTimbroDomesticTaxId()) {
            return _t(
                "Para una factura gubernamental, el cliente necesita el RNC de la entidad. Búscalo o elige Consumidor final."
            );
        }
        if (
            code === "45" &&
            !(this.timbro_government_entity_kind && this.timbro_government_authority_reference?.trim())
        ) {
            return _t("Para una factura gubernamental, elige la entidad y escribe la referencia de autoridad.");
        }
        const specialRegimeBuyerKind = this.getTimbroSpecialRegimeBuyerKind();
        if (code === "44" && !specialRegimeBuyerKind) {
            return _t(
                "Para regímenes especiales, el cliente debe estar marcado como comprador E44. Búscalo o elige Consumidor final."
            );
        }
        if (
            code === "44" &&
            specialRegimeBuyerKind === "domestic" &&
            !this.hasTimbroValidDomesticTaxId()
        ) {
            return _t("Para regímenes especiales, el cliente necesita un RNC o una cédula dominicana.");
        }
        if (
            code === "44" &&
            specialRegimeBuyerKind === "foreign_diplomat" &&
            !this.hasTimbroForeignIdentifier()
        ) {
            return _t(
                "Para regímenes especiales a un diplomático, el cliente necesita identidad extranjera y su identificación."
            );
        }
        if (
            code === "44" &&
            !(
                this.timbro_special_regime_basis_kind &&
                this.timbro_special_regime_authority_reference?.trim()
            )
        ) {
            return _t("Para regímenes especiales, elige la base legal y escribe la referencia de autoridad.");
        }
        if (code === "46" && !this.hasTimbroForeignIdentifier()) {
            return _t(
                "Para exportación, el cliente debe ser del exterior y tener su identificación. Búscalo o elige Consumidor final."
            );
        }
        if (
            code === "46" &&
            !(this.timbro_exporter_kind && this.timbro_export_authority_reference?.trim())
        ) {
            return _t("Para exportación, elige la clasificación de exportador y escribe la referencia de autoridad.");
        }
        if (code === "44" && !this.hasTimbroLineTaxesFor(code)) {
            return _t("Para regímenes especiales, todas las líneas deben llevar un impuesto exento.");
        }
        if (code === "46" && !this.hasTimbroLineTaxesFor(code)) {
            return _t("Para exportación, todas las líneas deben llevar ITBIS tasa cero, sin impuestos adicionales.");
        }
        if (
            code === "32" &&
            !this.hasTimbroBuyerTaxId() &&
            this.priceIncl >= this.config._timbro_consumer_identity_threshold
        ) {
            return _t("Para ventas de RD$250,000 o más, agrega el RNC o la cédula del cliente.");
        }
        return this.getTimbroTotalsIssue();
    },
    getTimbroTotalsIssue() {
        if (this.hasTimbroReconcilableTotals()) {
            return false;
        }
        return _t(
            "El ITBIS de esta venta no cuadra al centavo con la factura electrónica. Cambia el precio o la cantidad de un producto con ITBIS incluido e inténtalo otra vez."
        );
    },
    applyTimbroCheckoutProjection(projection) {
        this.timbro_checkout_attempt_id = projection.attemptId || false;
        this.timbro_checkout_state = projection.state || false;
        this.timbro_checkout_payment_status = projection.paymentStatus || false;
        this.timbro_checkout_url = projection.checkoutUrl || false;
        this.timbro_checkout_locked = Boolean(projection.isLocked);
        return projection;
    },
    isTimbroCheckoutLocked() {
        return (
            this.timbro_checkout_locked || CHECKOUT_ACTIVE_STATES.has(this.timbro_checkout_state)
        );
    },
    get hasTimbroCapturedPayment() {
        return this.payment_ids.some((payment) => payment.isElectronic() && payment.isDone());
    },
    assertEditable() {
        if (this.isTimbroCheckoutLocked()) {
            throw new Error(_t("Esta cuenta está reservada para un cobro con QR"));
        }
        return super.assertEditable(...arguments);
    },
    canPay() {
        if (this.isTimbroCheckoutLocked()) {
            return false;
        }
        return super.canPay(...arguments);
    },
});

patch(ControlButtons.prototype, {
    async clickTimbroDocument() {
        const order = this.currentOrder;
        const selected = await makeAwaitable(this.dialog, SelectionPopup, {
            title: _t("Tipo de factura"),
            list: order.getTimbroDocumentChoices().map((item) => ({
                id: item.id,
                label: item.label,
                isSelected: item.id === order.timbro_document_code,
                item: item.id,
            })),
        });
        if (!selected) {
            return;
        }
        order.setTimbroDocumentCode(selected);
        const eligibility = ELIGIBILITY_PROMPTS[selected];
        if (eligibility) {
            await this._timbroAskEligibility(order, eligibility);
        }
    },
    async _timbroAskEligibility(order, eligibility) {
        const kind = await makeAwaitable(this.dialog, SelectionPopup, {
            title: eligibility.kindTitle,
            list: eligibility.kinds.map((item) => ({
                id: item.id,
                label: item.label,
                isSelected: item.id === order[eligibility.kindField],
                item: item.id,
            })),
        });
        if (!kind) {
            return;
        }
        const authorityReference = await makeAwaitable(this.dialog, TextInputPopup, {
            title: eligibility.referenceTitle,
            placeholder: eligibility.referencePlaceholder,
            startingValue: order[eligibility.referenceField] || "",
        });
        if (authorityReference) {
            order[eligibility.kindField] = kind;
            order[eligibility.referenceField] = authorityReference;
        }
    },
    async _timbroCheckoutCall(method, order) {
        const projection = await this.pos.data.call("pos.order", method, [[order.id]]);
        return order.applyTimbroCheckoutProjection(projection);
    },
    async clickTimbroCheckout() {
        let order = this.currentOrder;
        if (!order || order.isEmpty()) {
            this.dialog.add(AlertDialog, {
                title: _t("Cuenta vacía"),
                body: _t("Agrega un producto antes de cobrar con QR."),
            });
            return;
        }
        const totalsIssue = !order.isTimbroCheckoutLocked() && order.getTimbroTotalsIssue();
        if (totalsIssue) {
            this.dialog.add(AlertDialog, {
                title: _t("Revisa la factura"),
                body: totalsIssue,
            });
            return;
        }
        try {
            if (!order.isTimbroCheckoutLocked()) {
                const syncedOrders = await this.pos.syncAllOrders({
                    orders: [order],
                    throw: true,
                    force: true,
                });
                order = syncedOrders?.find((candidate) => candidate.uuid === order.uuid) || order;
            }
            if (typeof order.id !== "number") {
                throw new Error(_t("La cuenta todavía no está guardada en Odoo"));
            }
            await this._timbroCheckoutCall("action_timbro_checkout_reserve", order);
            const projection = await this._timbroCheckoutCall(
                "action_timbro_checkout_process",
                order
            );
            const print = () =>
                this.pos.ticketPrinter.printOrderReceipt({ order, printBillActionTriggered: true });
            if (projection.checkoutUrl) {
                await print();
            }
            this.dialog.add(TimbroCheckoutDialog, {
                initialProjection: projection,
                onCancel: () => this._timbroCheckoutCall("action_timbro_checkout_cancel", order),
                onPrint: print,
                onRefresh: () => this._timbroCheckoutCall("action_timbro_checkout_process", order),
            });
        } catch (error) {
            this.dialog.add(AlertDialog, {
                title: _t("El cobro con QR no está disponible"),
                body: checkoutErrorMessage(error),
            });
        }
    },
});

patch(GeneratePrinterData.prototype, {
    generateReceiptData() {
        const data = super.generateReceiptData(...arguments);
        const url = !this.order.finalized && this.order.timbro_checkout_url;
        data.extra_data.timbro_checkout_qr = url ? this.generateQrCode(url) : false;
        data.extra_data.timbro_fiscal_status = this.timbroFiscalStatus();
        data.extra_data.timbro_fiscal_number =
            data.extra_data.timbro_fiscal_status === "fiscal_issued"
                ? this.order.timbro_receipt_fiscal_number || false
                : false;
        return data;
    },
    timbroFiscalStatus() {
        if (!hasESeriesRoute(this.order) || !this.order.finalized || this.order.isRefund) {
            return false;
        }
        return this.order.timbro_fiscal_state || "fiscal_pending";
    },
});

patch(OrderPaymentValidation.prototype, {
    shouldDownloadInvoice() {
        if (hasESeriesRoute(this.pos.getOrder())) {
            return false;
        }
        return super.shouldDownloadInvoice(...arguments);
    },
    async isOrderValid(isForceValidate) {
        const issue =
            hasESeriesRoute(this.order) && !this.order.isRefund && this.order.getTimbroBlockingIssue();
        if (issue) {
            this.pos.dialog.add(AlertDialog, {
                title: _t("Revisa la factura"),
                body: issue,
            });
            return false;
        }
        if (!this.order.hasTimbroCapturedPayment && !(await this.pos.checkTimbroSaleReadiness(this.order))) {
            return false;
        }
        return super.isOrderValid(...arguments);
    },
});

patch(PaymentScreen.prototype, {
    async addNewPaymentLine(paymentMethod, args = {}) {
        if (!(await this.pos.checkTimbroSaleReadiness(this.currentOrder))) {
            return false;
        }
        return super.addNewPaymentLine(...arguments);
    },
    get configPaymentMethods() {
        const methods = super.configPaymentMethods;
        const checkoutMethodId = this.pos.config.checkout_payment_method_id?.id;
        const order = this.currentOrder;
        if (
            !checkoutMethodId ||
            (order?.isRefund && order.refunded_order_id?.checkout_attempt_state === "succeeded")
        ) {
            return methods;
        }
        return methods.filter((method) => method.id !== checkoutMethodId);
    },
});

patch(TicketScreen.prototype, {
    async onDoRefund() {
        const sale = this.getSelectedOrder();
        if (
            hasESeriesRoute(sale) &&
            sale &&
            sale.timbro_fiscal_state !== "fiscal_issued"
        ) {
            this.dialog.add(AlertDialog, {
                title: _t("Reembolso"),
                body: _t(
                    "Esta venta todavía no tiene su factura aceptada. Espera a que esté emitida y vuelve a intentar el reembolso."
                ),
            });
            return;
        }
        await super.onDoRefund(...arguments);
        const refund = this.pos.getOrder();
        if (refund?.isRefund && sale) {
            refund.l10n_do_pos_fiscal_family = sale.l10n_do_pos_fiscal_family || false;
            if (hasESeriesRoute(sale)) {
                refund.timbro_document_code = false;
            }
        }
    },
});
