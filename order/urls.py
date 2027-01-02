from django.urls import path
from .export_views import (
    OrderExportCSVView, OrderProductRequirementView, OrderShortDetailView, OrderRequestShortDetailView, BDCourierCheck, OrderRefreshView, OrderHistoryView
)
from .api_views import (
    DeliveryOptionListAPIView, 
     
    ShipmentSerializerAPIView, 
    OrderListAPIView, 
    OrderDetailAPIView,
    CheckoutSummaryAPIView, 
    PlaceOrderAPIView,
    CustomerAddressListAPIView,
    CustomerAddressDetailAPIView,
    ParcelView,
    # SteadfastWebhookView,
)

from .webhook_views import SteadfastWebhookAPIView
from .views import (
    OrderRequestDeleteView,
    AddOrderView, OrderView, OrderDetailView, OrderStaffNoteView, OrderUpdateView, OrderDeleteView,
    OrderDeliveryOptionSubmitView, OrderInvoiceView, OrderBillView, update_order, OrderStatusUpdateView,
    OrderBulkActionView,
    OrderDefaultAssigneeView,
    AddOrderRequestView, OrderRequestListView, OrderRequestDetailView,
    ApproveOrderRequestView, RejectOrderRequestView, UpdateOrderRequestWorkStatusView, UpdateOrderRequestAssignView, UpdateOrderRequestSourceView,
    OrderRequestStatusUpdateView,
    TelegramBotSettingsView, delete_telegram_bot_config, toggle_telegram_bot_active,
    OrderTokenPrintView, OrderBulkInvoicePrintView,  OrderBulkTokenPrintView, OrderPathaoParcelSubmitView,
    OrderUrgentToggleView, ConfirmOrderRequestView,OrderAttemptListView, 
    OrderAttemptDetailView, OrderAttemptDeleteView, OrderAttemptStatusUpdateView,
)

urlpatterns = [
    path('api/checkout/summary/', CheckoutSummaryAPIView.as_view(), name="checkout_summary"),
    path('api/addresses/', CustomerAddressListAPIView.as_view(), name="customer_addresses"),
    path('api/addresses/<int:address_id>/', CustomerAddressDetailAPIView.as_view(), name="customer_address_detail"),
    path('api/checkout/place-order/', PlaceOrderAPIView.as_view(), name="place_order"),
    # path('api/order/create/', EcomOrderCreateAPIView.as_view(), name='order_create'),
    path('api/order/my-orders/', OrderListAPIView.as_view(), name='my_orders'),
    path('api/order/<str:order_id>/', OrderDetailAPIView.as_view(), name='order_detail_api'),
    
    
    path('orders/delivery-option-submit/<int:pk>/', OrderDeliveryOptionSubmitView.as_view(), name='order_delivery_option_submit'),
    path('api/v1/delete-parcel/<str:tracking_number>/', ParcelView.as_view(), name='delete_parcel'),
    path('api/v1/add-parcel/<int:order_id>/', ParcelView.as_view(), name='add_parcel'),
    path('api/v1/delivery-options/', DeliveryOptionListAPIView.as_view(), name="delivery-options"),
    path('api/v1/shipment-info/<int:order_id>/', ShipmentSerializerAPIView.as_view(), name="shipment-info"),
    
    path('webhook/steadfast/', SteadfastWebhookAPIView.as_view(), name='steadfast_webhook'),

    # ----------------- Dashboard: Orders -----------------
    path("orders/add/", AddOrderView.as_view(), name="add_order"),
    path('order-list/', OrderView.as_view(), name='order_list'),
    path('order-detail/<int:id>/', OrderDetailView.as_view(), name='order_detail'),
    path('order-detail/<int:id>/staff-note/', OrderStaffNoteView.as_view(), name='order_staff_note'),
    path('order-detail/<int:pk>/update/', OrderUpdateView.as_view(), name='order_update_full'),
    path('orders/delete/<int:pk>/', OrderDeleteView.as_view(), name='order_delete'),
    path('orders/<int:id>/invoice/', OrderInvoiceView.as_view(), name='order_invoice'),
    path('orders/<int:id>/bill/', OrderBillView.as_view(), name='order_bill'),    path('order-detail/<int:order_id>/update/', update_order, name='order_update'),
    path('orders/<int:pk>/update-status/', OrderStatusUpdateView.as_view(), name='order_status_update'),
    path('orders/bulk-action/', OrderBulkActionView.as_view(), name='order_bulk_action'),
    path('order-default-assignee/', OrderDefaultAssigneeView.as_view(), name='order_default_assignee'),

    # ----------------- Dashboard: Order Requests -----------------
    path("order-requests/add/", AddOrderRequestView.as_view(), name="add_order_request"),
    path("order-requests/<int:pk>/edit/", AddOrderRequestView.as_view(), name="edit_order_request"),
    path("order-request/", OrderRequestListView.as_view(), name="order_request_list"),
    path("order-request/<int:id>/", OrderRequestDetailView.as_view(), name="order_request_detail"),
    path("order-request/<int:pk>/delete/", OrderRequestDeleteView.as_view(), name="order_request_delete"),
    path("order-request/<int:pk>/approve/", ApproveOrderRequestView.as_view(), name="approve_order_request"),
    path("order-request/<int:pk>/confirm/", ConfirmOrderRequestView.as_view(), name="confirm_order_request"),
    path("order-request/<int:pk>/reject/", RejectOrderRequestView.as_view(), name="reject_order_request"),
    path("order-request/<int:pk>/work-status/", UpdateOrderRequestWorkStatusView.as_view(), name="update_order_request_work_status"),
    path("order-request/<int:pk>/assign/", UpdateOrderRequestAssignView.as_view(), name="update_order_request_assign"),
    path("order-request/<int:pk>/source/", UpdateOrderRequestSourceView.as_view(), name="update_order_request_source"),
    path("order-request/<int:pk>/short-detail/", OrderRequestShortDetailView.as_view(), name="order_request_short_detail"),
    path('order-request/<int:pk>/update-status/', OrderRequestStatusUpdateView.as_view(), name='order_request_status_update'),

    # ----------------- Dashboard: Order Attempts -----------------
    path("order-attempts/", OrderAttemptListView.as_view(), name="order_attempt_list"),
    path("order-attempts/<int:id>/", OrderAttemptDetailView.as_view(), name="order_attempt_detail"),
    path("order-attempts/<int:pk>/status/", OrderAttemptStatusUpdateView.as_view(), name="order_attempt_status_update"),
    path("order-attempts/<int:pk>/delete/", OrderAttemptDeleteView.as_view(), name="order_attempt_delete"),

    # ----------------- Dashboard: Telegram Bot Settings -----------------
    path('settings/telegram-bot/', TelegramBotSettingsView.as_view(), name='telegram_bot_settings'),
    path('settings/telegram-bot/delete/<int:id>/', delete_telegram_bot_config, name='delete_telegram_bot_config'),
    path('settings/telegram-bot/toggle/<int:id>/', toggle_telegram_bot_active, name='toggle_telegram_bot_active'),

    # ----------------- Dashboard: Token / Courier -----------------
    path('orders/<int:pk>/token-print/', OrderTokenPrintView.as_view(), name='order_token_print'),
    path('orders/bulk-invoice-print/', OrderBulkInvoicePrintView.as_view(), name='order_bulk_invoice_print'),
    path('orders/bulk-token-print/', OrderBulkTokenPrintView.as_view(), name='order_bulk_token_print'),
    path('orders/<int:pk>/pathao-submit/', OrderPathaoParcelSubmitView.as_view(), name='order_pathao_submit'),
    path('orders/<int:pk>/toggle-urgent/', OrderUrgentToggleView.as_view(), name='order_toggle_urgent'),


    # Export Orders
    path('orders/export/csv/', OrderExportCSVView.as_view(), name='order_export_csv'),
    path('orders/product-requirement/', OrderProductRequirementView.as_view(), name='order_product_requirement'),
    path('orders/<int:pk>/short-detail/', OrderShortDetailView.as_view(), name='order_short_detail'),
    path("api/bd-courier-check/", BDCourierCheck, name="bd_courier_check",),
    path('api/<int:phone>/order-history/', OrderHistoryView.as_view(), name='order_history_by_phone'),
    path("api/order/<int:order_id>/refresh/", OrderRefreshView.as_view(), name="order_refreshing",),
]