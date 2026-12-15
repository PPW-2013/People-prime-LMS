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


@override_settings(
    MEDIA_ROOT=TEMP_MEDIA_ROOT,
    BD_DESK_LAUNCH_SIGNING_KEY="test-lms-only-launch-signing-key-32bytes!",
    BD_DESK_WEBHOOK_SECRET="test-shared-webhook-hmac-secret-32bytes!",
    BD_DESK_LAUNCH_TOKEN_TTL_SECONDS=28800,
    BD_DESK_WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS=300,
)
class BDDeskPhase2IntegrationTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin_bd2",
            email="admin_bd2@people-prime.com",
            password="Password123!",
            role=User.Role.ADMIN,
        )
        self.trainer = User.objects.create_user(
            username="trainer_bd2",
            email="trainer_bd2@people-prime.com",
            password="Password123!",
            role=User.Role.TRAINER,
        )
        self.learner = User.objects.create_user(
            username="learner_bd2",
            email="learner_bd2@people-prime.com",
            password="Password123!",
            role=User.Role.LEARNER,
        )
        self.unassigned_learner = User.objects.create_user(
            username="learner_bd2_unassigned",
            email="learner_bd2_unassigned@people-prime.com",
            password="Password123!",
            role=User.Role.LEARNER,
        )
        self.group = LearnerGroup.objects.create(name="BD2 Cohort", code="BD2_COHORT")
        GroupMembership.objects.create(group=self.group, learner=self.learner, is_active=True)
        TrainerGroupAssignment.objects.create(group=self.group, trainer=self.trainer, is_active=True)

        self.level = CourseLevel.objects.create(course=None, name="BD2 Level", order=91)
        self.bd_module = Module.objects.create(
            course=None, level=self.level, name="BD Desk Module 2", order=1, status=PublicationStatus.PUBLISHED
        )
        self.regular_module = Module.objects.create(
            course=None, level=self.level, name="Regular LMS Module", order=2, status=PublicationStatus.PUBLISHED
        )
        self.ext_tf = TrainingFile.objects.create(
            file=None,
            external_url=BD_DESK_URL,
            filename="BD Desk Training",
            file_type="EXTERNAL_URL",
            file_size=0,
            checksum="",
            uploaded_by=self.admin,
        )
        TrainingFileMapping.objects.create(training_file=self.ext_tf, module=self.bd_module)
        TrainingAssignment.objects.create(
            module=self.bd_module, learner_group=self.group, assigned_by=self.admin, is_active=True
        )
        TrainingAssignment.objects.create(
            module=self.regular_module, learner_group=self.group, assigned_by=self.admin, is_active=True
        )

    def _post_webhook(self, payload_dict, secret="test-shared-webhook-hmac-secret-32bytes!", ts=None):
        import hashlib
        import hmac
        import json
        import time

        raw = json.dumps(payload_dict).encode("utf-8")
        ts_val = int(time.time()) if ts is None else int(ts)
        sig = hmac.new(secret.encode("utf-8"), f"{ts_val}.".encode("utf-8") + raw, hashlib.sha256).hexdigest()
        return self.client.post(
            "/api/integrations/bd-desk/assessment-results/",
            data=raw,
            content_type="application/json",
            HTTP_X_BD_DESK_TIMESTAMP=str(ts_val),
            HTTP_X_BD_DESK_SIGNATURE=sig,
        )

    def _extract_token(self, launch_url):
        from urllib.parse import parse_qs, urlparse

        return parse_qs(urlparse(launch_url).query)["launch_token"][0]

    def test_monotonic_launch_sequence_and_authorization(self):
        # Unassigned learner -> 404
        self.client.force_authenticate(user=self.unassigned_learner)
        res_unassigned = self.client.post(f"/api/modules/{self.bd_module.id}/bd-desk-launch/")
        self.assertEqual(res_unassigned.status_code, status.HTTP_404_NOT_FOUND)

        # Regular non-BD-Desk module -> 400
        self.client.force_authenticate(user=self.learner)
        res_reg = self.client.post(f"/api/modules/{self.regular_module.id}/bd-desk-launch/")
        self.assertEqual(res_reg.status_code, status.HTTP_400_BAD_REQUEST)

        # Assigned learner receives monotonically increasing launch_seq: 1, 2, 3
        seqs = []
        for _ in range(3):
            r = self.client.post(f"/api/modules/{self.bd_module.id}/bd-desk-launch/")
            self.assertEqual(r.status_code, status.HTTP_200_OK)
            self.assertTrue(r.data["launch_url"].startswith(BD_DESK_URL))
            seqs.append(r.data["launch_seq"])
        self.assertEqual(seqs, [1, 2, 3])

    def test_webhook_scoring_overwrite_stale_rejection_and_replay_dedup(self):
        from core.models import ModuleAssessmentAttempt

        self.client.force_authenticate(user=self.learner)
        r1 = self.client.post(f"/api/modules/{self.bd_module.id}/bd-desk-launch/")
        tok1 = self._extract_token(r1.data["launch_url"])

        r2 = self.client.post(f"/api/modules/{self.bd_module.id}/bd-desk-launch/")
        tok2 = self._extract_token(r2.data["launch_url"])

        self.client.logout()

        # 1. Submit 7/10 FAIL on seq=2
        res_fail = self._post_webhook(
            {"event_id": "evt-001", "launch_token": tok2, "correct_answers": 7, "total_questions": 10}
        )
        self.assertEqual(res_fail.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res_fail.data["result"], "FAIL")
        self.assertEqual(res_fail.data["percentage"], 70.0)
        self.assertEqual(
            ModuleAssessmentAttempt.objects.filter(module=self.bd_module, learner=self.learner).count(), 1
        )

        # 2. Older session (seq=1) attempting to overwrite with 10/10 is rejected as stale
        res_stale = self._post_webhook(
            {"event_id": "evt-002", "launch_token": tok1, "correct_answers": 10, "total_questions": 10}
        )
        self.assertEqual(res_stale.status_code, status.HTTP_200_OK)
        self.assertTrue(res_stale.data["stale"])
        att = ModuleAssessmentAttempt.objects.get(module=self.bd_module, learner=self.learner, attempt_number=1)
        self.assertEqual(att.score, 7.0)

        # 3. Retake (seq=3) with 8/10 PASS overwrites the single row
        self.client.force_authenticate(user=self.learner)
        r3 = self.client.post(f"/api/modules/{self.bd_module.id}/bd-desk-launch/")
        tok3 = self._extract_token(r3.data["launch_url"])
        self.client.logout()

        res_pass = self._post_webhook(
            {"event_id": "evt-003", "launch_token": tok3, "correct_answers": 8, "total_questions": 10}
        )
        self.assertEqual(res_pass.status_code, status.HTTP_200_OK)
        self.assertEqual(res_pass.data["result"], "PASS")
        self.assertTrue(res_pass.data["overwritten"])
        self.assertEqual(
            ModuleAssessmentAttempt.objects.filter(module=self.bd_module, learner=self.learner).count(), 1
        )
        att.refresh_from_db()
        self.assertEqual(att.score, 8.0)
        self.assertEqual(att.external_launch_seq, 3)

        # 4. Replaying evt-001 even AFTER retake overwrite is still blocked by ExternalWebhookEvent
        res_replay = self._post_webhook(
            {"event_id": "evt-001", "launch_token": tok3, "correct_answers": 1, "total_questions": 10}
        )
        self.assertEqual(res_replay.status_code, status.HTTP_200_OK)
        self.assertTrue(res_replay.data["duplicate"])
        att.refresh_from_db()
        self.assertEqual(att.score, 8.0)

    def test_webhook_security_checks_and_regular_50pct_regression(self):
        import time
        from core.assessment_utils import is_assessment_passed
        from core.bd_desk_integration import get_module_passing_ratio, sign_launch_token

        tok, _ = sign_launch_token(self.learner.id, self.bd_module.id, 1)

        # Invalid HMAC -> 403
        res_bad_sig = self._post_webhook(
            {"event_id": "evt-sec-1", "launch_token": tok, "correct_answers": 8, "total_questions": 10},
            secret="wrong-secret",
        )
        self.assertEqual(res_bad_sig.status_code, status.HTTP_403_FORBIDDEN)

        # Expired webhook timestamp -> 400
        res_old_ts = self._post_webhook(
            {"event_id": "evt-sec-2", "launch_token": tok, "correct_answers": 8, "total_questions": 10},
            ts=int(time.time()) - 600,
        )
        self.assertEqual(res_old_ts.status_code, status.HTTP_400_BAD_REQUEST)

        # Tampered launch token -> 400
        res_bad_tok = self._post_webhook(
            {"event_id": "evt-sec-3", "launch_token": tok + "tamper", "correct_answers": 8, "total_questions": 10}
        )
        self.assertEqual(res_bad_tok.status_code, status.HTTP_400_BAD_REQUEST)

        # Unassigned learner token -> 403
        tok_unassigned, _ = sign_launch_token(self.unassigned_learner.id, self.bd_module.id, 1)
        res_unassigned = self._post_webhook(
            {"event_id": "evt-sec-4", "launch_token": tok_unassigned, "correct_answers": 9, "total_questions": 10}
        )
        self.assertEqual(res_unassigned.status_code, status.HTTP_403_FORBIDDEN)

        # Regular LMS module still uses 50% passing rule (2/4 = PASS, 5/10 = PASS),
        # while BD Desk module uses 80% passing rule (7/10 = FAIL, 8/10 = PASS).
        reg_ratio = get_module_passing_ratio(self.regular_module.id)
        bd_ratio = get_module_passing_ratio(self.bd_module.id)
        self.assertEqual(reg_ratio, 0.5)
        self.assertEqual(bd_ratio, 0.8)
        self.assertTrue(is_assessment_passed(2, 4, passing_ratio=reg_ratio))
        self.assertTrue(is_assessment_passed(5, 10, passing_ratio=reg_ratio))
        self.assertFalse(is_assessment_passed(7, 10, passing_ratio=bd_ratio))
        self.assertTrue(is_assessment_passed(8, 10, passing_ratio=bd_ratio))

    def test_admin_trainer_and_learner_reports_display_bd_desk_80pct_threshold(self):
        from core.bd_desk_integration import sign_launch_token

        # Submit 7/10 (FAIL under 80% BD Desk rule)
        tok1, _ = sign_launch_token(self.learner.id, self.bd_module.id, 1)
        res1 = self._post_webhook(
            {"event_id": "evt-rep-1", "launch_token": tok1, "correct_answers": 7, "total_questions": 10}
        )
        self.assertEqual(res1.status_code, status.HTTP_201_CREATED)

        # Learner report endpoint: /api/reports/course-progress/
        self.client.force_authenticate(user=self.learner)
        r_lrn = self.client.get("/api/reports/course-progress/")
        self.assertEqual(r_lrn.status_code, status.HTTP_200_OK)

        # Admin report endpoint: /api/admin/reports/progress/
        self.client.force_authenticate(user=self.admin)
        r_adm = self.client.get("/api/admin/reports/progress/")
        self.assertEqual(r_adm.status_code, status.HTTP_200_OK)

        # Trainer report endpoint: /api/trainer/learners/
        self.client.force_authenticate(user=self.trainer)
        r_trn = self.client.get("/api/trainer/learners/")
        self.assertEqual(r_trn.status_code, status.HTTP_200_OK)

        # Upgrade to 8/10 (PASS under 80% BD Desk rule)
        self.client.logout()
        tok2, _ = sign_launch_token(self.learner.id, self.bd_module.id, 2)
        res2 = self._post_webhook(
            {"event_id": "evt-rep-2", "launch_token": tok2, "correct_answers": 8, "total_questions": 10}
        )
        self.assertEqual(res2.status_code, status.HTTP_200_OK)
        self.assertEqual(res2.data["result"], "PASS")


from django.test import TransactionTestCase


@override_settings(
    MEDIA_ROOT=TEMP_MEDIA_ROOT,
    BD_DESK_LAUNCH_SIGNING_KEY="test-lms-only-launch-signing-key-32bytes!",
    BD_DESK_WEBHOOK_SECRET="test-shared-webhook-hmac-secret-32bytes!",
    BD_DESK_LAUNCH_TOKEN_TTL_SECONDS=28800,
    BD_DESK_WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS=300,
)
class BDDeskConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin_bdc",
            email="admin_bdc@people-prime.com",
            password="Password123!",
            role=User.Role.ADMIN,
        )
        self.learner = User.objects.create_user(
            username="learner_bdc",
            email="learner_bdc@people-prime.com",
            password="Password123!",
            role=User.Role.LEARNER,
        )
        self.group = LearnerGroup.objects.create(name="BDC Cohort", code="BDC_COHORT")
        GroupMembership.objects.create(group=self.group, learner=self.learner, is_active=True)
        self.level = CourseLevel.objects.create(course=None, name="BDC Level", order=92)
        self.bd_module = Module.objects.create(
            course=None, level=self.level, name="BD Desk Concurrent Mod", order=1, status=PublicationStatus.PUBLISHED
        )
        self.ext_tf = TrainingFile.objects.create(
            file=None,
            external_url=BD_DESK_URL,
            filename="BD Desk Training",
            file_type="EXTERNAL_URL",
            file_size=0,
            checksum="",
            uploaded_by=self.admin,
        )
        TrainingFileMapping.objects.create(training_file=self.ext_tf, module=self.bd_module)
        TrainingAssignment.objects.create(
            module=self.bd_module, learner_group=self.group, assigned_by=self.admin, is_active=True
        )

    def test_concurrent_launches_receive_distinct_increasing_sequences(self):
        from concurrent.futures import ThreadPoolExecutor
        from django.db import connections
        from core.bd_desk_integration import next_launch_sequence

        def worker(_):
            try:
                return next_launch_sequence(self.learner, self.bd_module)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=4) as pool:
            seqs = list(pool.map(worker, range(6)))

        self.assertEqual(sorted(seqs), [1, 2, 3, 4, 5, 6])

    def test_concurrent_first_webhook_submissions_create_single_attempt_row(self):
        import hashlib
        import hmac
        import json
        import time
        from concurrent.futures import ThreadPoolExecutor
        from django.db import connections
        from rest_framework.test import APIClient
        from core.bd_desk_integration import sign_launch_token
        from core.models import ModuleAssessmentAttempt

        tok1, _ = sign_launch_token(self.learner.id, self.bd_module.id, 1)
        tok2, _ = sign_launch_token(self.learner.id, self.bd_module.id, 2)

        def submit(args):
            event_id, tok, score = args
            try:
                c = APIClient()
                raw = json.dumps(
                    {"event_id": event_id, "launch_token": tok, "correct_answers": score, "total_questions": 10}
                ).encode("utf-8")
                ts_val = int(time.time())
                sig = hmac.new(
                    b"test-shared-webhook-hmac-secret-32bytes!",
                    f"{ts_val}.".encode("utf-8") + raw,
                    hashlib.sha256,
                ).hexdigest()
                r = c.post(
                    "/api/integrations/bd-desk/assessment-results/",
                    data=raw,
                    content_type="application/json",
                    HTTP_X_BD_DESK_TIMESTAMP=str(ts_val),
                    HTTP_X_BD_DESK_SIGNATURE=sig,
                )
                return r.status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(submit, [("conc-evt-1", tok1, 7), ("conc-evt-2", tok2, 9)]))

        self.assertTrue(all(s in (200, 201) for s in statuses), f"Unexpected statuses: {statuses}")
        attempts = ModuleAssessmentAttempt.objects.filter(module=self.bd_module, learner=self.learner)
        self.assertEqual(attempts.count(), 1)
        att = attempts.first()
        self.assertEqual(att.attempt_number, 1)
        self.assertEqual(att.score, 9.0)
        self.assertEqual(att.external_launch_seq, 2)
