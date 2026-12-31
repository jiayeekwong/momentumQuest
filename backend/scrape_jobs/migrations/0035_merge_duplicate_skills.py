"""Collapse 130 reviewed duplicate skill names into one skill each.

Automatic verification admitted the same technology under several spellings:
``GCP``, ``Google Cloud`` and ``Google Cloud Platform``; ``REST API`` and four
variants of it. That split demand between rows, so a student holding one
spelling did not match an advert linked to another.

Every pair below was reviewed by a person. Similar but not identical names
(``Security``/``Cybersecurity``, ``Angular``/``AngularJS``) are left alone.

Each advert keeps one link per skill, the one with the strongest requirement.
The old name stays searchable as an alias. Surviving skills become seed-owned,
so the catalogue files can reproduce this decision on a fresh database.

Irreversible, for the reason given in 0032: once two rows are one, nothing
records which of them a reference used before.
"""

from collections import defaultdict

from django.db import migrations
from django.db.models import Q

#: The skill that survives: the names merged into it.
MERGES = {
    "REST API": ("RESTful APIs", "RESTful", "RESTful API", "REST",),
    "Azure": ("Microsoft Azure", "Windows Azure",),
    "Google Cloud Platform": ("GCP", "Google Cloud",),
    "AWS": ("Amazon Web Services",),
    "Databases": ("Database",),
    "Artificial Intelligence": ("AI",),
    "Firewall": ("Firewalls",),
    "Operating Systems": ("Operating System",),
    "Microsoft Entra ID": ("Entra ID", "Azure AD", "Azure Active Directory",),
    "Active Directory": ("Microsoft Active Directory",),
    "Microsoft SQL Server": ("MS SQL", "MS-SQL",),
    "Microsoft Intune": ("Intune",),
    "Microsoft Office": ("MS Office",),
    "Microsoft 365": ("Microsoft office 365",),
    "Microsoft Outlook": ("Outlook",),
    "Microsoft Exchange": ("Exchange",),
    "Microsoft Word": ("MS Word",),
    "Microsoft Visio": ("Visio",),
    "Microsoft Project": ("MS Project",),
    "Microsoft Access": ("MS Access",),
    "Microsoft Sentinel": ("Sentinel",),
    "PowerPoint": ("Microsoft PowerPoint",),
    "Excel": ("MS Excel",),
    "Power BI": ("PowerBI", "Microsoft Power BI",),
    "Power Apps": ("PowerApps",),
    "Power Automate": ("Microsoft Power Automate",),
    "Power Platform": ("Microsoft Power Platform",),
    "SharePoint": ("Microsoft SharePoint",),
    "PowerShell": ("Microsoft PowerShell",),
    "Windows": ("Microsoft Windows", "Windows OS",),
    "Windows Server": ("Windows Servers", "Microsoft Windows Server", "Window server",),
    "Windows Server Administration": ("Microsoft Windows Server Administration",),
    "Linux": ("Linux OS",),
    "Hyper-V": ("Microsoft Hyper-V",),
    "visual studio": ("Microsoft Visual Studio",),
    "Vue.js": ("Vue", "Vue 3",),
    "Next.js": ("NextJS",),
    "Express.js": ("ExpressJS", "Express",),
    "Tailwind CSS": ("TailwindCSS",),
    "Spring Framework": ("Spring",),
    "Spring Boot": ("SpringBoot", "Java Spring Boot",),
    "Java Persistence API (JPA)": ("JPA",),
    "Web API": ("WebAPI",),
    "RAG": ("Retrieval-Augmented Generation",),
    "Natural Language Processing": ("NLP",),
    "Shell Scripting": ("Shell",),
    "Test Automation": ("automated tests",),
    "Test-Driven Development": ("Test Driven Development",),
    "REST Assured": ("REST-assured", "RestAssured",),
    "OAuth": ("OAuth2", "OAuth 2.0",),
    "OpenID Connect": ("OIDC",),
    "Public Key Infrastructure": ("PKI",),
    "Privileged Access Management": ("PAM",),
    "IAM": ("Identity & Access Management",),
    "Load Balancing": ("Load Balancers",),
    "Apache Spark": ("Spark",),
    "Apache Flink": ("Flink",),
    "Apache Hive": ("Hive",),
    "Apache NiFi": ("NiFi",),
    "IBM Db2": ("DB2",),
    "IBM WebSphere": ("WebSphere",),
    "AIX": ("IBM AIX",),
    "WebLogic": ("Oracle WebLogic",),
    "PL/SQL": ("Oracle PL/SQL",),
    "ELK Stack": ("ELK",),
    "Subversion": ("SVN",),
    "ABAP": ("SAP ABAP",),
    "SAP Fiori": ("Fiori",),
    "SAP Ariba": ("Ariba",),
    "IDoc": ("IDocs",),
    "Amazon S3": ("S3", "AWS S3",),
    "Amazon EKS": ("EKS",),
    "ECS": ("AWS ECS",),
    "Amazon EBS": ("AWS EBS",),
    "Amazon ECR": ("ECR",),
    "Amazon SQS": ("SQS",),
    "Amazon ElastiCache": ("ElastiCache",),
    "Amazon GuardDuty": ("GuardDuty",),
    "Amazon CloudWatch": ("CloudWatch", "AWS CloudWatch",),
    "Amazon Bedrock": ("AWS Bedrock",),
    "AWS Lambda": ("Lambda",),
    "AWS RDS": ("RDS",),
    "AWS Fargate": ("Fargate",),
    "CloudFront": ("AWS CloudFront",),
    "AWS Security Hub": ("Security Hub",),
    "Azure Kubernetes Service": ("AKS",),
    "Azure Logic Apps": ("Logic Apps",),
    "Azure Log Analytics": ("Log Analytics",),
    "Bicep": ("Azure Bicep",),
    "VMware vSphere": ("vSphere",),
    "ESXi": ("VMware ESXi",),
    "VMware vSphere / ESXi": ("VMware vSphere/ESXi",),
    "Check Point": ("Checkpoint",),
    "OPC UA": ("OPC-UA",),
    "ROS 2": ("ROS2",),
    "ROS": ("Robot Operating System",),
    "RTOS": ("Real-time operating systems",),
    "Qlik Sense": ("QlikSense",),
    "Crystal Reports": ("SAP Crystal Reports",),
    "Adobe After Effects": ("After Effects",),
    "Adobe InDesign": ("InDesign",),
    "SaaS": ("Software as a Service",),
    "Service-Oriented Architecture": ("Service Oriented Architecture",),
    "Open Policy Agent": ("OPA",),
    "Spanning Tree Protocol": ("STP",),
    "Android Debug Bridge": ("ADB",),
    "Virtual Machines": ("Virtual Machine",),
    "Microcontrollers": ("Microcontroller",),
    "Spreadsheets": ("Spreadsheet",),
    "Visual FoxPro": ("Microsoft Visual FoxPro",),
    "IBM DataStage": ("DataStage",),
}

#: Ordinary words, or too short to match on their own.
NEEDS_CONTEXT = {"rest", "elk", "hive"}

REQUIREMENT_RANK = {"ROLE_IMPLIED": 1, "PREFERRED": 2, "REQUIRED": 3}
IMPORTANCE_RANK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3}
BATCH = 1000

#: Every other table that points at a skill, with the fields that must be
#: unique alongside it. None means a skill may repeat freely.
REFERENCES = (
    ("accounts", "SkillGap", ("student_id", "target_id")),
    ("accounts", "StudentSkill", ("student_id",)),
    ("accounts", "StudentSkillEvent", None),
    ("resources", "LearningResource", ("url",)),
    ("resources", "RejectedResourceMapping", ("url",)),
    ("resources", "Course", None),
    ("resources", "CourseSkill", ("course_id",)),
    ("resources", "TrainingProgramme", None),
    ("resources", "TrainingProgrammeSkill", ("programme_id",)),
    ("resources", "CertificateSkillEvidence", ("certificate_id",)),
    ("resources", "ResumeSkillEvidence", ("resume_import_id",)),
    ("resources", "SubjectSkillMapping", ("subject_code",)),
    ("resources", "TranscriptSkillEvidence", ("transcript_id",)),
    ("scrape_jobs", "SkillSource", ("source", "external_label")),
)


def _batches(values):
    values = list(values)
    for start in range(0, len(values), BATCH):
        yield values[start:start + BATCH]


def _merge_job_skills(JobSkill, target):
    """Leave one link per advert and skill: the strongest."""
    links = defaultdict(list)
    ids = set(target) | set(target.values())
    for link in JobSkill.objects.filter(skill_id__in=ids).iterator():
        links[target.get(link.skill_id, link.skill_id), link.job_id].append(link)

    def strength(link):
        return (
            link.match_method == "MANUAL",
            REQUIREMENT_RANK.get(link.requirement_status, 0),
            IMPORTANCE_RANK.get(link.importance_level, 0),
            bool(link.relationship_evidence),
            link.skill_id not in target,
            -link.pk,
        )

    losers, moves = [], defaultdict(list)
    for (skill_id, _job), group in links.items():
        group.sort(key=strength, reverse=True)
        losers.extend(link.pk for link in group[1:])
        if group[0].skill_id != skill_id:
            moves[skill_id].append(group[0].pk)
    # Losers first: a link cannot move onto a skill its advert already has.
    for batch in _batches(losers):
        JobSkill.objects.filter(pk__in=batch).delete()
    for skill_id, moved in moves.items():
        for batch in _batches(moved):
            JobSkill.objects.filter(pk__in=batch).update(skill_id=skill_id)


def _move_references(model, target, unique_with):
    for row in list(model.objects.filter(skill_id__in=target).order_by("pk")):
        skill_id = target[row.skill_id]
        if unique_with is not None and model.objects.filter(
                skill_id=skill_id,
                **{field: getattr(row, field) for field in unique_with}).exists():
            model.objects.filter(pk=row.pk).delete()
        else:
            model.objects.filter(pk=row.pk).update(skill_id=skill_id)


def _move_relationships(SkillRelationship, target):
    for edge in list(SkillRelationship.objects.filter(
            Q(from_skill_id__in=target) | Q(to_skill_id__in=target))):
        ends = {
            "from_skill_id": target.get(edge.from_skill_id, edge.from_skill_id),
            "to_skill_id": target.get(edge.to_skill_id, edge.to_skill_id),
        }
        same = SkillRelationship.objects.filter(
            relationship_type=edge.relationship_type, **ends)
        if ends["from_skill_id"] == ends["to_skill_id"] or same.exists():
            SkillRelationship.objects.filter(pk=edge.pk).delete()
        else:
            SkillRelationship.objects.filter(pk=edge.pk).update(**ends)


def merge_duplicates(apps, schema_editor):
    Skill = apps.get_model("scrape_jobs", "Skill")
    SkillAlias = apps.get_model("scrape_jobs", "SkillAlias")

    by_name = {skill.skill_name: skill for skill in Skill.objects.all()}
    target, aliases, survivors = {}, [], []
    for name, duplicates in MERGES.items():
        found = [by_name[old] for old in duplicates if old in by_name]
        keep = by_name.get(name)
        if keep is None:
            if not found:
                continue
            # Only a duplicate exists here: it takes the reviewed name.
            keep = found.pop(0)
            Skill.objects.filter(pk=keep.pk).update(skill_name=name)
        survivors.append(keep.pk)
        target.update({skill.pk: keep.pk for skill in found})
        aliases.extend((old, keep.pk) for old in duplicates)
    if not survivors:
        return  # A fresh database: the catalogue files own this decision.

    _merge_job_skills(apps.get_model("job_listings", "JobSkill"), target)
    for app, model, unique_with in REFERENCES:
        _move_references(apps.get_model(app, model), target, unique_with)
    _move_relationships(apps.get_model("scrape_jobs", "SkillRelationship"), target)

    SkillAlias.objects.filter(skill_id__in=target).delete()
    old_names = {old.casefold() for old, _keep in aliases}
    SkillAlias.objects.filter(pk__in=[
        alias.pk for alias in SkillAlias.objects.all()
        if alias.alias_name.casefold() in old_names]).delete()
    Skill.objects.filter(pk__in=target).delete()
    Skill.objects.filter(pk__in=survivors).update(
        is_active=True, managed_by="SEED")
    SkillAlias.objects.bulk_create([
        SkillAlias(alias_name=old, skill_id=keep, source="INTERNAL",
                   requires_context=old.casefold() in NEEDS_CONTEXT,
                   is_active=True)
        for old, keep in aliases])


class Migration(migrations.Migration):
    dependencies = [  # noqa: RUF012 - Django migration declaration
        ("scrape_jobs", "0034_canonicalise_llm_aliases"),
        ("accounts", "0024_remove_skill_levels"),
        ("job_listings", "0038_remove_jobskill_required_level"),
        ("resources", "0032_remove_skill_levels"),
    ]

    operations = [  # noqa: RUF012 - Django migration declaration
        migrations.RunPython(merge_duplicates, migrations.RunPython.noop),
    ]
