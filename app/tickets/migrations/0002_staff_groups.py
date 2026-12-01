from django.db import migrations


def create_groups(apps, schema_editor):
    # 権限は通常 migrate の最後に作られるので、ここで先に作っておく
    from django.contrib.auth.management import create_permissions
    for app_config in apps.get_app_configs():
        app_config.models_module = True
        create_permissions(app_config, apps=apps, verbosity=0)
        app_config.models_module = None
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    Group.objects.get_or_create(name="受付")
    admin, _ = Group.objects.get_or_create(name="管理者")
    perms = Permission.objects.filter(content_type__app_label__in=["tickets"])
    admin.permissions.set(perms)


class Migration(migrations.Migration):
    dependencies = [("tickets", "0001_initial"), ("auth", "0012_alter_user_first_name_max_length")]
    operations = [migrations.RunPython(create_groups, migrations.RunPython.noop)]
