import * as Notification from "@point_of_sale/../tests/generic_helpers/notification_util";
import * as Utils from "@pos_self_order/../tests/tours/utils/common";
import * as ConfirmationPage from "@pos_self_order/../tests/tours/utils/confirmation_page_util";
import * as ProductPage from "@pos_self_order/../tests/tours/utils/product_page_util";
import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("pos_self_order_timbro_qr_payment", {
    steps: () => [
        Utils.clickBtn("Order Now"),
        ProductPage.clickCategory("Kiosk test"),
        ProductPage.clickProduct("Kiosk good"),
        Utils.clickBtn("Checkout"),
        Utils.clickBtn("Pay"),
        Utils.checkQRCodeGenerated(),
        Notification.has("The card has insufficient funds.", "warning"),
        ConfirmationPage.isShown(),
        {
            content: "the kiosk confirms the paid order",
            trigger: ".confirmation-page h1:contains(\"We're preparing your order!\")",
        },
    ],
});
