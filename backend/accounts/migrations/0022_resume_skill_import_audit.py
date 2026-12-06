from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0021_admininvitation_role_and_optional_department'),
    ]

    operations = [
        migrations.AlterField(
            model_name='userconsent',
            name='source',
            field=models.CharField(
                choices=[
                    ('SIGNUP', 'Signup'),
                    ('CERTIFICATE_UPLOAD', 'Certificate upload'),
                    ('TRANSCRIPT_UPLOAD', 'Transcript upload'),
                    ('RESUME_SKILL_IMPORT', 'Resume skill import'),
                    ('CV_PARSE', 'CV parsing'),
                    ('JOB_APPLICATION', 'Job application'),
                    ('BACKFILL_PRE_NOTICE', 'Backfilled (pre-notice account)'),
                    ('SETTINGS_RESTORE', 'Restored in settings'),
                ],
                max_length=30,
            ),
        ),
        migrations.AlterField(
            model_name='privacyauditlog',
            name='action',
            field=models.CharField(
                choices=[
                    ('CERTIFICATE_UPLOADED', 'Certificate uploaded'),
                    ('CERTIFICATE_VIEWED_BY_ADMIN', 'Certificate viewed by admin'),
                    ('CERTIFICATE_VERIFIED', 'Certificate verified'),
                    ('CERTIFICATE_REJECTED', 'Certificate rejected'),
                    ('CERTIFICATE_DELETED', 'Certificate deleted'),
                    ('CV_VIEWED_BY_ADMIN', 'CV viewed by admin'),
                    ('TRANSCRIPT_UPLOADED', 'Transcript uploaded'),
                    ('TRANSCRIPT_VIEWED_BY_ADMIN', 'Transcript viewed by admin'),
                    ('TRANSCRIPT_VERIFIED', 'Transcript verified'),
                    ('TRANSCRIPT_REJECTED', 'Transcript rejected'),
                    ('RESUME_SKILLS_PARSED', 'Resume skills parsed'),
                    ('RESUME_SKILLS_CONFIRMED', 'Resume skills confirmed'),
                    ('RESUME_SKILLS_WITHDRAWN', 'Resume skills withdrawn'),
                    ('CONSENT_ACCEPTED', 'Consent accepted'),
                    ('CONSENT_WITHDRAWN', 'Consent withdrawn'),
                    ('DEPARTMENT_CHANGED', 'Department changed'),
                ],
                max_length=40,
            ),
        ),
        migrations.AlterField(
            model_name='privacyauditlog',
            name='resource_type',
            field=models.CharField(
                choices=[
                    ('CERTIFICATE', 'Certificate'),
                    ('TRANSCRIPT', 'Transcript'),
                    ('RESUME', 'Resume'),
                    ('CONSENT', 'Consent'),
                    ('PROFILE', 'Profile'),
                ],
                default='CERTIFICATE',
                max_length=20,
            ),
        ),
    ]
