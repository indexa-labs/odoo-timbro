import { registry } from "@web/core/registry";

const checklist = "#timbro_setup_checklist";

registry.category("web_tour.tours").add("l10n_do_timbro_checklist_certificate", {
    steps: () => [
        {
            content: "the checklist asks for the test certificate and links to the Timbro page that takes it",
            trigger: `${checklist} [data-mode='test'] li[data-code='signing_certificate_required']:contains('Upload your signing certificate') a[href='https://app.timbro.do/onboarding']`,
        },
        {
            content: "live asks for it too, for the types it names",
            trigger: `${checklist} [data-mode='live'] li[data-code='signing_certificate_required']:contains('Affects: E31, E32')`,
        },
        {
            content: "no sequence is asked for before the certificate",
            trigger: `${checklist}:not(:has(li[data-code='sequence_required']))`,
        },
    ],
});

registry.category("web_tour.tours").add("l10n_do_timbro_checklist_sequences", {
    steps: () => [
        {
            content: "test mode is ready",
            trigger: `${checklist} [data-mode='test']:contains('Ready to issue e-CF.')`,
        },
        {
            content: "live asks for the e-NCF sequences and links to where they are recorded",
            trigger: `${checklist} [data-mode='live'] li[data-code='sequence_required']:contains('Record your e-NCF sequences') a[href='https://app.timbro.do/invoices/sequences']`,
        },
        {
            content: "send a test invoice",
            trigger: `${checklist} button[name='action_timbro_send_test_invoice']`,
            run: "click",
        },
        {
            content: "the notification shows the DGII's answer",
            trigger: ".o_notification:contains('Accepted by the DGII.')",
        },
        {
            content: "the checklist keeps the result",
            trigger: `${checklist} .o_timbro_test_invoice[data-status='accepted']:contains('E320000000001')`,
        },
    ],
});
