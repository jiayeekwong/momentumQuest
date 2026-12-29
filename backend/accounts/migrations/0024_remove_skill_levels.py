from django.db import migrations, models


def drop_level_change_events(apps, schema_editor):
    """An upgrade or downgrade says nothing once levels are gone."""
    apps.get_model('accounts', 'StudentSkillEvent').objects.filter(
        change_type__in=['UPGRADED', 'DOWNGRADED']).delete()


class Migration(migrations.Migration):
    """Skills are held or not held; no proficiency is recorded."""

    dependencies = [
        ('accounts', '0023_alter_studentskill_skill_level'),
        # 0032 and 0033 there read the levels while merging duplicate skills.
        ('scrape_jobs', '0034_canonicalise_llm_aliases'),
    ]

    operations = [
        migrations.RunPython(drop_level_change_events,
                             migrations.RunPython.noop),
        migrations.RemoveField(model_name='studentskill', name='skill_level'),
        migrations.RemoveField(model_name='studentskillevent',
                               name='previous_level'),
        migrations.RemoveField(model_name='studentskillevent',
                               name='new_level'),
        migrations.AlterField(
            model_name='studentskillevent',
            name='change_type',
            field=models.CharField(
                choices=[('BASELINE', 'Tracking started'),
                         ('ACQUIRED', 'Skill acquired'),
                         ('REMOVED', 'Skill removed')],
                max_length=20),
        ),
    ]
