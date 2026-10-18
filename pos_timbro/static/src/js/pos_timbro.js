import { patch } from "@web/core/utils/patch";
import { delay } from "@web/core/utils/concurrency";
import { _t } from "@web/core/l10n/translation";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import {
    SelectionPopup,
} from "@point_of_sale/app/components/popups/selection_popup/selection_popup";
import {
    TextInputPopup,
} from "@point_of_sale/app/components/popups/text_input_popup/text_input_popup";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { GeneratePrinterData } from "@point_of_sale/app/utils/printer/generate_printer_data";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";
import { TicketScreen } from "@point_of_sale/app/screens/ticket_screen/ticket_screen";
import { FeedbackScreen } from "@point_of_sale/app/screens/feedback_screen/feedback_screen";
import { PosTicketPrinterPlugin } from "@point_of_sale/app/plugins/pos_ticket_printer_plugin";
import { hasExactUnitPrice, ITBIS_RATES, timbroFiscalTotals } from "./fiscal_totals";

const REQUIRED_LINE_TREATMENTS = { 44: "exempt", 46: "zero_rated" };
const SPECIAL_REGIME_BUYER_KINDS = { special_regime: "domestic", foreign_diplomat: "foreign_diplomat" };
const BASE_TAX_CLASSIFICATIONS = new Set(["itbis_18", "itbis_16", "zero_rated", "exempt", "non_billable"]);
const FOREIGN_IDENTIFIER_MAX_LENGTH = 20;
const E_SERIES = "e";

function isESeries(record) {
    return record?.l10n_do_pos_fiscal_family === E_SERIES;
}

// Timbro accepted TesteCF sales about 7 s after payment, so a ticket waits that long to print as the factura.
const ACCEPTANCE_WAIT_MS = 12000;
// Timbro is still working on these: "verifying" (fiscal_unknown) settles without anyone acting.
const IN_PROGRESS_FISCAL_STATES = new Set(["fiscal_pending", "fiscal_unknown"]);

/** Re-read, in place, the e-CF of a sale still in progress, for up to `waitMs`; offline keeps what it has. */
async function refreshTimbroOrder(data, order, waitMs = 0) {
    const deadline = Date.now() + waitMs;
    while (IN_PROGRESS_FISCAL_STATES.has(order?.timbro_fiscal_state)) {
        try {
            await data.read("pos.order", [order.id], ["timbro_fiscal_state", "timbro_receipt_identity", "write_date"]);
        } catch {
            return;
        }
        if (Date.now() >= deadline) {
            return;
        }
        await delay(1000);
    }
}

const EXPORTER_KINDS = [
    { id: "national_exporter", label: _t("National exporter") },
    { id: "free_zone_business", label: _t("Free zone company") },
];

const SPECIAL_REGIME_BASIS_KINDS = [
    { id: "special_law", label: _t("Special law") },
    { id: "ratified_contract", label: _t("Ratified contract") },
    { id: "ratified_agreement", label: _t("Ratified agreement") },
];

const GOVERNMENT_ENTITY_KINDS = [
    { id: "central_government", label: _t("Central government") },
    { id: "decentralized_or_autonomous", label: _t("Decentralized or autonomous") },
    { id: "social_security", label: _t("Social security") },
    { id: "other_noncommercial_government", label: _t("Other non-commercial government entity") },
];

// The E44 and E46 sale details the cashier enters. An E45 takes its entity from the customer.
const ELIGIBILITY_PROMPTS = {
    44: {
        kinds: SPECIAL_REGIME_BASIS_KINDS,
        kindField: "l10n_do_special_regime_basis_kind",
        kindTitle: _t("Special regime legal basis"),
        referenceField: "l10n_do_special_regime_authority_reference",
        referenceTitle: _t("Special regime authority reference"),
        referencePlaceholder: _t("Reference required for E44"),
    },
    46: {
        kinds: EXPORTER_KINDS,
        kindField: "l10n_do_exporter_kind",
        kindTitle: _t("Exporter classification"),
        referenceField: "l10n_do_export_authority_reference",
        referenceTitle: _t("Export authority reference"),
        referencePlaceholder: _t("Reference required for E46"),
    },
};

// The native empty pos.order field list exposes these stored fields to the ORM serializer.
// They remain server-owned, so POS sync must reload them from Odoo.
const SERVER_OWNED_FISCAL_FIELDS = new Set(["l10n_do_pos_fiscal_family", "timbro_fiscal_state"]);

patch(PosStore.prototype, {
    async checkTimbroSaleReadiness(order) {
        if (!isESeries(order) || order.isRefund || order.finalized) {
            return true;
        }
        try {
            return await this.data.call("pos.config", "check_timbro_sale_readiness", [
                [this.config.id],
                order.l10n_do_document_code || "32",
                this.session.id,
            ]);
        } catch (error) {
            this.dialog.add(AlertDialog, {
                title: _t("Review the invoice"),
                body: error?.data?.message || _t("Connect to Odoo to check invoicing before collecting payment."),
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
    async afterProcessServerData() {
        await super.afterProcessServerData(...arguments);
        const warning = this.config._timbro_readiness_warning;
        if (warning) {
            this.notification.add(warning, {
                title: _t("Electronic invoices"),
                type: "warning",
                sticky: true,
            });
        }
    },
});

patch(PosOrder.prototype, {
    serializeForORM() {
        const values = super.serializeForORM(...arguments);
        for (const field of SERVER_OWNED_FISCAL_FIELDS) {
            delete values[field];
        }
        return values;
    },
    getL10nDoDocumentPrefix() {
        if (!isESeries(this)) {
            return super.getL10nDoDocumentPrefix(...arguments);
        }
        return this.l10n_do_document_code ? `E${this.l10n_do_document_code}` : false;
    },
    setL10nDoDocumentPrefix(prefix) {
        if (!isESeries(this)) {
            return super.setL10nDoDocumentPrefix(...arguments);
        }
        this.setTimbroDocumentCode(prefix.slice(1));
    },
    getL10nDoBuyerIssue() {
        const issue = super.getL10nDoBuyerIssue(...arguments);
        if (issue || !isESeries(this)) {
            return issue;
        }
        const code = this.l10n_do_document_code;
        const partner = this.getPartner();
        if (code === "45" && !partner?.l10n_do_tax_id_valid) {
            return _t("A Comprobante Gubernamental (E45) needs the entity's valid RNC. Correct it in the customer's details.");
        }
        if (code === "45" && !this.l10n_do_government_entity_kind) {
            return _t("A Comprobante Gubernamental (E45) needs the type of government entity. Choose it in the customer's details.");
        }
        const specialRegimeBuyerKind = this.getTimbroSpecialRegimeBuyerKind();
        if (code === "44" && !specialRegimeBuyerKind) {
            return _t("For special regimes, choose a special-regime buyer identity in the customer's details.");
        }
        if (code === "44" && specialRegimeBuyerKind === "domestic" && !partner?.l10n_do_tax_id_valid) {
            return _t("For special regimes, the customer needs a valid Dominican RNC or cédula.");
        }
        if (code === "44" && specialRegimeBuyerKind === "foreign_diplomat" && !this.hasTimbroForeignIdentifier()) {
            return _t("For special regimes with a diplomat, add the diplomat's identification.");
        }
        if (code === "46" && !this.hasTimbroForeignIdentifier()) {
            return _t("For exports, the customer must be from abroad and have their identification.");
        }
        return false;
    },
    hasTimbroBuyerTaxId() {
        return Boolean(this.partner_id?.vat);
    },
    hasTimbroForeignIdentifier() {
        return (
            this.hasTimbroBuyerTaxId() &&
            Boolean(this.partner_id.l10n_do_foreign_buyer) &&
            this.partner_id.vat.length <= FOREIGN_IDENTIFIER_MAX_LENGTH
        );
    },
    getTimbroSpecialRegimeBuyerKind() {
        return SPECIAL_REGIME_BUYER_KINDS[this.partner_id?.l10n_do_commercial_buyer_identity] || false;
    },
    /**
     * Mirrors the connector: Timbro must reproduce Odoo's tax and total from the
     * exact line amounts, rounding once per tax group.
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
            const baseTaxes = taxes.filter((tax) => BASE_TAX_CLASSIFICATIONS.has(tax.l10n_do_tax_classification));
            const treatment = baseTaxes.length === 1 && baseTaxes[0].l10n_do_tax_classification;
            if (treatment === "non_billable") {
                nonBillable += line.priceIncl;
                continue;
            }
            const details = line.prices;
            const baseTaxIds = new Set(baseTaxes.map((tax) => tax.id));
            const baseTaxAmount = details.taxes_data
                .filter((taxData) => baseTaxIds.has(taxData.tax.id))
                .reduce((sum, taxData) => sum + taxData.raw_tax_amount_currency, 0);
            const included = Boolean(ITBIS_RATES[treatment] && baseTaxes[0].price_include);
            lines.push({
                treatment,
                included,
                amount: included
                    ? details.raw_total_excluded_currency + baseTaxAmount
                    : details.raw_total_excluded_currency,
                base: details.raw_total_excluded_currency,
                codes: taxes
                    .map(
                        (tax) =>
                            tax.l10n_do_special_regime_additional_code ||
                            (tax.l10n_do_tax_classification === "legal_tip" && "001")
                    )
                    .filter(Boolean),
            });
        }
        const totals = timbroFiscalTotals(lines, round);
        return (
            this.currency.isZero(totals.tax - round(this.amountTaxes)) &&
            this.currency.isZero(totals.total - round(this.priceIncl - nonBillable))
        );
    },
    hasTimbroLineTaxesFor(code) {
        const treatment = REQUIRED_LINE_TREATMENTS[code];
        const fiscalPosition = this.fiscal_position_id;
        return this.lines.every((line) => {
            const taxes = fiscalPosition
                ? fiscalPosition.getTaxesAfterFiscalPosition(line.tax_ids)
                : line.tax_ids;
            const baseTaxes = taxes.filter((tax) => BASE_TAX_CLASSIFICATIONS.has(tax.l10n_do_tax_classification));
            const additionalTaxes = taxes.filter(
                (tax) => !BASE_TAX_CLASSIFICATIONS.has(tax.l10n_do_tax_classification)
            );
            if (baseTaxes.length !== 1 || baseTaxes[0].l10n_do_tax_classification !== treatment) {
                return false;
            }
            if (code === "44") {
                return additionalTaxes.every(
                    (tax) => tax.l10n_do_tax_classification === "special_regime_additional"
                );
            }
            return additionalTaxes.length === 0;
        });
    },
    setPartner(partner) {
        if (isESeries(this) && !this.isRefund && partner !== this.partner_id) {
            // The government entity belongs to the previous customer.
            this.l10n_do_government_entity_kind = false;
        }
        super.setPartner(...arguments);
    },
    setTimbroDocumentCode(code) {
        this.assertEditable();
        this.l10n_do_document_code = code;
        if (code === "45") {
            this.l10n_do_government_entity_kind =
                this.partner_id?.l10n_do_government_entity_kind || this.l10n_do_government_entity_kind || false;
        } else {
            this.l10n_do_government_entity_kind = false;
        }
        // Odoo fills the E45 authority reference from the entity's RNC.
        this.l10n_do_government_authority_reference = false;
        if (code !== "44") {
            this.l10n_do_special_regime_basis_kind = false;
            this.l10n_do_special_regime_authority_reference = false;
        }
        if (code !== "46") {
            this.l10n_do_exporter_kind = false;
            this.l10n_do_export_authority_reference = false;
        }
        this.setToInvoice(true);
    },
    getTimbroBlockingIssue() {
        const code = this.l10n_do_document_code;
        if (!code) {
            return _t("Choose the invoice type before collecting payment.");
        }
        if (
            code === "44" &&
            !(
                this.l10n_do_special_regime_basis_kind &&
                this.l10n_do_special_regime_authority_reference?.trim()
            )
        ) {
            return _t("For special regimes, choose the legal basis and enter the authority reference.");
        }
        if (
            code === "46" &&
            !(this.l10n_do_exporter_kind && this.l10n_do_export_authority_reference?.trim())
        ) {
            return _t("For exports, choose the exporter classification and enter the authority reference.");
        }
        if (code === "44" && !this.hasTimbroLineTaxesFor(code)) {
            return _t("For special regimes, every line must have an exempt tax.");
        }
        if (code === "46" && !this.hasTimbroLineTaxesFor(code)) {
            return _t("For exports, every line must have zero-rated ITBIS, with no additional taxes.");
        }
        if (
            code === "32" &&
            !(this.partner_id?.l10n_do_tax_id_valid || this.hasTimbroForeignIdentifier()) &&
            this.priceIncl >= this.config._l10n_do_consumer_identity_threshold
        ) {
            return _t("For sales of RD$ 250,000.00 or more, add the customer's RNC or cédula.");
        }
        return this.getTimbroTotalsIssue();
    },
    getTimbroTotalsIssue() {
        const inexactLine = this.lines.find((line) => !hasExactUnitPrice(line.price_unit, line.discount));
        if (inexactLine) {
            return _t(
                "The price of “%s” with its discount needs more than four decimals per unit. The DGII allows four decimals per unit. Adjust the line's price or discount and try again.",
                inexactLine.getFullProductName()
            );
        }
        if (this.hasTimbroReconcilableTotals()) {
            return false;
        }
        if (this.company.tax_calculation_rounding_method === "round_per_line") {
            return _t(
                "This company rounds tax on each line, while Timbro rounds it once per tax, like the “Round per Tax” method. Ask an administrator to change it in Invoicing › Configuration › Settings, under “Tax Calculation Rounding Method”, by choosing “Round per Tax”."
            );
        }
        return _t(
            "Odoo rounds once per document and Timbro rounds once per tax, so a sale with several taxes and line amounts with fractions of a cent can differ by one cent. Adjust the quantity or price so each tax amount is in exact cents, or split the sale, and try again."
        );
    },
    get hasTimbroCapturedPayment() {
        return this.payment_ids.some((payment) => payment.isElectronic() && payment.isDone());
    },
});

patch(GeneratePrinterData.prototype, {
    generateReceiptData() {
        const data = super.generateReceiptData(...arguments);
        data.extra_data.timbro_fiscal_status = this.timbroFiscalStatus();
        const identity = this.order.timbro_receipt_identity;
        if (identity) {
            data.extra_data.timbro_identity = identity;
            data.image.timbro_verification_qr = this.generateQrCode(identity.url);
            data.conditions.use_self_invoicing = false;
        }
        return data;
    },
    timbroFiscalStatus() {
        if (!isESeries(this.order) || !this.order.finalized) {
            return false;
        }
        return this.order.timbro_fiscal_state || "fiscal_pending";
    },
});

patch(OrderPaymentValidation.prototype, {
    async isOrderValid(isForceValidate) {
        if (!this.checkL10nDoBuyer()) {
            return false;
        }
        const issue =
            isESeries(this.order) && !this.order.isRefund && this.order.getTimbroBlockingIssue();
        if (issue) {
            this.pos.dialog.add(AlertDialog, {
                title: _t("Review the invoice"),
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

patch(PosTicketPrinterPlugin.prototype, {
    async printOrderReceipt({ order } = {}) {
        // Core does not wait on printing, so the register keeps selling while the ticket waits for the DGII.
        await refreshTimbroOrder(this.data, order, ACCEPTANCE_WAIT_MS);
        return super.printOrderReceipt(...arguments);
    },
});

patch(FeedbackScreen.prototype, {
    get l10nDoFiscalDocument() {
        const identity = this.currentOrder?.timbro_receipt_identity;
        return identity ? { label: identity.document, number: identity.number } : super.l10nDoFiscalDocument;
    },
});

patch(PaymentScreen.prototype, {
    async completeL10nDoDocument() {
        await super.completeL10nDoDocument(...arguments);
        const order = this.currentOrder;
        const code = isESeries(order) && order.l10n_do_document_code;
        if (code === "45" && !order.l10n_do_government_entity_kind) {
            await this._timbroAskGovernmentEntity(order);
        }
        const eligibility = ELIGIBILITY_PROMPTS[code];
        if (eligibility && !(order[eligibility.kindField] && order[eligibility.referenceField]?.trim())) {
            await this._timbroAskEligibility(order, eligibility);
        }
    },
    async _timbroAskGovernmentEntity(order) {
        const kind = await makeAwaitable(this.dialog, SelectionPopup, {
            title: _t("Government entity"),
            list: GOVERNMENT_ENTITY_KINDS.map((item) => ({ id: item.id, label: item.label, item: item.id })),
        });
        if (!kind) {
            return;
        }
        order.l10n_do_government_entity_kind = kind;
        const partner = order.getPartner();
        if (partner && !partner.parent_name) {
            // The entity kind is a fact of the customer: keep it for their next sale.
            try {
                await this.pos.data.ormWrite("res.partner", [partner.id], { l10n_do_government_entity_kind: kind }, false);
                await this.pos.data.read("res.partner", [partner.id]);
            } catch {
                // The sale keeps the entity even when the cashier cannot update the customer.
            }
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
    async addNewPaymentLine(paymentMethod, args = {}) {
        if (!(await this.pos.checkTimbroSaleReadiness(this.currentOrder))) {
            return false;
        }
        return super.addNewPaymentLine(...arguments);
    },
});

patch(TicketScreen.prototype, {
    async onDoRefund() {
        const sale = this.getSelectedOrder();
        // The DGII may have accepted the sale since the register cached it.
        await refreshTimbroOrder(this.pos.data, sale);
        if (
            isESeries(sale) &&
            sale &&
            sale.timbro_fiscal_state !== "fiscal_issued"
        ) {
            this.dialog.add(AlertDialog, {
                title: _t("Refund"),
                body: _t(
                    "This sale does not have an accepted invoice yet. Try again once it is issued."
                ),
            });
            return;
        }
        await super.onDoRefund(...arguments);
        const refund = this.pos.getOrder();
        if (refund?.isRefund && sale) {
            refund.l10n_do_pos_fiscal_family = sale.l10n_do_pos_fiscal_family || false;
            if (isESeries(sale)) {
                refund.l10n_do_document_code = false;
            }
        }
    },
});
