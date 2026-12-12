from django.db import migrations

CATEGORIES = [
    ("barbers", "Барберы"),
    ("hair", "Волосы"),
    ("nails", "Маникюр"),
    ("brows", "Брови и ресницы"),
    ("massage", "Массаж"),
]


def seed_categories(apps, schema_editor):
    categories = apps.get_model("slots", "Category").objects.using(schema_editor.connection.alias)
    for position, (slug, name) in enumerate(CATEGORIES):
        categories.get_or_create(slug=slug, defaults={"name": name, "order": position})


class Migration(migrations.Migration):
    dependencies = [("slots", "0001_initial")]
    operations = [migrations.RunPython(seed_categories, migrations.RunPython.noop)]
