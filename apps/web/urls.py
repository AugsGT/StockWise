from django.contrib.auth import views as auth
from django.urls import path

from apps.web.views import admin, analytics, assistant, catalog, inventory, operations, reports, sales, shortage

urlpatterns = [
    path("", admin.dashboard, name="dashboard"),
    path("login/", auth.LoginView.as_view(redirect_authenticated_user=True), name="login"),
    path("logout/", auth.LogoutView.as_view(), name="logout"),
    path("account/", admin.account, name="account"),
    path("users/", admin.user_list, name="user-list"),
    path("users/<int:user_id>/", admin.user_edit, name="user-edit"),
    path("settings/", admin.settings_page, name="settings"),
    path("audit/", admin.audit_log, name="audit-log"),

    path("products/", catalog.product_list, name="product-list"),
    path("products/new/", catalog.product_new, name="product-new"),
    path("products/<int:product_id>/", catalog.product_detail, name="product-detail"),
    path("products/<int:product_id>/edit/", catalog.product_edit, name="product-edit"),
    path("products/<int:product_id>/shortage/", shortage.product_shortage, name="product-shortage"),
    path("reference/", catalog.reference_lists, name="reference-lists"),
    path("suppliers/", catalog.supplier_list, name="supplier-list"),
    path("suppliers/new/", catalog.supplier_form, name="supplier-new"),
    path("suppliers/<int:supplier_id>/", catalog.supplier_detail, name="supplier-detail"),
    path("suppliers/<int:supplier_id>/edit/", catalog.supplier_form, name="supplier-edit"),

    path("stock/", inventory.stock_list, name="stock-list"),
    path("batches/", inventory.batch_list, name="batch-list"),
    path("batches/<int:batch_id>/", inventory.batch_detail, name="batch-detail"),
    path("receipts/", inventory.receipt_list, name="receipt-list"),
    path("receipts/new/", inventory.receive, name="receive"),
    path("receipts/<int:receipt_id>/", inventory.receipt_detail, name="receipt-detail"),
    path("expiring/", inventory.expiring, name="expiring"),
    path("expiry-alerts/", inventory.expiry_alerts, name="expiry-alerts"),
    path("wastage/", inventory.wastage_list, name="wastage-list"),

    path("pos/", sales.pos, name="pos"),
    path("sales/", sales.sale_list, name="sale-list"),
    path("sales/<int:sale_id>/", sales.sale_detail, name="sale-detail"),
    path("sales/<int:sale_id>/receipt/", sales.receipt, name="sale-receipt"),
    path("sales/<int:sale_id>/return/", sales.sale_return, name="sale-return"),

    path("orders/", operations.order_list, name="order-list"),
    path("orders/new/", operations.order_form, name="order-new"),
    path("orders/<int:order_id>/", operations.order_detail, name="order-detail"),
    path("orders/<int:order_id>/edit/", operations.order_form, name="order-edit"),
    path("orders/<int:order_id>/receive/", inventory.receive, name="order-receive"),
    path("replenishment/", operations.replenishment_list, name="replenishment"),
    path("replenishment/<int:run_id>/", operations.replenishment_detail, name="replenishment-detail"),
    path("stocktakes/", operations.stocktake_list, name="stocktake-list"),
    path("stocktakes/<int:session_id>/", operations.stocktake_detail, name="stocktake-detail"),

    path("assistant/", assistant.assistant, name="assistant"),
    path("analytics/", analytics.analytics, name="analytics"),
    path("reports/", reports.report, name="reports"),
    path("reports/<str:name>/", reports.report, name="report"),
    path("forecasting/", reports.forecasting, name="forecasting"),
    path("forecasting/runs/<int:run_id>/", reports.model_run, name="model-run"),
]
