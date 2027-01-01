import logging
import os
import uuid

from django.conf import settings
from django.core.mail import send_mail
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from rest_framework import filters, generics, serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.audit import record_privacy_event
from accounts.models import AdminProfile, PrivacyAuditLog, Student, UserConsent
from accounts.permissions import (
    IsAdminUserRole, IsCompany, IsStudent, admin_profile_for,
)
from dashboard.review_alerts import email_admins_of_pending_training
from dashboard.review_decisions import email_company_of_training_decision
from accounts.privacy_notice import (
    CURRENT_VERSION,
    RESUME_ACCURACY_DECLARATION,
    RESUME_ACCURACY_DECLARATION_VERSION,
)
from .file_validation import MAX_BYTES as MAX_UPLOAD_BYTES
from .pagination import ResourceCataloguePagination
from . import private_storage
from .attachments import (
    TRAINING_ATTACHMENT_DIR,
    StoredAttachmentView,
    issue_attachment_receipt,
    store_attachment,
)
from .file_validation import InvalidUpload, validate_document
from .models import (
    Certificate,
    CertificateSkillEvidence,
    ResumeAccuracyDeclaration,
    ResumeImport,
    ResumeSkillEvidence,
    TranscriptSkillEvidence,
    Course,
    LearningResource,
    TrainingProgramme,
    TranscriptUpload,
)
from .serializers import (
    CertificateSerializer,
    CertificateUploadSerializer,
    CourseSerializer,
    CourseWriteSerializer,
    LearningResourceSerializer,
    ResumeConfirmSerializer,
    ResumeImportSerializer,
    TrainingProgrammeReviewSerializer,
    TrainingProgrammeSerializer,
    TranscriptUploadSerializer,
)
from .skill_evidence import recalculate_student_skills
from .skill_recognition import apply_skills, resolve_skills
from .transcript_classifier import classify_transcript
from .transcript_parser import extract_text_from_pdf, parse_transcript_text


#: Where training brochures live in the private store.
logger = logging.getLogger(__name__)


class LearningResourceListView(generics.ListAPIView):
    """
    GET /api/resources/
    List active scraped learning resources from external platforms.

    Query params:
      ?skill=      — filter by skill name
      ?platform=   — filter by platform (freeCodeCamp, Coursera, etc.)
      ?type=       — filter by type (Certification, Badge, etc.)
      ?search=     — search title
    """
    serializer_class   = LearningResourceSerializer
    permission_classes = [AllowAny]
    filter_backends    = [filters.SearchFilter, filters.OrderingFilter]
    search_fields      = ["title", "platform"]
    ordering_fields    = ["platform", "scraped_at"]
    ordering           = ["platform", "title"]
    # 20,430 active rows serialised to 5.4MB in one response before this, and
    # the page then rendered every one of them. See resources.pagination for
    # why this is set per-view instead of globally.
    pagination_class   = ResourceCataloguePagination

    def list(self, request, *args, **kwargs):
        """One page, plus the platform names the filter tabs are built from.

        The tabs need every platform, which a single page cannot show -- and
        downloading the whole table to derive five strings is what this change
        exists to remove. One DISTINCT on an indexed column is the cheaper
        answer, and it is deliberately unfiltered so selecting a platform does
        not make the other tabs disappear.
        """
        response = super().list(request, *args, **kwargs)
        if isinstance(response.data, dict):
            response.data["platforms"] = sorted(
                LearningResource.objects
                .filter(is_active=True)
                # order_by("platform") is load-bearing: the model's default
                # ordering is ("platform", "title"), and an ORDER BY column
                # joins the SELECT, so DISTINCT would apply to the pair and
                # return one entry per course -- 20,430 strings, which is most
                # of a payload this change exists to shrink.
                .order_by("platform")
                .values_list("platform", flat=True)
                .distinct()
            )
        return response

    def get_queryset(self):
        qs       = LearningResource.objects.filter(is_active=True).select_related("skill")
        skill    = self.request.query_params.get("skill")
        platform = self.request.query_params.get("platform")
        rtype    = self.request.query_params.get("type")

        if skill:
            qs = qs.filter(skill__skill_name__icontains=skill)
        if platform:
            qs = qs.filter(platform__icontains=platform)
        if rtype:
            qs = qs.filter(type__icontains=rtype)

        return qs


class CourseListView(generics.ListCreateAPIView):
    """
    GET  /api/resources/courses/ — list all university courses (public)
    POST /api/resources/courses/ — admin creates a new course
    """
    filter_backends = [filters.SearchFilter]
    # departments is a list, which a text search over a column cannot
    # reach. The code and the title are what an administrator looks up.
    search_fields   = ["course_code", "title"]

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAdminUserRole()]
        return [AllowAny()]

    def get_serializer_class(self):
        if self.request.method == "POST":
            return CourseWriteSerializer
        return CourseSerializer

    def get_queryset(self):
        qs         = Course.objects.select_related("skill", "admin")
        skill      = self.request.query_params.get("skill")
        department = self.request.query_params.get("department")

        if skill:
            qs = qs.filter(skill__skill_name__icontains=skill)
        if department:
            # departments is a JSON array, not the removed singular field.
            # PostgreSQL's JSON containment operator gives exact membership;
            # an icontains string match would also make "Engineering" match
            # "Software Engineering", which is not the requested department.
            qs = qs.filter(departments__contains=[department])

        return qs

    def perform_create(self, serializer):
        serializer.save(admin=admin_profile_for(self.request.user))


class CourseDetailView(generics.RetrieveUpdateDestroyAPIView):
    """
    GET/PATCH/DELETE /api/resources/courses/<id>/
    Admin manages individual university course records.
    """
    queryset           = Course.objects.select_related("skill", "admin")
    permission_classes = [IsAdminUserRole]

    def get_serializer_class(self):
        if self.request.method in ("PUT", "PATCH"):
            return CourseWriteSerializer
        return CourseSerializer


class CertificateListCreateView(generics.ListCreateAPIView):
    """
    GET  /api/resources/certificates/  — student views own certificates
    POST /api/resources/certificates/  — student uploads a certificate, either
         as a file (multipart ``file``) or as a credential URL; its declared
         skills are added to the profile immediately.
    """

    def get_permissions(self):
        # Certificates are private self-declarations. There is no admin review
        # queue and no company workflow through this route.
        return [IsStudent()]

    def get_serializer_class(self):
        if self.request.method == "POST":
            return CertificateUploadSerializer
        return CertificateSerializer

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["uploaded_file"] = self.request.FILES.get("file")
        return context

    def get_queryset(self):
        return Certificate.objects.filter(
            student__user=self.request.user
        ).select_related("student").prefetch_related("skill_evidence__skill")


    @staticmethod
    def _refuse_if_withdrawn(user):
        """Withdrawal must actually stop future verification.

        The notice says withdrawing disables document-verification functions.
        Without this check it disabled nothing: the next upload simply wrote a
        fresh consent row and carried on, which would make the promise false.

        Keyed on ``withdrawn_at``, not on ``is_live``. Those are not the same
        question, and treating them as one locked every pre-notice account out
        of uploading permanently, while telling them they had withdrawn a
        consent they were never asked for:

          * a genuine withdrawal is ``accepted=True`` with ``withdrawn_at``
            set -- the student had the permission and took it back, so
            refusing is the whole point;
          * a BACKFILL_PRE_NOTICE row is ``accepted=False`` with no
            ``withdrawn_at`` -- the account simply predates the notice.
            Nothing was withdrawn because nothing was ever given, and the
            acknowledgement on this very upload is how it is given. Refusing
            here made that unreachable: the checkbox could never be read,
            because the request died before the serializer ran.

        Checked against the most recent row rather than any row, because
        consent is append-only -- a student who withdrew and later re-consented
        is consenting now.
        """
        latest = (
            UserConsent.objects
            .filter(user=user,
                    consent_type=UserConsent.ConsentType.DOCUMENT_VERIFICATION_CONSENT)
            .order_by("-created_at")
            .first()
        )
        # No row at all means an account that predates the consent table; the
        # per-upload acknowledgement below still applies to them.
        if latest is not None and latest.withdrawn_at is not None:
            raise ValidationError({
                "detail": (
                    "You have withdrawn consent for document verification. "
                    "Restore it in Settings to submit documents again."
                )
            })

    def create(self, request, *args, **kwargs):
        self._refuse_if_withdrawn(request.user)

        upload = request.FILES.get("file")
        if upload:
            try:
                # Validated from the file's own bytes, so a renamed executable
                # or a mislabelled image never reaches storage or, later, an
                # administrator's browser.
                self.upload_extension, self.upload_mime = validate_document(upload)
            except InvalidUpload as exc:
                return Response({"file": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        certificate = self.perform_create(serializer)

        record_privacy_event(
            PrivacyAuditLog.Action.CERTIFICATE_UPLOADED,
            actor=request.user,
            target=request.user,
            resource_id=certificate.pk,
            request=request,
        )

        return Response(
            CertificateSerializer(certificate).data,
            status=status.HTTP_201_CREATED,
        )

    def perform_create(self, serializer):
        upload = self.request.FILES.get("file")
        serializer.validated_data.pop("document_consent_ack", None)
        # Popped before save(): these are rows in another table, not fields on
        # Certificate.
        claimed_skills = serializer.validated_data.pop("skills", [])
        extra = {}
        # The stored (relative) path, kept so a failed save can remove the
        # bytes. Relative, not absolute: private_storage.delete resolves it
        # itself and refuses anything that does not sit under the private root.
        written_relative_path = None

        if upload:
            # Never MEDIA_ROOT, whichever backend is in use: config/urls.py
            # serves everything under MEDIA_ROOT with no authentication.
            #
            # A random name, never the student's: an uploaded file called
            # "040910101234_SPM.pdf" would otherwise put an identification
            # number into the storage key and into every path that touches it.
            relative_path = private_storage.build_relative_path(
                "certificates", f"cert_{uuid.uuid4().hex}{self.upload_extension}"
            )
            written_relative_path = relative_path
            # The backend decides where this lands -- a private bucket in
            # production, PRIVATE_MEDIA_ROOT in development -- and creates any
            # intermediate directory itself.
            private_storage.save(relative_path, upload.chunks())
            extra = {
                "file_path": relative_path,
                "original_name": upload.name[:255],
                "mime_type": self.upload_mime,
            }

        try:
            # The document and the consent that permitted it are written
            # together, so a stored document with no recorded consent is not a
            # reachable state.
            with transaction.atomic():
                consent = UserConsent.objects.create(
                    user=self.request.user,
                    consent_type=UserConsent.ConsentType.DOCUMENT_VERIFICATION_CONSENT,
                    notice_version=CURRENT_VERSION,
                    accepted=True,
                    accepted_at=timezone.now(),
                    source=UserConsent.Source.CERTIFICATE_UPLOAD,
                )
                certificate = serializer.save(
                    student=self.request.user.student_profile,
                    upload_consent=consent,
                    verified_status=Certificate.VerifiedStatus.SELF_DECLARED,
                    **extra,
                )
                # Inside the same transaction as the document: a certificate
                # with no claims is unreviewable, and one whose claims failed
                # to write would silently become one.
                CertificateSkillEvidence.objects.bulk_create([
                    CertificateSkillEvidence(
                        certificate=certificate,
                        skill=entry["skill"],
                        review_status=(
                            CertificateSkillEvidence.ReviewStatus.SELF_DECLARED
                        ),
                    )
                    for entry in claimed_skills
                ])
                recalculate_student_skills(
                    certificate.student,
                    skills=[entry["skill"] for entry in claimed_skills],
                )
                return certificate
        except Exception:
            # A rollback undoes the rows but not the bytes already stored. An
            # identity-bearing document with nothing pointing at it would never
            # be reached by the retention receiver, so it is removed here rather
            # than left to accumulate unnoticed -- and in a bucket that is a
            # cost as well as a disclosure risk.
            if written_relative_path:
                private_storage.delete(written_relative_path)
            raise


class CertificateDetailView(generics.RetrieveDestroyAPIView):
    """
    GET    /api/resources/certificates/<pk>/  — owner only
    DELETE /api/resources/certificates/<pk>/  — owner, for a self-declaration

    Authorisation is decided here on the server for every method. The frontend
    hides buttons it should not offer, but that is presentation; this is the
    control.
    """
    permission_classes = [IsAuthenticated]
    queryset = Certificate.objects.select_related(
        "student", "student__user", "admin", "upload_consent"
    ).prefetch_related("skill_evidence__skill")

    def get_serializer_class(self):
        return CertificateSerializer

    def get_object(self):
        certificate = get_object_or_404(self.get_queryset(), pk=self.kwargs["pk"])

        is_owner = certificate.student.user_id == self.request.user.id
        if not is_owner:
            raise PermissionDenied("You may only open your own certificate.")

        return certificate

    def perform_destroy(self, instance):
        if instance.student.user_id != self.request.user.id:
            raise PermissionDenied("You may only delete your own certificate.")

        # Legacy reviewed decisions stay immutable; current self-declarations
        # can be removed and their affected skills recalculated below.
        if instance.verified_status not in {
            Certificate.VerifiedStatus.PENDING,
            Certificate.VerifiedStatus.SELF_DECLARED,
        }:
            raise ValidationError(
                "A legacy reviewed certificate cannot be deleted here."
            )

        certificate_id = instance.pk
        student = instance.student
        # Read before the delete: the evidence rows cascade with the document,
        # so afterwards there is nothing left to say which skills it covered.
        # Naming them explicitly is what lets the recalculation below drop a
        # skill this certificate was the last support for.
        covered = [row.skill for row in
                   instance.skill_evidence.select_related("skill")]

        # The post_delete receiver removes the stored file.
        instance.delete()

        # Removes a skill if this was its only source, otherwise falls back to
        # the next-highest live certificate or transcript record.
        recalculate_student_skills(student, skills=covered)

        record_privacy_event(
            PrivacyAuditLog.Action.CERTIFICATE_DELETED,
            actor=self.request.user,
            target=self.request.user,
            resource_id=certificate_id,
            request=self.request,
        )


class CertificateFileView(APIView):
    """
    GET /api/resources/certificates/<pk>/file/
    Streams an uploaded certificate back to its owner.
    """
    permission_classes = [IsAuthenticated]

    CONTENT_TYPES = {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
    }

    def get(self, request, pk):
        certificate = get_object_or_404(Certificate, pk=pk)

        is_owner = certificate.student.user_id == request.user.id
        if not is_owner:
            raise PermissionDenied("You may only open your own certificate.")

        if not certificate.file_path:
            raise Http404("This certificate was submitted as a link, not a file.")

        # Streamed back through this view rather than redirected to the store.
        # A signed URL would be a second route to the bytes, valid for as long
        # as its expiry regardless of what happens to the permission that
        # granted it -- and it would appear in browser history and referrers.
        # One rule, one path.
        stream = private_storage.open_stored(certificate.file_path)
        if stream is None:
            raise Http404("Certificate file is missing from storage.")

        extension = os.path.splitext(certificate.file_path)[1].lower()
        response = FileResponse(
            stream,
            content_type=self.CONTENT_TYPES.get(extension, "application/octet-stream"),
            # The stored name, not the student's. original_name is for display
            # in the UI; putting it in Content-Disposition would write whatever
            # the student called the file into headers and download folders.
            filename=private_storage.stored_filename(certificate.file_path),
        )
        # The document is personal data on a possibly shared machine, and it
        # must never be indexed or cached by an intermediary.
        response["Cache-Control"] = "private, no-store, max-age=0"
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response


class ResumeListCreateView(APIView):
    """Parse a resume for self-declared profile skills without retaining it.

    GET returns the one currently active resume import.  POST accepts a text
    PDF, deletes it after parsing, and returns catalogue skills for the student
    to confirm with levels.  Parsing alone never changes the profile.
    """

    permission_classes = [IsStudent]
    ALLOWED_EXTENSIONS = {".pdf": {"application/pdf"}}

    def get(self, request):
        imports = (
            ResumeImport.objects
            .filter(
                student=request.user.student_profile,
                status=ResumeImport.Status.ACTIVE,
            )
            .exclude(upload_consent__withdrawn_at__isnull=False)
            .prefetch_related("skill_evidence__skill")
        )
        return Response(ResumeImportSerializer(imports, many=True).data)

    def post(self, request):
        upload = request.FILES.get("file")
        if not upload:
            return Response(
                {"detail": "No resume file provided."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            acknowledged = serializers.BooleanField().to_internal_value(
                request.data.get("document_consent_ack", False))
        except serializers.ValidationError:
            acknowledged = False
        if not acknowledged:
            return Response(
                {"document_consent_ack":
                    "Acknowledge the resume skill notice before uploading."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        CertificateListCreateView._refuse_if_withdrawn(request.user)

        try:
            validate_document(
                upload,
                allowed_extensions=self.ALLOWED_EXTENSIONS,
                max_bytes=MAX_UPLOAD_BYTES,
            )
        except InvalidUpload as exc:
            message = str(exc).replace(
                "A certificate must be a PDF file.", "Your resume must be a PDF.")
            return Response({"detail": message}, status=status.HTTP_400_BAD_REQUEST)

        consent = UserConsent.objects.create(
            user=request.user,
            consent_type=UserConsent.ConsentType.DOCUMENT_VERIFICATION_CONSENT,
            notice_version=CURRENT_VERSION,
            accepted=True,
            accepted_at=timezone.now(),
            source=UserConsent.Source.RESUME_SKILL_IMPORT,
        )

        try:
            # Imported here to keep the shared resources app from depending on
            # job-listing URL/view imports at module load time.  The parser
            # itself stores only a short-lived temporary file and deletes it
            # in a finally block.
            from job_listings.cv_parser import parse_cv

            upload.seek(0)
            parsed = parse_cv(upload)
        except Exception:
            logger.exception(
                "Resume skill parsing failed for student %s",
                request.user.student_profile.pk,
            )
            return Response(
                {"detail": "We could not read that PDF. Please export your resume "
                           "as a text PDF and try again."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not parsed.get("readable"):
            return Response(
                {"detail": parsed.get("detail") or "This resume could not be read."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        detected = parsed.get("skills") or []
        if not detected:
            return Response(
                {"detail": "No skills from the MomentumQuest catalogue were "
                           "recognised in this resume."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        resume_import = ResumeImport.objects.create(
            student=request.user.student_profile,
            original_name=(upload.name or "")[:255],
            detected_skill_ids=[row["skill_id"] for row in detected],
            upload_consent=consent,
        )
        record_privacy_event(
            PrivacyAuditLog.Action.RESUME_SKILLS_PARSED,
            actor=request.user,
            target=request.user,
            resource_id=resume_import.pk,
            resource_type=PrivacyAuditLog.ResourceType.RESUME,
            request=request,
        )

        return Response(
            {
                "id": resume_import.pk,
                "original_name": resume_import.original_name,
                "skills": detected,
                "detail": (
                    "We deleted the resume after reading it. Review the skills "
                    "below, remove any that are wrong, and accept the "
                    "accuracy declaration to update your profile."
                ),
            },
            status=status.HTTP_201_CREATED,
        )


def resume_result_message(confirmed, added, removed):
    """What confirming a resume changed, in the student's terms."""
    def skills(count):
        return f"{count} skill" if count == 1 else f"{count} skills"

    already_held = max(confirmed - added, 0)
    if added:
        message = f"{skills(added)} added to your profile."
        if already_held:
            message += f" {skills(already_held)} already there."
    else:
        message = "No new skills. Your profile already had everything you confirmed."
    if removed:
        message += (f" {skills(removed)} from your previous resume removed.")
    return message


class ResumeConfirmView(APIView):
    """Confirm parsed resume skills and update StudentSkill immediately."""

    permission_classes = [IsStudent]

    def post(self, request, pk):
        student = request.user.student_profile

        with transaction.atomic():
            # Serialise confirmations per student. Without this, two pending
            # resumes confirmed at the same instant could both observe no
            # active row before either superseded it.
            student = Student.objects.select_for_update().get(pk=student.pk)
            resume_import = get_object_or_404(
                ResumeImport.objects.select_for_update(),
                pk=pk,
                student=student,
            )
            declaration_exists = ResumeAccuracyDeclaration.objects.filter(
                resume_import=resume_import).exists()
            may_reconfirm_legacy = (
                resume_import.status == ResumeImport.Status.ACTIVE
                and not declaration_exists
            )
            if (resume_import.status != ResumeImport.Status.PENDING
                    and not may_reconfirm_legacy):
                raise ValidationError(
                    "This resume import has already been confirmed or withdrawn.")
            if (resume_import.upload_consent is not None
                    and resume_import.upload_consent.withdrawn_at is not None):
                raise ValidationError(
                    "Consent for this resume import has been withdrawn. Upload it "
                    "again after restoring document processing in Settings.")

            serializer = ResumeConfirmSerializer(
                data=request.data,
                context={"resume_import": resume_import},
            )
            serializer.is_valid(raise_exception=True)
            claims = serializer.validated_data["skills"]

            previous = list(
                ResumeSkillEvidence.objects
                .filter(
                    resume_import__student=student,
                    resume_import__status=ResumeImport.Status.ACTIVE,
                )
                .select_related("skill")
            )
            touched_ids = {row.skill_id for row in previous}
            touched_ids.update(entry["skill"].id for entry in claims)

            ResumeImport.objects.filter(
                student=student,
                status=ResumeImport.Status.ACTIVE,
            ).exclude(pk=resume_import.pk).update(
                status=ResumeImport.Status.SUPERSEDED)

            # A pre-declaration active import is re-confirmed in place. Replace
            # its old claims only after the complete new payload validates.
            if may_reconfirm_legacy:
                ResumeSkillEvidence.objects.filter(
                    resume_import=resume_import).delete()

            ResumeSkillEvidence.objects.bulk_create([
                ResumeSkillEvidence(
                    resume_import=resume_import,
                    skill=entry["skill"],
                )
                for entry in claims
            ])
            confirmed_at = timezone.now()
            ResumeAccuracyDeclaration.objects.create(
                resume_import=resume_import,
                student=student,
                declaration_version=RESUME_ACCURACY_DECLARATION_VERSION,
                declaration_text=RESUME_ACCURACY_DECLARATION,
                claims_snapshot=[
                    {
                        "skill_id": entry["skill"].id,
                        "skill_name": entry["skill"].skill_name,
                    }
                    for entry in claims
                ],
                accepted_at=confirmed_at,
            )
            resume_import.status = ResumeImport.Status.ACTIVE
            resume_import.confirmed_at = confirmed_at
            resume_import.save(update_fields=["status", "confirmed_at"])

            from scrape_jobs.models import Skill

            touched = list(Skill.objects.filter(id__in=touched_ids))
            changes = recalculate_student_skills(student, skills=touched)

        record_privacy_event(
            PrivacyAuditLog.Action.RESUME_SKILLS_CONFIRMED,
            actor=request.user,
            target=request.user,
            resource_id=resume_import.pk,
            resource_type=PrivacyAuditLog.ResourceType.RESUME,
            request=request,
        )
        resume_import = (
            ResumeImport.objects
            .prefetch_related("skill_evidence__skill")
            .get(pk=resume_import.pk)
        )
        return Response({
            "resume": ResumeImportSerializer(resume_import).data,
            "changes": changes,
            "detail": resume_result_message(
                len(claims), changes["created"], changes["removed"]),
        })


class ResumeDetailView(APIView):
    """Withdraw the active resume source and recalculate affected skills."""

    permission_classes = [IsStudent]

    def delete(self, request, pk):
        student = request.user.student_profile
        with transaction.atomic():
            resume_import = get_object_or_404(
                ResumeImport.objects.select_for_update(),
                pk=pk,
                student=student,
                status__in=[ResumeImport.Status.PENDING,
                            ResumeImport.Status.ACTIVE],
            )
            covered = []
            if resume_import.status == ResumeImport.Status.ACTIVE:
                covered = [
                    row.skill
                    for row in resume_import.skill_evidence.select_related("skill")
                ]
            resume_import.status = ResumeImport.Status.WITHDRAWN
            resume_import.save(update_fields=["status"])
            if covered:
                recalculate_student_skills(student, skills=covered)

        record_privacy_event(
            PrivacyAuditLog.Action.RESUME_SKILLS_WITHDRAWN,
            actor=request.user,
            target=request.user,
            resource_id=resume_import.pk,
            resource_type=PrivacyAuditLog.ResourceType.RESUME,
            request=request,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class TranscriptListCreateView(APIView):
    """
    GET  /api/resources/skill-validation/transcripts/
         Student lists their own uploaded transcripts.
    POST /api/resources/skill-validation/transcripts/
         Student uploads a transcript PDF. It is parsed, mapped to skills and
         written straight to StudentSkill — no admin endorsement, because the
         examination result is itself the proof.
    """
    permission_classes = [IsStudent]

    # A transcript is an examination result and is the document most likely to
    # display an NRIC, so it is held to the same rules as a certificate:
    # acknowledged before upload, validated from its own bytes, and logged.
    ALLOWED_EXTENSIONS = {".pdf": {"application/pdf"}}
    # The ceiling itself lives in file_validation so certificates and
    # transcripts cannot drift to different limits.
    MAX_BYTES = MAX_UPLOAD_BYTES

    def get(self, request):
        transcripts = TranscriptUpload.objects.filter(student=request.user.student_profile)
        return Response(TranscriptUploadSerializer(transcripts, many=True).data)

    @staticmethod
    def _refuse(transcript, message):
        """Discard a rejected upload entirely and return only the reason.

        A document that is not this student's transcript is not a record worth
        keeping. There is no administrator to escalate it to, nothing was
        extracted from it, and the file is already gone -- so the row would be
        a filename and an error message sitting in the student's list looking
        like a submission they have to deal with.

        The UserConsent row it was created under is deliberately left standing.
        Consent is append-only evidence: the student did agree, and the
        document was processed under that agreement. Deleting the record of a
        permission that was genuinely exercised would be rewriting history to
        look tidier.
        """
        transcript.delete()
        return Response({"detail": message},
                        status=status.HTTP_400_BAD_REQUEST)

    def post(self, request):
        upload = request.FILES.get("file")
        if not upload:
            return Response({"detail": "No file provided."},
                            status=status.HTTP_400_BAD_REQUEST)

        if not serializers.BooleanField().to_internal_value(
            request.data.get("document_consent_ack", False)
        ):
            return Response(
                {"document_consent_ack":
                    "You must acknowledge the examination result notice before "
                    "uploading a document."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            validate_document(
                upload,
                allowed_extensions=self.ALLOWED_EXTENSIONS,
                max_bytes=self.MAX_BYTES,
            )
        except InvalidUpload as exc:
            # validate_document phrases its messages for certificates; a
            # transcript accepts only PDF, so say that plainly.
            message = str(exc).replace("A certificate must be a PDF file.",
                                       "Transcript must be a PDF.")
            return Response({"detail": message}, status=status.HTTP_400_BAD_REQUEST)

        CertificateListCreateView._refuse_if_withdrawn(request.user)

        student = request.user.student_profile

        # Private storage, never MEDIA_ROOT — the file carries the student's
        # NRIC and must not be publicly served.
        relative_path = private_storage.build_relative_path(
            "transcripts", f"{uuid.uuid4().hex}.pdf"
        )

        # The file and the two rows that account for it are created together.
        # If any step fails the file is removed, so no stored document can
        # exist without the consent that permitted it.
        try:
            private_storage.save(relative_path, upload.chunks())

            with transaction.atomic():
                consent = UserConsent.objects.create(
                    user=request.user,
                    consent_type=UserConsent.ConsentType.DOCUMENT_VERIFICATION_CONSENT,
                    notice_version=CURRENT_VERSION,
                    accepted=True,
                    accepted_at=timezone.now(),
                    source=UserConsent.Source.TRANSCRIPT_UPLOAD,
                )
                transcript = TranscriptUpload.objects.create(
                    student=student,
                    file_path=relative_path,
                    original_name=upload.name[:255],
                    upload_consent=consent,
                )
        except Exception:
            private_storage.delete(relative_path)
            logger.exception("Transcript upload failed for student %s", student.pk)
            return Response(
                {"detail": "Your transcript could not be saved. Please try again."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        record_privacy_event(
            PrivacyAuditLog.Action.TRANSCRIPT_UPLOADED,
            actor=request.user,
            target=request.user,
            resource_id=transcript.pk,
            resource_type=PrivacyAuditLog.ResourceType.TRANSCRIPT,
            request=request,
        )

        # The file exists only long enough to be read.
        #
        # Read first, delete second, branch third -- in that order and before
        # any early return, so there is exactly one place the document is
        # discarded and no error path can leave it behind. Everything below
        # works from ``text``; nothing reopens the PDF, because by then there
        # is no PDF.
        read_error = None
        try:
            # The parser takes a filename, so the bytes need a real path. On the
            # filesystem backend that is the stored file itself; on an object
            # store it is a temporary copy, removed when the block exits.
            with private_storage.local_path(relative_path) as readable:
                text = extract_text_from_pdf(readable)
        except Exception as exc:  # malformed, unreadable, or missing PDF
            text, read_error = "", exc

        private_storage.delete(relative_path)
        transcript.file_path = ""

        if read_error is not None:
            logger.info("Unreadable transcript PDF from student %s: %s",
                        student.pk, read_error)
            return self._refuse(
                transcript,
                "This PDF could not be read. Please upload the official "
                "digital transcript issued by your university.")

        try:
            subjects, warnings = parse_transcript_text(text)
        except Exception as exc:
            logger.info("Unparseable transcript from student %s: %s",
                        student.pk, exc)
            return self._refuse(
                transcript,
                "The subjects and grades in this PDF could not be read. "
                "Please upload the official transcript issued by your "
                "university.")

        if not text or not text.strip():
            # No text layer at all: almost always a scan or a photograph.
            # There is no OCR, so say so rather than guessing.
            return self._refuse(
                transcript,
                "This PDF contains no readable text, so it is most likely a "
                "scan or a photograph. Scanned transcripts are not supported "
                "yet — please upload the official digital PDF issued by your "
                "university.")

        classification = classify_transcript(text, student, subjects)
        transcript.parsed_subjects = subjects
        transcript.document_type_status = classification.document_type
        transcript.classification_score = classification.score
        transcript.classification_reasons = classification.reasons
        transcript.detected_institution = classification.institution
        transcript.student_identity_matched = classification.identity_matched
        transcript.error_message = "\n".join(warnings)

        # A document that is not a transcript, or is somebody else's, is
        # refused and discarded.
        #
        # The two reasons are tested in that order deliberately. A holiday
        # booking is not a transcript *and* carries no matching matric number,
        # and telling the student "the identity on this document does not
        # match your account" would accuse them of using someone else's
        # results when they had simply picked the wrong file. Identity is only
        # mentioned when the document really is a transcript.
        if (classification.identity_matched is False
                and classification.looks_like_transcript):
            # A real transcript, just not theirs. Identity is the honest
            # reason and the only one that helps them.
            return self._refuse(
                transcript,
                "The name or matric number on this transcript does not match "
                "your account.")

        if classification.document_type == "NOT_TRANSCRIPT":
            return self._refuse(
                transcript,
                "This document was not recognised as an academic transcript. "
                "Please upload the official transcript issued by your "
                "university.")

        transcript.status = TranscriptUpload.Status.PARSED

        # Skills are written now, on the strength of the automatic gates
        # alone: the document parsed, it classified as a transcript, and its
        # matric number matches this student.
        #
        # There is no administrator step. That is a deliberate project
        # decision and it has a consequence worth naming: a forgery with
        # consistent arithmetic and the student's own matric number passes
        # every gate that remains, and nobody looks at the document
        # afterwards -- it no longer exists to look at. The classification
        # score and reasons are kept so the basis of the decision is still on
        # record even though the evidence is not.
        transcript.verification_status = (
            TranscriptUpload.VerificationStatus.AUTO_VERIFIED)
        transcript.verification_method = (
            TranscriptUpload.VerificationMethod.CLASSIFICATION)
        transcript.reviewed_at = timezone.now()

        skills = resolve_skills(subjects)
        added = apply_skills(student, skills)
        for skill in skills:
            TranscriptSkillEvidence.objects.get_or_create(
                transcript=transcript, skill=skill)
        transcript.skills_added = added
        transcript.skills_applied_at = timezone.now()
        transcript.parsed_subjects = subjects
        transcript.save()

        # Authoritative pass: each touched skill is kept only while live
        # evidence supports it.
        if skills:
            recalculate_student_skills(student, skills=skills)

        payload = TranscriptUploadSerializer(transcript).data
        payload["subjects_found"] = len(subjects)
        payload["skills_added"] = added
        payload["detail"] = (
            f"{len(subjects)} subject(s) were read and {added} skill(s) added "
            "to your profile. The PDF has been deleted -- only the subjects, "
            "grades and skills are kept."
        )
        return Response(payload, status=status.HTTP_201_CREATED)


class CompanyTrainingView(APIView):
    """
    GET  /api/resources/training/  — company lists their own submitted programmes
    POST /api/resources/training/  — company submits a new training programme
    """
    permission_classes = [IsCompany]

    def get(self, request):
        company = request.user.company_profile
        qs = TrainingProgramme.objects.filter(company=company).select_related('skill')
        serializer = TrainingProgrammeSerializer(qs, many=True)
        return Response(serializer.data)

    def post(self, request):
        serializer = TrainingProgrammeSerializer(
            data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        programme = serializer.save(company=request.user.company_profile)
        transaction.on_commit(
            lambda programme_id=programme.pk:
            email_admins_of_pending_training(programme_id))
        return Response(serializer.data, status=status.HTTP_201_CREATED)


def notify_admins_of_withdrawal(programme):
    """Tell the administrators that an approved programme has been withdrawn.

    Only for one that was approved. A company deleting something nobody has
    reviewed yet is housekeeping; deleting something an administrator approved
    removes a programme students were being shown, and the row goes with it --
    so this mail is the only record that it ever existed.

    Never fails the deletion. The programme is the company's to withdraw, and
    whether the mail server answered is not their problem; a notification that
    can refuse an action is worse than one that is occasionally missed.
    """
    recipients = sorted(
        AdminProfile.objects
        .filter(user__is_active=True)
        .filter(
            Q(user__is_superuser=True)
            | Q(department_id=programme.department_id))
        .exclude(user__email="")
        .values_list("user__email", flat=True))
    if not recipients:
        logger.warning("Approved programme %s withdrawn; no administrator to "
                       "tell.", programme.pk)
        return

    company = programme.company.company_name if programme.company else "Unknown"
    try:
        send_mail(
            subject=f"Training programme withdrawn — {programme.title}",
            message=(
                f"{company} has withdrawn a training programme that had "
                f"been approved, so it is no longer shown to students.\n\n"
                f"Programme : {programme.title}\n"
                f"Company   : {company}\n"
                f"Submitted : {programme.submission_time:%Y-%m-%d %H:%M}\n\n"
                f"The record has been deleted; this message is the only "
                f"copy of it."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=recipients,
            fail_silently=False,
        )
    except Exception:
        logger.exception(
            "Could not tell the administrators that approved programme %s was "
            "withdrawn.", programme.pk)


class CompanyTrainingDetailView(APIView):
    """
    PUT/PATCH /api/resources/training/<int:pk>/  — company edits its own programme
    DELETE    /api/resources/training/<int:pk>/  — company withdraws it

    A company could post a programme and then do nothing with it. A typo in the
    title, a date that moved, a programme that was cancelled -- all of it
    needed an administrator, for content the company had written about itself.
    The same company can already edit and delete its own job postings, which is
    what marks this as never built rather than withheld on purpose.

    An edit sends the programme back to PENDING. Approval is a statement about
    what an administrator read, and the text it was granted for no longer
    exists once the company rewrites it -- so it is re-reviewed, and while that
    happens the programme leaves the students' list. That is the cost of the
    rule and it is the right way round: an approved-looking programme nobody
    approved is worse than one that is briefly missing.

    The reviewing admin is cleared with it. Leaving the previous reviewer on a
    row that is pending again would credit them with a decision about text they
    never saw.

    Another company's programme answers 404 rather than 403, as elsewhere:
    whether it exists is not something to confirm to somebody who may not
    know.
    """

    permission_classes = [IsCompany]

    def _own(self, pk, request):
        programme = (TrainingProgramme.objects
                     .filter(pk=pk, company=request.user.company_profile)
                     .first())
        if programme is None:
            return None, Response({"detail": "Not found."},
                                  status=status.HTTP_404_NOT_FOUND)
        return programme, None

    def put(self, request, pk):
        return self._update(request, pk, partial=False)

    def patch(self, request, pk):
        return self._update(request, pk, partial=True)

    def _update(self, request, pk, partial):
        programme, err = self._own(pk, request)
        if err:
            return err

        serializer = TrainingProgrammeSerializer(
            programme, data=request.data, partial=partial,
            context={'request': request})
        serializer.is_valid(raise_exception=True)
        serializer.save(
            approval_status=TrainingProgramme.ApprovalStatus.PENDING,
            admin=None,
            visibility=None,
            rejection_reason='',
            reviewed_at=None,
        )
        transaction.on_commit(
            lambda programme_id=programme.pk:
            email_admins_of_pending_training(programme_id, resubmitted=True))
        return Response(serializer.data)

    def delete(self, request, pk):
        programme, err = self._own(pk, request)
        if err:
            return err

        was_approved = (programme.approval_status
                        == TrainingProgramme.ApprovalStatus.APPROVED)
        programme.delete()
        if was_approved:
            notify_admins_of_withdrawal(programme)
        return Response(status=status.HTTP_204_NO_CONTENT)


class TrainingFileUploadView(APIView):
    """
    POST /api/resources/training/upload/
    Company uploads a file (brochure, syllabus, poster). Returns a display URL
    and a signed receipt that lets one programme claim the server-owned key.

    A poster or brochure is public, and the file type is the whole of the
    security boundary: an .html or .svg accepted here would be served from the
    application's own origin and could run script against anyone who opened
    it. The extension is therefore never taken from the client's filename; the
    type is read from the file's own bytes and the stored name is generated.

    Kept in object storage rather than on the instance. See
    resources.attachments -- MEDIA_ROOT is unserved in production and discarded
    with the container, so every brochure uploaded here answered "Not Found".
    """
    permission_classes = [IsCompany]

    def post(self, request):
        file = request.FILES.get('file')
        if not file:
            return Response({'detail': 'No file provided.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            extension, _ = validate_document(file)
        except InvalidUpload as exc:
            message = str(exc).replace("A certificate must be",
                                       "A supporting document must be")
            return Response({'detail': message}, status=status.HTTP_400_BAD_REQUEST)

        stored_name = store_attachment(TRAINING_ATTACHMENT_DIR, file, extension)
        url = request.build_absolute_uri(
            reverse('training-attachment', args=[stored_name]))
        return Response({
            'url': url,
            'attachment_receipt': issue_attachment_receipt(
                request.user.id, TRAINING_ATTACHMENT_DIR, stored_name),
        }, status=status.HTTP_201_CREATED)


class TrainingAttachmentView(StoredAttachmentView):
    """
    GET /api/resources/training/attachment/<name>
    The brochure attached to a training programme.
    """

    directory = TRAINING_ATTACHMENT_DIR


class AdminTrainingListView(generics.ListAPIView):
    """
    GET /api/resources/training/admin/
    Admin sees all training programme submissions across all companies,
    newest first. Optional filter: ?status=PENDING|APPROVED|REJECTED.
    """
    serializer_class   = TrainingProgrammeSerializer
    permission_classes = [IsAdminUserRole]

    def get_queryset(self):
        qs = TrainingProgramme.objects.select_related(
            'skill', 'company', 'department'
        ).order_by('-submission_time')

        if not self.request.user.is_superuser:
            department_id = getattr(
                admin_profile_for(self.request.user), 'department_id', None)
            qs = (qs.filter(department_id=department_id)
                  if department_id else qs.none())

        status_param = self.request.query_params.get('status')
        if status_param:
            qs = qs.filter(approval_status=status_param.upper())
        return qs


class AdminTrainingReviewView(generics.UpdateAPIView):
    """
    PATCH /api/resources/training/admin/<int:pk>/review/
    Admin approves or rejects a training programme submission.
    Stamps the reviewing admin on save.
    """
    serializer_class   = TrainingProgrammeReviewSerializer
    permission_classes = [IsAdminUserRole]
    http_method_names  = ['patch', 'options', 'head']

    def get_queryset(self):
        qs = TrainingProgramme.objects.select_related('department')
        if self.request.user.is_superuser:
            return qs
        department_id = getattr(
            admin_profile_for(self.request.user), 'department_id', None)
        return (qs.filter(department_id=department_id)
                if department_id else qs.none())

    def perform_update(self, serializer):
        serializer.save(
            admin=admin_profile_for(self.request.user),
            reviewed_at=timezone.now(),
        )
        transaction.on_commit(
            lambda programme_id=serializer.instance.pk:
            email_company_of_training_decision(programme_id))


class ApprovedTrainingListView(generics.ListAPIView):
    """
    GET /api/resources/training/approved/
    Any authenticated user (students) sees only APPROVED programmes,
    with skill + company shown.
    """
    serializer_class   = TrainingProgrammeSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        queryset = TrainingProgramme.objects.filter(
            approval_status=TrainingProgramme.ApprovalStatus.APPROVED,
        )
        # Department visibility is a student-facing publishing decision.
        # Administrators and the owning-company screens may still inspect the
        # approved catalogue; student accounts receive the actual audience
        # filter that controls discovery.
        if self.request.user.role != self.request.user.Role.STUDENT:
            return queryset.select_related(
                'skill', 'company', 'department').order_by('-submission_time')

        department_id = self.request.user.student_profile.department_id
        return queryset.filter(
            Q(visibility=TrainingProgramme.Visibility.EVERYONE)
            | Q(visibility__isnull=True)
            | Q(
                visibility=TrainingProgramme.Visibility.DEPARTMENT,
                department_id=department_id,
            )
        ).select_related(
            'skill', 'company', 'department').order_by('-submission_time')
