import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0022_resume_skill_import_audit'),
        ('resources', '0028_trainingprogramme_department_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='ResumeImport',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name='ID')),
                ('original_name', models.CharField(blank=True, max_length=255)),
                ('detected_skill_ids', models.JSONField(blank=True, default=list)),
                ('status', models.CharField(
                    choices=[
                        ('PENDING', 'Awaiting confirmation'),
                        ('ACTIVE', 'Active'),
                        ('SUPERSEDED', 'Superseded'),
                        ('WITHDRAWN', 'Withdrawn'),
                    ], default='PENDING', max_length=20)),
                ('uploaded_time', models.DateTimeField(auto_now_add=True)),
                ('confirmed_at', models.DateTimeField(blank=True, null=True)),
                ('student', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='resume_imports', to='accounts.student')),
                ('upload_consent', models.ForeignKey(
                    blank=True, null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name='resume_imports', to='accounts.userconsent')),
            ],
            options={'ordering': ['-uploaded_time']},
        ),
        migrations.CreateModel(
            name='ResumeSkillEvidence',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name='ID')),
                ('claimed_level', models.CharField(
                    choices=[
                        ('BEGINNER', 'Beginner'),
                        ('INTERMEDIATE', 'Intermediate'),
                        ('ADVANCED', 'Advanced'),
                    ], default='BEGINNER', max_length=20)),
                ('created_time', models.DateTimeField(auto_now_add=True)),
                ('resume_import', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='skill_evidence', to='resources.resumeimport')),
                ('skill', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='resume_evidence', to='scrape_jobs.skill')),
            ],
            options={
                'ordering': ['skill__skill_name'],
                'verbose_name_plural': 'resume skill evidence',
            },
        ),
        migrations.AddConstraint(
            model_name='resumeimport',
            constraint=models.UniqueConstraint(
                condition=models.Q(('status', 'ACTIVE')),
                fields=('student',),
                name='one_active_resume_import_per_student'),
        ),
        migrations.AddConstraint(
            model_name='resumeskillevidence',
            constraint=models.UniqueConstraint(
                fields=('resume_import', 'skill'),
                name='unique_resume_skill_evidence'),
        ),
    ]
