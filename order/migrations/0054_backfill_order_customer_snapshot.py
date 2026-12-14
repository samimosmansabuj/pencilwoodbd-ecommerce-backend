from django.db import migrations


def backfill(apps, schema_editor):
    for model_name in ("Order", "OrderRequest"):
        Model = apps.get_model("order", model_name)
        queryset = Model.objects.filter(customer__isnull=False).select_related("customer")
        for obj in queryset.iterator():
            customer = obj.customer
            values = {}
            if not obj.customer_name:
                values["customer_name"] = (customer.name or "")[:100]
            if not obj.customer_company:
                values["customer_company"] = customer.company or ""
            if not obj.customer_second_phone:
                values["customer_second_phone"] = customer.second_phone or ""
            if not obj.customer_email:
                values["customer_email"] = customer.email or ""
            if values:
                Model.objects.filter(pk=obj.pk).update(**values)


class Migration(migrations.Migration):

    dependencies = [
        ("order", "0053_order_customer_snapshot"),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
