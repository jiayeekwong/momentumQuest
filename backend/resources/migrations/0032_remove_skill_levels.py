from django.db import migrations


class Migration(migrations.Migration):
    """Evidence supports a skill or it does not; no level is claimed."""

    dependencies = [
        ('resources', '0031_course_synopsis'),
        # 0032 and 0033 there read the levels while merging duplicate skills.
        ('scrape_jobs', '0034_canonicalise_llm_aliases'),
    ]

    operations = [
        migrations.RemoveField(model_name='certificateskillevidence',
                               name='claimed_level'),
        migrations.RemoveField(model_name='certificateskillevidence',
                               name='approved_level'),
        migrations.RemoveField(model_name='resumeskillevidence',
                               name='claimed_level'),
        migrations.RemoveField(model_name='transcriptskillevidence',
                               name='skill_level'),
    ]
