"""
Tests for BD Desk External Web Training integration on TrainingFile.
Covers:
- XOR model/DB constraint (file vs external_url)
- Fixed HTTPS URL allowlist & checksum isolation
- Admin-only add-external-url endpoint & deduplication
- Download endpoint guard for EXTERNAL_URL
- Selective assignment & API-enforced RBAC for Admin, Trainer, and Learner
- Safe deletion cascading mappings without affecting unrelated uploaded files
"""
import tempfile
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from core.models import (
    CourseLevel,
    GroupMembership,
    LearnerGroup,
    Module,
    PublicationStatus,
    TrainerGroupAssignment,
    TrainingAssignment,
    TrainingFile,
    TrainingFileMapping,
)

User = get_user_model()
TEMP_MEDIA_ROOT = tempfile.mkdtemp(prefix="lms_ext_web_training_test_")
BD_DESK_URL = TrainingFile.ALLOWED_EXTERNAL_URLS[0]


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class ExternalWebTrainingTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin_ext",
            email="admin_ext@people-prime.com",
            password="Password123!",
            role=User.Role.ADMIN,
        )
        self.trainer_assigned = User.objects.create_user(
            username="trainer_ext_1",
            email="trainer_ext_1@people-prime.com",
            password="Password123!",
            role=User.Role.TRAINER,
        )
        self.trainer_unassigned = User.objects.create_user(
            username="trainer_ext_2",
            email="trainer_ext_2@people-prime.com",
            password="Password123!",
            role=User.Role.TRAINER,
        )
        self.learner_assigned = User.objects.create_user(
            username="learner_ext_1",
            email="learner_ext_1@people-prime.com",
            password="Password123!",
            role=User.Role.LEARNER,
        )
        self.learner_unassigned = User.objects.create_user(
            username="learner_ext_2",
            email="learner_ext_2@people-prime.com",
            password="Password123!",
            role=User.Role.LEARNER,
        )
        self.group = LearnerGroup.objects.create(name="BD Cohort", code="BD_COHORT")
        GroupMembership.objects.create(group=self.group, learner=self.learner_assigned, is_active=True)
        TrainerGroupAssignment.objects.create(group=self.group, trainer=self.trainer_assigned, is_active=True)

        self.level = CourseLevel.objects.create(course=None, name="BD Desk Level", order=90)
        self.module = Module.objects.create(
            course=None,
            level=self.level,
            name="BD Desk Module",
            order=1,
            status=PublicationStatus.PUBLISHED,
        )

    def test_xor_constraint_enforces_file_or_external_url(self):
        # Neither file nor external_url -> rejected by clean() and DB constraint
        empty_tf = TrainingFile(file=None, external_url="", filename="Empty", file_type="EXTERNAL_URL", file_size=0, checksum="")
        with self.assertRaises(ValidationError):
            empty_tf.full_clean()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                empty_tf.save()

        # Both file and external_url -> rejected
        both_tf = TrainingFile(
            file=SimpleUploadedFile("doc.pdf", b"%PDF-1.4\n%%EOF", content_type="application/pdf"),
            external_url=BD_DESK_URL,
            filename="Both",
            file_type="PDF",
            file_size=14,
            checksum="a" * 64,
        )
        with self.assertRaises(ValidationError):
            both_tf.full_clean()

        # Arbitrary external URL -> rejected
        bad_url_tf = TrainingFile(
            file=None,
            external_url="https://evil.example.com/phish",
            filename="Evil",
            file_type="EXTERNAL_URL",
            file_size=0,
            checksum="",
        )
        with self.assertRaises(ValidationError):
            bad_url_tf.full_clean()

    def test_admin_add_external_url_and_deduplication_and_rbac(self):
        # Non-admin rejected
        self.client.force_authenticate(user=self.learner_assigned)
        res_forbid = self.client.post(
            "/api/admin/training-files/add-external-url/",
            {"external_url": BD_DESK_URL, "filename": "BD Desk Training"},
            format="json",
        )
        self.assertEqual(res_forbid.status_code, status.HTTP_403_FORBIDDEN)

        # Admin rejected for arbitrary URL
        self.client.force_authenticate(user=self.admin)
        res_bad = self.client.post(
            "/api/admin/training-files/add-external-url/",
            {"external_url": "https://example.com/other"},
            format="json",
        )
        self.assertEqual(res_bad.status_code, status.HTTP_400_BAD_REQUEST)

        # Admin creates approved BD Desk URL
        res_ok = self.client.post(
            "/api/admin/training-files/add-external-url/",
            {"external_url": BD_DESK_URL, "filename": "BD Desk Training"},
            format="json",
        )
        self.assertEqual(res_ok.status_code, status.HTTP_201_CREATED)
        self.assertTrue(res_ok.data["created"])
        mat = res_ok.data["material"]
        self.assertEqual(mat["file_type"], "EXTERNAL_URL")
        self.assertEqual(mat["external_url"], BD_DESK_URL)
        self.assertEqual(mat["checksum"], "")
        self.assertIsNone(mat["download_url"])

        # Second call deduplicates by external_url
        res_dup = self.client.post(
            "/api/admin/training-files/add-external-url/",
            {"external_url": BD_DESK_URL, "filename": "BD Desk Training"},
            format="json",
        )
        self.assertEqual(res_dup.status_code, status.HTTP_200_OK)
        self.assertFalse(res_dup.data["created"])
        self.assertEqual(res_dup.data["material"]["id"], mat["id"])

        # Download endpoint returns 400 cleanly for EXTERNAL_URL
        res_dl = self.client.get(f"/api/admin/training-files/{mat['id']}/download/")
        self.assertEqual(res_dl.status_code, status.HTTP_400_BAD_REQUEST)

    def test_selective_assignment_access_revocation_and_safe_deletion(self):
        # Create external training + unrelated physical PDF
        ext_tf = TrainingFile.objects.create(
            file=None,
            external_url=BD_DESK_URL,
            filename="BD Desk Training",
            file_type="EXTERNAL_URL",
            file_size=0,
            checksum="",
            uploaded_by=self.admin,
        )
        pdf_tf = TrainingFile.objects.create(
            file=SimpleUploadedFile("existing.pdf", b"%PDF-1.4\n%%EOF", content_type="application/pdf"),
            filename="existing.pdf",
            file_type="PDF",
            file_size=14,
            checksum="b" * 64,
            uploaded_by=self.admin,
        )
        TrainingFileMapping.objects.create(training_file=ext_tf, module=self.module)
        TrainingFileMapping.objects.create(training_file=pdf_tf, module=self.module)

        assignment = TrainingAssignment.objects.create(
            module=self.module,
            learner_group=self.group,
            assigned_by=self.admin,
            is_active=True,
        )

        # Assigned learner sees external_url in /api/modules/{id}/materials/
        self.client.force_authenticate(user=self.learner_assigned)
        res_l1 = self.client.get(f"/api/modules/{self.module.id}/materials/")
        self.assertEqual(res_l1.status_code, status.HTTP_200_OK)
        ext_items = [m for m in res_l1.data if m["file_type"] == "EXTERNAL_URL"]
        self.assertEqual(len(ext_items), 1)
        self.assertEqual(ext_items[0]["external_url"], BD_DESK_URL)

        # Unassigned learner denied (404)
        self.client.force_authenticate(user=self.learner_unassigned)
        self.assertEqual(self.client.get(f"/api/modules/{self.module.id}/materials/").status_code, status.HTTP_404_NOT_FOUND)

        # Assigned trainer sees it; unassigned trainer denied (404)
        self.client.force_authenticate(user=self.trainer_assigned)
        self.assertEqual(self.client.get(f"/api/modules/{self.module.id}/materials/").status_code, status.HTTP_200_OK)
        self.client.force_authenticate(user=self.trainer_unassigned)
        self.assertEqual(self.client.get(f"/api/modules/{self.module.id}/materials/").status_code, status.HTTP_404_NOT_FOUND)

        # Removing assignment revokes API access for learner & trainer
        assignment.delete()
        self.client.force_authenticate(user=self.learner_assigned)
        self.assertEqual(self.client.get(f"/api/modules/{self.module.id}/materials/").status_code, status.HTTP_404_NOT_FOUND)
        self.client.force_authenticate(user=self.trainer_assigned)
        self.assertEqual(self.client.get(f"/api/modules/{self.module.id}/materials/").status_code, status.HTTP_404_NOT_FOUND)

        # Admin deleting external TrainingFile cascades its mapping without touching unrelated PDF
        self.client.force_authenticate(user=self.admin)
        res_del = self.client.delete(f"/api/admin/training-files/{ext_tf.id}/")
        self.assertEqual(res_del.status_code, status.HTTP_200_OK)
        self.assertFalse(TrainingFile.objects.filter(id=ext_tf.id).exists())
        self.assertTrue(TrainingFile.objects.filter(id=pdf_tf.id).exists())
        self.assertTrue(TrainingFileMapping.objects.filter(training_file=pdf_tf).exists())

    def test_setup_bd_desk_training_command_dry_run_idempotency_and_scoping(self):
        import io
        from django.core.management import call_command

        inactive_learner = User.objects.create_user(
            username="learner_ext_inactive",
            email="learner_ext_inactive@people-prime.com",
            password="Password123!",
            role=User.Role.LEARNER,
            is_active=False,
        )
        # Pre-existing unrelated assignment must remain untouched
        existing_assignment = TrainingAssignment.objects.create(
            module=self.module,
            learner=self.learner_assigned,
            assigned_by=self.admin,
            is_active=True,
        )

        # 1. Dry-run performs zero DB writes
        dry_out = io.StringIO()
        call_command("setup_bd_desk_training", "--dry-run", stdout=dry_out)
        self.assertFalse(TrainingFile.objects.filter(external_url=BD_DESK_URL).exists())
        self.assertEqual(TrainingAssignment.objects.count(), 1)
        self.assertIn("trainer_ext_2", dry_out.getvalue())

        # 2. First real run succeeds without IntegrityError even with ungrouped trainer
        out1 = io.StringIO()
        call_command("setup_bd_desk_training", stdout=out1)
        self.assertEqual(TrainingFile.objects.filter(external_url=BD_DESK_URL).count(), 1)
        bd_module = Module.objects.get(name="BD Desk Training")
        self.assertEqual(TrainingFileMapping.objects.filter(module=bd_module).count(), 1)
        # Existing unrelated assignment untouched
        self.assertTrue(TrainingAssignment.objects.filter(id=existing_assignment.id).exists())

        # Group-assigned learner, ungrouped active learner, and group-assigned trainer have access
        for user in (self.learner_assigned, self.learner_unassigned, self.trainer_assigned):
            self.client.force_authenticate(user=user)
            res = self.client.get(f"/api/modules/{bd_module.id}/materials/")
            self.assertEqual(res.status_code, status.HTTP_200_OK)

        # Ungrouped trainer is reported (not artificially assigned) and has no unauthorized access
        self.assertIn("trainer_ext_2", out1.getvalue())
        self.client.force_authenticate(user=self.trainer_unassigned)
        self.assertEqual(self.client.get(f"/api/modules/{bd_module.id}/materials/").status_code, status.HTTP_404_NOT_FOUND)

        # Inactive learner receives no assignment
        self.assertFalse(TrainingAssignment.objects.filter(module=bd_module, learner=inactive_learner).exists())

        # 3. Second run is 100% idempotent (no duplicate records)
        count_before = TrainingAssignment.objects.count()
        out2 = io.StringIO()
        call_command("setup_bd_desk_training", stdout=out2)
        self.assertEqual(TrainingFile.objects.filter(external_url=BD_DESK_URL).count(), 1)
        self.assertEqual(Module.objects.filter(name="BD Desk Training").count(), 1)
        self.assertEqual(TrainingFileMapping.objects.filter(module=bd_module).count(), 1)
        self.assertEqual(TrainingAssignment.objects.count(), count_before)
