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
from django.utils import timezone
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


def envelope(token, attempt="attempt-1", assessment="lesson-01", score=4, mandatory=None):
    payload = {"assessment_id": assessment, "correct_answers": score, "total_questions": 10 if assessment == "final" else 5}
    if mandatory is not None:
        payload["mandatory_questions_passed"] = mandatory
    return {"schema_version": 2, "requisition_id": "bd-training", "attempt_id": attempt,
            "event_id": attempt, "trace_id": "trace-" + attempt, "from_agent": "bd-training", "to_agent": "lms",
            "timestamp": timezone.now().isoformat(), "launch_token": token, "payload": payload}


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

    def _post_webhook(self, payload_dict, secret="test-shared-webhook-hmac-secret-32bytes!", ts=None, path="assessment-results"):
        import hashlib
        import hmac
        import json
        import time

        raw = json.dumps(payload_dict).encode("utf-8")
        ts_val = int(time.time()) if ts is None else int(ts)
        sig = hmac.new(secret.encode("utf-8"), f"{ts_val}.".encode("utf-8") + raw, hashlib.sha256).hexdigest()
        return self.client.post(
            f"/api/integrations/bd-desk/{path}/",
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

    def launch(self):
        from core.bd_desk_integration import next_launch_sequence, sign_launch_token
        seq = next_launch_sequence(self.learner, self.bd_module)
        return sign_launch_token(self.learner.pk, self.bd_module.pk, seq)[0]

    def test_gating_retake_replay_and_scoped_reports(self):
        from core.models import ModuleAssessmentAttempt
        token = self.launch()
        fail = envelope(token, "a", score=3)
        second = envelope(token, "c", "lesson-02", score=4)
        self.assertFalse(self._post_webhook(fail).data["payload"]["passed"])
        locked = self._post_webhook(second)
        self.assertEqual((locked.status_code, locked.data["status"], locked.data["attempt_id"]), (409, "NACK", "c"))
        self.assertEqual(locked.data["schema_version"], 2)
        retry = envelope(token, "b", score=4)
        self.assertEqual(self._post_webhook(retry).data["payload"]["passed_assessments"], ["lesson-01"])
        self.assertEqual(self._post_webhook(second).status_code, 201)
        replay = self._post_webhook(retry)
        self.assertEqual((replay.status_code, replay.data["payload"]["duplicate"]), (200, True))
        self.assertEqual(self._post_webhook(envelope(token, "b", score=5)).status_code, 409)
        progress = self._post_webhook({**retry, "payload": {}}, path="progress")
        self.assertEqual(progress.data["payload"]["passed_assessments"], ["lesson-01", "lesson-02"])
        self.assertFalse(ModuleAssessmentAttempt.objects.filter(module=self.bd_module).exists())
        token2 = self.launch()
        self.assertEqual(self._post_webhook(envelope(token, "old")).status_code, 409)
        self.assertEqual(self._post_webhook({**retry, "launch_token": token2}).status_code, 200)
        for user in (self.admin, self.trainer, self.learner):
            self.client.force_authenticate(user=user)
            report = self.client.get("/api/reports/bd-desk-attempts/")
            self.assertEqual(report.status_code, 200)
            scores = [(row["assessment_id"], row["score"], row["passed"]) for row in report.data["results"]]
            self.assertEqual(scores, [("lesson-02", 4, True), ("lesson-01", 4, True), ("lesson-01", 3, False)])
        self.client.force_authenticate(user=self.unassigned_learner)
        self.assertEqual(self.client.get("/api/reports/bd-desk-attempts/").data["count"], 0)
        TrainerGroupAssignment.objects.update(is_active=False)
        self.client.force_authenticate(user=self.trainer)
        self.assertEqual(self.client.get("/api/reports/bd-desk-attempts/").data["count"], 0)

    def test_preserved_legacy_final_does_not_invent_lesson_passes(self):
        from core.models import BDDeskAttempt
        BDDeskAttempt.objects.create(
            learner=self.learner, module=self.bd_module, assessment_id="legacy-final",
            attempt_id="phase2-1", trace_id="phase2-1", score=8, total=10, passed=True,
        )
        self.client.force_authenticate(user=self.learner)
        entry = self.client.get("/api/reports/overview/").data["learners_progress"][0]
        self.assertEqual(entry["completed_modules"], 1)
        result = entry["assessment_results"][0]
        self.assertEqual(result["bd_training"]["lessons_passed"], 0)
        self.assertEqual(result["history"][0]["assessment"], "Earlier final (legacy grading)")

    def test_lesson_activity_across_general_reports(self):
        TrainingAssignment.objects.filter(module=self.regular_module).update(is_active=False)
        token = self.launch()
        self.client.force_authenticate(user=self.admin)
        table = "/api/reports/learner-enrollments-table/"
        summary = "/api/reports/summary-kpis/"
        self.assertEqual(self.client.get(table).data["results"][0]["enrollment_status"], "NOT_STARTED")
        self.client.logout()
        self.assertEqual(self._post_webhook(envelope(token, "retry", score=1)).status_code, 201)
        self.client.force_authenticate(user=self.admin)
        row = self.client.get(table + "?progress_status=IN_PROGRESS").data["results"][0]
        self.assertEqual((row["assessment_status"], row["overall_progress_percentage"]), ("FAIL", 0))
        self.client.logout()
        self.assertEqual(self._post_webhook(envelope(token, "pass", score=4)).status_code, 201)
        detail = f"/api/reports/learner-detail/?learner_id={self.learner.pk}"
        for actor in (self.admin, self.trainer, self.learner):
            self.client.force_authenticate(user=actor)
            kpi = self.client.get(summary).data
            self.assertEqual(kpi["active_learners"], 1)
            self.assertEqual(kpi["average_assessment_score_pct"], 80)
            self.assertEqual(kpi["average_course_progress"], 8.33)
            self.assertEqual(kpi["assessment_stats"]["passed"], 1)
            overview = self.client.get("/api/reports/overview/").data["learners_progress"][0]
            self.assertEqual(overview["overall_progress_percentage"], 8.33)
            self.assertEqual(overview["completed_modules"], 0)
            self.assertEqual(overview["modules_progress"][0]["status"], "IN PROGRESS")
            row = self.client.get(table + "?assessment_status=PASS").data["results"][0]
            self.assertEqual(row["bd_training"][0]["next_step"], "Lesson 2")
            self.assertEqual(row["overall_progress_percentage"], 8.33)
            self.assertIsNotNone(row["last_activity"])
            entry = self.client.get(detail).data["enrollments"][0]
            result = entry["assessment_results"][0]
            self.assertEqual((result["attempts_count"], result["best_score"]), (2, 4))
            self.assertEqual([a["score"] for a in result["history"]], [1, 4])
            course = self.client.get("/api/reports/course-progress/").data
            self.assertEqual(course[0]["average_completion_percentage"], 8.33)
        self.client.force_authenticate(user=self.unassigned_learner)
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(self.client.get(summary).data["assessment_stats"]["passed"], 0)
        TrainerGroupAssignment.objects.update(is_active=False)
        self.client.force_authenticate(user=self.trainer)
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(self.client.get(table).data["total_count"], 0)
        TrainingAssignment.objects.update(is_active=False)
        self.client.force_authenticate(user=self.admin)
        self.assertIsNone(self.client.get(summary).data["average_assessment_score_pct"])

    def test_final_requires_all_lessons_and_mandatory_questions(self):
        from core.models import ModuleAssessmentAttempt
        from core.bd_desk_attempts import LESSONS
        token = self.launch()
        final = envelope(token, "final-a", "final", 9, False)
        self.assertEqual(self._post_webhook(final).status_code, 409)
        for key in LESSONS:
            self.assertEqual(self._post_webhook(envelope(token, key, key)).status_code, 201)
        TrainingAssignment.objects.filter(module=self.regular_module).update(is_active=False)
        failed = self._post_webhook(final)
        self.assertFalse(failed.data["payload"]["passed"])
        self.assertFalse(ModuleAssessmentAttempt.objects.get().external_passed)
        for actor in (self.learner, self.admin, self.trainer):
            self.client.force_authenticate(user=actor)
            report = self.client.get(f"/api/reports/learner-detail/?learner_id={self.learner.pk}")
            self.assertEqual(report.status_code, 200)
            scores = [row for entry in report.data["enrollments"] for row in entry["assessment_results"]
                      if row["module_id"] == self.bd_module.pk]
            self.assertEqual(scores[0]["bd_training"]["next_step"], "Final assessment pending")
            self.assertEqual(report.data["enrollments"][0]["enrollment_status"], "IN_PROGRESS")
            self.assertEqual(report.data["enrollments"][0]["completed_modules"], 0)
            self.assertEqual([(r["result"], r["score"]) for r in scores], [("FAIL", 9.0)])
        self.client.logout()
        passed = self._post_webhook(envelope(token, "final-b", "final", 8, True))
        self.assertTrue(passed.data["payload"]["passed"])
        self.assertTrue(ModuleAssessmentAttempt.objects.get().external_passed)
        self.assertEqual(len(passed.data["payload"]["passed_assessments"]), 13)
        self.client.force_authenticate(user=self.admin)
        kpi = self.client.get("/api/reports/summary-kpis/").data
        self.assertEqual(kpi["completed_enrollments"], 1)
        self.assertEqual(kpi["assessment_stats"]["unique_assessed_modules"], 1)
        self.assertEqual(kpi["average_assessment_score_pct"], 80)
        entry = self.client.get(f"/api/reports/learner-detail/?learner_id={self.learner.pk}").data["enrollments"][0]
        self.assertEqual(entry["completed_modules"], 1)
        result = entry["assessment_results"][0]
        self.assertEqual((result["attempts_count"], result["score"], result["best_score"]), (14, 8, 9))

    def test_webhook_authentication_assignment_and_local_grading(self):
        import time
        from core.assessment_utils import is_assessment_passed
        from core.bd_desk_integration import sign_launch_token
        token = self.launch()
        body = envelope(token)
        self.assertEqual(self._post_webhook(body, secret="invalid").status_code, 403)
        self.assertEqual(self._post_webhook(body, ts=int(time.time())-600).status_code, 400)
        self.assertEqual(self._post_webhook(envelope(token + "tamper")).status_code, 400)
        other, _ = sign_launch_token(self.unassigned_learner.id, self.bd_module.id, 1)
        self.assertEqual(self._post_webhook(envelope(other)).status_code, 403)
        self.assertEqual(self._post_webhook({**body, "payload": {**body["payload"], "total_questions": 10}}).status_code, 400)
        self.assertTrue(is_assessment_passed(5, 10))
        self.assertFalse(is_assessment_passed(9, 10, graded_result=False))

    def test_ed25519_signed_worker_rejects_hmac_downgrade(self):
        import base64
        import json
        import time
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        signing_key = Ed25519PrivateKey.generate()
        public = base64.b64encode(signing_key.public_key().public_bytes_raw()).decode()
        body = {**envelope(self.launch()), "schema_version": "2"}
        with override_settings(BD_DESK_WEBHOOK_PUBLIC_KEY=public):
            self.assertEqual(self._post_webhook(body).status_code, 403)
            for path in ("progress", "assessment-results"):
                raw = json.dumps(body if path == "assessment-results" else {**body, "payload": {}}).encode()
                ts = str(int(time.time()))
                signature = base64.b64encode(signing_key.sign(ts.encode() + b"." + raw)).decode()
                result = self.client.post(f"/api/integrations/bd-desk/{path}/", data=raw, content_type="application/json",
                    HTTP_X_BD_DESK_TIMESTAMP=ts, HTTP_X_BD_DESK_SIGNATURE="ed25519=" + signature)
                self.assertIn(result.status_code, (200, 201))
                self.assertEqual(result.data["schema_version"], "2")


@override_settings(
    MEDIA_ROOT=TEMP_MEDIA_ROOT,
    BD_DESK_LAUNCH_SIGNING_KEY="test-lms-only-launch-signing-key-32bytes!",
    BD_DESK_WEBHOOK_SECRET="test-shared-webhook-hmac-secret-32bytes!",
    BD_DESK_LAUNCH_TOKEN_TTL_SECONDS=28800,
    BD_DESK_WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS=300,
)
class TrainerAdminLearnerBDDeskDashboardTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin_bddash",
            email="admin_bddash@people-prime.com",
            password="Password123!",
            role=User.Role.ADMIN,
        )
        self.trainer = User.objects.create_user(
            username="trainer_bddash",
            email="trainer_bddash@people-prime.com",
            password="Password123!",
            role=User.Role.TRAINER,
        )
        self.learner = User.objects.create_user(
            username="learner_bddash",
            email="learner_bddash@people-prime.com",
            password="Password123!",
            role=User.Role.LEARNER,
        )
        self.group = LearnerGroup.objects.create(name="BD Dash Cohort", code="BD_DASH_COHORT")
        GroupMembership.objects.create(group=self.group, learner=self.learner, is_active=True)
        TrainerGroupAssignment.objects.create(group=self.group, trainer=self.trainer, is_active=True)

        self.level = CourseLevel.objects.create(course=None, name="BD Dash Level", order=93)
        self.bd_module = Module.objects.create(
            course=None, level=self.level, name="BD Desk Dash Module", order=1, status=PublicationStatus.PUBLISHED
        )
        self.regular_module = Module.objects.create(
            course=None, level=self.level, name="Regular Dash Module", order=2, status=PublicationStatus.PUBLISHED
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

    def _post_webhook(self, payload_dict, secret="test-shared-webhook-hmac-secret-32bytes!", ts=None, path="assessment-results"):
        import hashlib
        import hmac
        import json
        import time

        raw = json.dumps(payload_dict).encode("utf-8")
        ts_val = int(time.time()) if ts is None else int(ts)
        sig = hmac.new(secret.encode("utf-8"), f"{ts_val}.".encode("utf-8") + raw, hashlib.sha256).hexdigest()
        return self.client.post(
            f"/api/integrations/bd-desk/{path}/",
            data=raw,
            content_type="application/json",
            HTTP_X_BD_DESK_TIMESTAMP=str(ts_val),
            HTTP_X_BD_DESK_SIGNATURE=sig,
        )

    def launch(self):
        from core.bd_desk_integration import next_launch_sequence, sign_launch_token
        seq = next_launch_sequence(self.learner, self.bd_module)
        return sign_launch_token(self.learner.pk, self.bd_module.pk, seq)[0]

    def test_dashboard_endpoints_reflect_bd_desk_progress_lifecycle(self):
        from core.bd_desk_attempts import LESSONS

        # Isolate BD Desk module assignment for exact 1-module percentage checks
        TrainingAssignment.objects.filter(module=self.regular_module).update(is_active=False)
        token = self.launch()

        # 1. Failed Lesson 1 attempt -> IN_PROGRESS, 0% passed lesson progress, 0 completed
        self.assertEqual(self._post_webhook(envelope(token, "dash-l1-fail", "lesson-01", score=3)).status_code, 201)

        self.client.force_authenticate(user=self.admin)
        admin_ov = self.client.get("/api/admin/reports/overview/").data
        self.assertEqual(admin_ov["in_progress_learners_count"], 1)
        self.assertEqual(admin_ov["system_wide_completion_rate"], 0.0)
        admin_ip = self.client.get("/api/admin/reports/in-progress-learners/").data
        self.assertEqual(admin_ip["total_in_progress_learners"], 1)
        self.assertEqual(admin_ip["items"][0]["completion_percentage"], 0.0)

        self.client.force_authenticate(user=self.trainer)
        trainer_row = self.client.get("/api/trainer/learners/").data["learners"][0]
        self.assertEqual(trainer_row["completed_modules"], 0)
        self.assertEqual(trainer_row["in_progress_modules"], 1)
        self.assertEqual(trainer_row["completion_percentage"], 0.0)

        self.client.force_authenticate(user=self.learner)
        learner_st = self.client.get(
            f"/api/question-responses/module-completion-status/?module={self.bd_module.id}"
        ).data
        self.assertFalse(learner_st["is_module_completed"])
        self.assertEqual(learner_st["result"], "IN_PROGRESS")
        self.assertEqual(learner_st["bd_training"]["lesson_percentage"], 0.0)
        self.assertEqual(learner_st["bd_training"]["lessons_passed"], 0)

        # 2. Passed Lesson 1 attempt -> 8.33% progress, IN_PROGRESS, 0 completed
        self.client.logout()
        self.assertEqual(self._post_webhook(envelope(token, "dash-l1-pass", "lesson-01", score=4)).status_code, 201)

        self.client.force_authenticate(user=self.admin)
        admin_ov = self.client.get("/api/admin/reports/overview/").data
        self.assertEqual(admin_ov["in_progress_learners_count"], 1)
        self.assertEqual(admin_ov["system_wide_completion_rate"], 8.33)
        admin_ip = self.client.get("/api/admin/reports/in-progress-learners/").data
        self.assertEqual(admin_ip["items"][0]["completion_percentage"], 8.33)

        self.client.force_authenticate(user=self.trainer)
        trainer_row = self.client.get("/api/trainer/learners/").data["learners"][0]
        self.assertEqual(trainer_row["completed_modules"], 0)
        self.assertEqual(trainer_row["in_progress_modules"], 1)
        self.assertEqual(trainer_row["completion_percentage"], 8.33)
        self.assertEqual(trainer_row["bd_training"][0]["lessons_passed"], 1)
        trainer_detail = self.client.get(f"/api/trainer/learners/{self.learner.id}/progress/").data
        self.assertEqual(trainer_detail["progress"]["completion_percentage"], 8.33)
        self.assertEqual(trainer_detail["progress"]["completed_modules"], 0)
        self.assertEqual(trainer_detail["progress"]["in_progress_modules"], 1)
        self.assertTrue(trainer_detail["modules"][0]["is_in_progress"])
        self.assertEqual(trainer_detail["modules"][0]["bd_training"]["lesson_percentage"], 8.33)

        self.client.force_authenticate(user=self.learner)
        learner_st = self.client.get(
            f"/api/question-responses/module-completion-status/?module={self.bd_module.id}"
        ).data
        self.assertFalse(learner_st["is_module_completed"])
        self.assertEqual(learner_st["result"], "IN_PROGRESS")
        self.assertEqual(learner_st["bd_training"]["lessons_passed"], 1)
        self.assertEqual(learner_st["bd_training"]["lesson_percentage"], 8.33)

        # 3. All 12 lessons passed, final assessment failed -> 100% lesson progress, still NOT completed
        self.client.logout()
        for key in LESSONS[1:]:
            self.assertEqual(self._post_webhook(envelope(token, f"dash-{key}", key, score=4)).status_code, 201)
        self.assertEqual(
            self._post_webhook(envelope(token, "dash-final-fail", "final", score=9, mandatory=False)).status_code,
            201,
        )

        self.client.force_authenticate(user=self.admin)
        admin_ov = self.client.get("/api/admin/reports/overview/").data
        self.assertEqual(admin_ov["in_progress_learners_count"], 1)
        self.assertEqual(admin_ov["system_wide_completion_rate"], 100.0)

        self.client.force_authenticate(user=self.trainer)
        trainer_row = self.client.get("/api/trainer/learners/").data["learners"][0]
        self.assertEqual(trainer_row["completed_modules"], 0)
        self.assertEqual(trainer_row["in_progress_modules"], 1)
        self.assertEqual(trainer_row["completion_percentage"], 100.0)

        self.client.force_authenticate(user=self.learner)
        learner_st = self.client.get(
            f"/api/question-responses/module-completion-status/?module={self.bd_module.id}"
        ).data
        self.assertFalse(learner_st["is_module_completed"])
        self.assertEqual(learner_st["result"], "IN_PROGRESS")
        self.assertEqual(learner_st["bd_training"]["lesson_percentage"], 100.0)

        # 4. Final assessment passed -> COMPLETED, completed_modules = 1, in_progress = 0
        self.client.logout()
        self.assertEqual(
            self._post_webhook(envelope(token, "dash-final-pass", "final", score=8, mandatory=True)).status_code,
            201,
        )

        self.client.force_authenticate(user=self.admin)
        admin_ov = self.client.get("/api/admin/reports/overview/").data
        self.assertEqual(admin_ov["in_progress_learners_count"], 0)
        self.assertEqual(admin_ov["system_wide_completion_rate"], 100.0)

        self.client.force_authenticate(user=self.trainer)
        trainer_row = self.client.get("/api/trainer/learners/").data["learners"][0]
        self.assertEqual(trainer_row["completed_modules"], 1)
        self.assertEqual(trainer_row["in_progress_modules"], 0)
        self.assertEqual(trainer_row["completion_percentage"], 100.0)

        self.client.force_authenticate(user=self.learner)
        learner_st = self.client.get(
            f"/api/question-responses/module-completion-status/?module={self.bd_module.id}"
        ).data
        self.assertTrue(learner_st["is_module_completed"])
        self.assertEqual(learner_st["result"], "PASS")

    def test_regular_lms_module_50_percent_threshold_unchanged_in_dashboards(self):
        from core.models import ModuleAssessmentAttempt, ModuleQuestion

        # Isolate regular module with 4 MCQ questions (50% pass threshold = 2/4)
        TrainingAssignment.objects.filter(module=self.bd_module).update(is_active=False)
        for i in range(4):
            ModuleQuestion.objects.create(
                module=self.regular_module,
                question_text=f"Regular Q{i + 1}",
                question_type="MULTIPLE_CHOICE",
                is_active=True,
                is_required=True,
                order=i + 1,
            )

        # 0 attempts -> Learner Reports overview returns clean Unicode em dash ("\u2014")
        self.client.force_authenticate(user=self.learner)
        ov_no_att = self.client.get("/api/reports/overview/").data["learners_progress"][0]
        self.assertEqual(ov_no_att["assessment_results"][0]["score_display"], "\u2014")
        self.assertEqual(ov_no_att["assessment_results"][0]["result"], "NOT STARTED")

        # 1/4 (25%) -> FAIL, not completed
        att = ModuleAssessmentAttempt.objects.create(
            module=self.regular_module,
            learner=self.learner,
            attempt_number=1,
            score=1,
            total_possible=4,
            percentage=25.0,
            is_completed=True,
        )
        self.client.force_authenticate(user=self.trainer)
        row = self.client.get("/api/trainer/learners/").data["learners"][0]
        self.assertEqual(row["completed_modules"], 0)
        self.assertEqual(row["completion_percentage"], 0.0)

        self.client.force_authenticate(user=self.learner)
        st = self.client.get(
            f"/api/question-responses/module-completion-status/?module={self.regular_module.id}"
        ).data
        self.assertFalse(st["is_module_completed"])
        self.assertEqual(st["result"], "FAIL")
        self.assertIsNone(st["bd_training"])

        # 2/4 (50%) -> PASS, completed
        att.score = 2
        att.percentage = 50.0
        att.save(update_fields=["score", "percentage"])
        self.client.force_authenticate(user=self.trainer)
        row = self.client.get("/api/trainer/learners/").data["learners"][0]
        self.assertEqual(row["completed_modules"], 1)
        self.assertEqual(row["completion_percentage"], 100.0)

        self.client.force_authenticate(user=self.learner)
        st = self.client.get(
            f"/api/question-responses/module-completion-status/?module={self.regular_module.id}"
        ).data
        self.assertTrue(st["is_module_completed"])
        self.assertEqual(st["result"], "PASS")

    def test_dashboard_endpoints_bulk_fetch_bd_desk_attempts_without_n_plus_1(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from core.models import BDDeskAttempt

        # Add two more learners in the same cohort (3 learners total) with BD Desk attempts
        for idx in (2, 3):
            extra = User.objects.create_user(
                username=f"learner_bd_bulk_{idx}",
                email=f"learner_bd_bulk_{idx}@people-prime.com",
                password="Password123!",
                role=User.Role.LEARNER,
            )
            GroupMembership.objects.create(group=self.group, learner=extra, is_active=True)
            BDDeskAttempt.objects.create(
                learner=extra, module=self.bd_module, assessment_id="lesson-01",
                attempt_id=f"bulk-{idx}", trace_id=f"bulk-{idx}", score=4, total=5, passed=True,
            )
        BDDeskAttempt.objects.create(
            learner=self.learner, module=self.bd_module, assessment_id="lesson-01",
            attempt_id="bulk-1", trace_id="bulk-1", score=4, total=5, passed=True,
        )

        self.client.force_authenticate(user=self.trainer)
        with CaptureQueriesContext(connection) as trainer_ctx:
            res_trainer = self.client.get("/api/trainer/learners/")
        self.assertEqual(res_trainer.status_code, 200)
        self.assertEqual(len(res_trainer.data["learners"]), 3)
        trainer_bd_queries = [q["sql"] for q in trainer_ctx if "bddeskattempt" in q["sql"].lower()]
        self.assertEqual(len(trainer_bd_queries), 1)

        self.client.force_authenticate(user=self.admin)
        with CaptureQueriesContext(connection) as admin_ctx:
            res_admin = self.client.get("/api/admin/reports/overview/")
        self.assertEqual(res_admin.status_code, 200)
        self.assertEqual(res_admin.data["in_progress_learners_count"], 3)
        admin_bd_queries = [q["sql"] for q in admin_ctx if "bddeskattempt" in q["sql"].lower()]
        self.assertEqual(len(admin_bd_queries), 1)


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
        from core.bd_desk_integration import next_launch_sequence, sign_launch_token
        from core.models import BDDeskAttempt

        seq = next_launch_sequence(self.learner, self.bd_module)
        token, _ = sign_launch_token(self.learner.id, self.bd_module.id, seq)

        def submit(args):
            event_id, tok, score = args
            try:
                c = APIClient()
                raw = json.dumps(
                    envelope(tok, event_id, score=score)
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
            statuses = list(pool.map(submit, [("race", token, 4)] * 2))

        self.assertEqual(sorted(statuses), [200, 201])
        self.assertEqual(BDDeskAttempt.objects.filter(module=self.bd_module, learner=self.learner).count(), 1)
