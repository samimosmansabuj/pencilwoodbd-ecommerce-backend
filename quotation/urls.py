from django.urls import path

from . import views

urlpatterns = [
    path("quotations/", views.QuotationListView.as_view(), name="quotation_list"),
    path("quotations/new/", views.QuotationFormView.as_view(), name="quotation_new"),
    path("quotations/preview/", views.QuotationPreviewView.as_view(), name="quotation_preview"),
    path("quotations/settings/", views.QuotationSettingsView.as_view(), name="quotation_settings"),
    path("quotations/settings/preview/", views.QuotationSettingsPreviewView.as_view(), name="quotation_settings_preview"),
    path("quotations/<int:pk>/", views.QuotationDetailView.as_view(), name="quotation_detail"),
    path("quotations/<int:pk>/edit/", views.QuotationFormView.as_view(), name="quotation_edit"),
    path("quotations/<int:pk>/action/<str:action>/", views.QuotationActionView.as_view(), name="quotation_action"),
    path("quotations/<int:pk>/print/", views.QuotationDocumentView.as_view(), {"kind": "print"}, name="quotation_print"),
    path("quotations/<int:pk>/pdf/", views.QuotationDocumentView.as_view(), {"kind": "pdf"}, name="quotation_pdf"),
    path("quotations/<int:pk>/v<int:version>/print/", views.QuotationDocumentView.as_view(), {"kind": "print"}, name="quotation_rev_print"),
    path("quotations/<int:pk>/v<int:version>/pdf/", views.QuotationDocumentView.as_view(), {"kind": "pdf"}, name="quotation_rev_pdf"),
    path("samples/", views.SampleListView.as_view(), name="sample_list"),
    path("samples/<int:pk>/", views.SampleDetailView.as_view(), name="sample_detail"),
    path("samples/<int:pk>/action/<str:action>/", views.SampleActionView.as_view(), name="sample_action"),
    path("order-request/<int:pk>/toggle-sample/", views.ToggleSampleView.as_view(), name="toggle_sample"),
]
