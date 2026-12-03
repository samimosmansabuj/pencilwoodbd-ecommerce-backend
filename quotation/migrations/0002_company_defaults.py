from django.db import migrations, models


def clear_old_defaults(apps, schema_editor):
    QuotationSettings = apps.get_model("quotation", "QuotationSettings")
    QuotationSettings.objects.filter(supplier_name="Buyolex").update(supplier_name="")
    QuotationSettings.objects.filter(tagline="BuyolexLab, Customization Brand of Buyolex").update(tagline="")


class Migration(migrations.Migration):

    dependencies = [
        ('quotation', '0001_initial'),
    ]

    operations = [
        migrations.AlterField(
            model_name='quotationsettings',
            name='supplier_name',
            field=models.CharField(blank=True, default='', max_length=150),
        ),
        migrations.AlterField(
            model_name='quotationsettings',
            name='tagline',
            field=models.CharField(blank=True, default='', max_length=200),
        ),
        migrations.RunPython(clear_old_defaults, migrations.RunPython.noop),
    ]