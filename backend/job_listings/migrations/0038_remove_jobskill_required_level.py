from django.db import migrations


class Migration(migrations.Migration):
    """Adverts rarely state a proficiency, so none is stored or matched."""

    dependencies = [
        ('job_listings', '0037_scrapelog_collection_month'),
        # 0032 and 0033 there read the levels while merging duplicate skills.
        ('scrape_jobs', '0034_canonicalise_llm_aliases'),
    ]

    operations = [
        migrations.RemoveField(model_name='jobskill', name='required_level'),
        migrations.RemoveField(model_name='jobskill',
                               name='required_level_source'),
        migrations.RemoveField(model_name='jobskill',
                               name='required_level_evidence'),
    ]
