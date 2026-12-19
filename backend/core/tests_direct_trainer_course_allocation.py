from django.db import IntegrityError, transaction
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from core.models import (
    Course,
    CourseLevel,
    GroupMembership,
    LearnerGroup,
    Module,
    PublicationStatus,
    TrainerGroupAssignment,
    TrainingAssignment,
)


class DirectTrainerCourseAllocationTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin_dtc",
            email="admin_dtc@people-prime.com",
            password="Password123!",
            role=User.Role.ADMIN,
        )
        self.trainer_a = User.objects.create_user(
            username="trainer_dtc_a",
            email="trainer_dtc_a@people-prime.com",
            password="Password123!",
            role=User.Role.TRAINER,
        )
        self.trainer_b = User.objects.create_user(
            username="trainer_dtc_b",
            email="trainer_dtc_b@people-prime.com",
            password="Password123!",
            role=User.Role.TRAINER,
        )
        self.learner = User.objects.create_user(
            username="learner_dtc",
            email="learner_dtc@people-prime.com",
            password="Password123!",
            role=User.Role.LEARNER,
        )
        self.group = LearnerGroup.objects.create(name="DTC Cohort", code="DTC_COHORT")
        GroupMembership.objects.create(group=self.group, learner=self.learner, is_active=True)

        self.course_a = Course.objects.create(
            name="Course A", code="CRS_DTC_A", status=PublicationStatus.PUBLISHED
        )
        self.level_a = CourseLevel.objects.create(
            course=self.course_a, name="Course A Level", order=1
        )
        self.mod_a = Module.objects.create(
            course=self.course_a,
            level=self.level_a,
            name="Module A1",
            order=1,
            status=PublicationStatus.PUBLISHED,
        )

        self.course_b = Course.objects.create(
            name="Course B", code="CRS_DTC_B", status=PublicationStatus.PUBLISHED
        )
        self.level_b = CourseLevel.objects.create(
            course=self.course_b, name="Course B Level", order=2
        )
        self.mod_b = Module.objects.create(
            course=self.course_b,
            level=self.level_b,
            name="Module B1",
            order=1,
            status=PublicationStatus.PUBLISHED,
        )

        # Unassigned published course (must NEVER become visible to trainers automatically)
        self.course_unassigned = Course.objects.create(
            name="Unassigned Published Course",
            code="CRS_DTC_UNASSIGNED",
            status=PublicationStatus.PUBLISHED,
        )
        self.level_unassigned = CourseLevel.objects.create(
            course=self.course_unassigned, name="Unassigned Level", order=3
        )
        self.mod_unassigned = Module.objects.create(
            course=self.course_unassigned,
            level=self.level_unassigned,
            name="Unassigned Module",
            order=1,
            status=PublicationStatus.PUBLISHED,
        )

    def _get_ids(self, url):
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        items = res.data if isinstance(res.data, list) else res.data.get("results", [])
        return {item["id"] for item in items}

    def test_direct_trainer_course_allocation_visibility_isolation_and_duplicates(self):
        self.client.force_authenticate(user=self.admin)

        # 1. Assign Course A (level) directly to Trainer A without group/learner
        res_a = self.client.post(
            "/api/training-assignments/",
            {"level": self.level_a.id, "trainer": self.trainer_a.id, "is_active": True},
            format="json",
        )
        self.assertEqual(res_a.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(res_a.data["learner_group"])
        self.assertIsNone(res_a.data["learner"])
        self.assertIsNone(res_a.data["candidate_type"])
        self.assertEqual(res_a.data["trainer"], self.trainer_a.id)

        # 2. Assign Course B (level) directly to Trainer A
        res_b = self.client.post(
            "/api/training-assignments/",
            {"level": self.level_b.id, "trainer": self.trainer_a.id, "is_active": True},
            format="json",
        )
        self.assertEqual(res_b.status_code, status.HTTP_201_CREATED)

        # 3. Trainer A sees both Course A & Course B, and NOT the unassigned published course
        self.client.force_authenticate(user=self.trainer_a)
        self.assertEqual(self._get_ids("/api/course-levels/"), {self.level_a.id, self.level_b.id})
        self.assertEqual(self._get_ids("/api/modules/"), {self.mod_a.id, self.mod_b.id})
        self.assertEqual(self._get_ids("/api/courses/"), {self.course_a.id, self.course_b.id})

        # 4. Trainer B sees neither course (nor the unassigned published course)
        self.client.force_authenticate(user=self.trainer_b)
        self.assertEqual(self._get_ids("/api/course-levels/"), set())
        self.assertEqual(self._get_ids("/api/modules/"), set())
        self.assertEqual(self._get_ids("/api/courses/"), set())

        # Direct trainer allocation does NOT assign courses to any learner
        self.client.force_authenticate(user=self.learner)
        self.assertEqual(self._get_ids("/api/course-levels/"), set())
        self.assertEqual(self._get_ids("/api/modules/"), set())

        # 5. Duplicate allocation of Course A to Trainer A is rejected without creating a duplicate
        self.client.force_authenticate(user=self.admin)
        count_before = TrainingAssignment.objects.count()
        res_dup = self.client.post(
            "/api/training-assignments/",
            {"level": self.level_a.id, "trainer": self.trainer_a.id, "is_active": True},
            format="json",
        )
        self.assertEqual(res_dup.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn(
            "This course is already allocated to this trainer. No duplicate was created.",
            str(res_dup.data),
        )
        self.assertEqual(TrainingAssignment.objects.count(), count_before)

        # DB partial unique constraint also prevents duplicate direct allocation
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                TrainingAssignment.objects.create(
                    level=self.level_a, trainer=self.trainer_a, assigned_by=self.admin, is_active=True
                )

        # 6. Assigning Course A directly to Trainer B is allowed
        res_b_a = self.client.post(
            "/api/training-assignments/",
            {"level": self.level_a.id, "trainer": self.trainer_b.id, "is_active": True},
            format="json",
        )
        self.assertEqual(res_b_a.status_code, status.HTTP_201_CREATED)
        self.client.force_authenticate(user=self.trainer_b)
        self.assertEqual(self._get_ids("/api/course-levels/"), {self.level_a.id})
        self.assertEqual(self._get_ids("/api/modules/"), {self.mod_a.id})

        # Removing the direct allocation revokes visibility for Trainer B
        self.client.force_authenticate(user=self.admin)
        del_res = self.client.delete(f"/api/training-assignments/{res_b_a.data['id']}/")
        self.assertEqual(del_res.status_code, status.HTTP_204_NO_CONTENT)
        self.client.force_authenticate(user=self.trainer_b)
        self.assertEqual(self._get_ids("/api/course-levels/"), set())

    def test_invalid_empty_and_existing_group_and_learner_assignments_preserved(self):
        self.client.force_authenticate(user=self.admin)

        # Empty target + empty recipient -> 400
        self.assertEqual(
            self.client.post("/api/training-assignments/", {}, format="json").status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        # Course selected without Trainer, Group, Learner, or CandidateType -> 400
        self.assertEqual(
            self.client.post(
                "/api/training-assignments/", {"level": self.level_a.id}, format="json"
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )

        # 7 & 9. Existing Trainer + Group allocation and group-based course visibility still work
        res_tga = self.client.post(
            "/api/trainer-assignments/",
            {"group": self.group.id, "trainer": self.trainer_b.id, "is_active": True},
            format="json",
        )
        self.assertEqual(res_tga.status_code, status.HTTP_201_CREATED)
        res_grp_course = self.client.post(
            "/api/training-assignments/",
            {"level": self.level_b.id, "learner_group": self.group.id, "is_active": True},
            format="json",
        )
        self.assertEqual(res_grp_course.status_code, status.HTTP_201_CREATED)

        self.client.force_authenticate(user=self.trainer_b)
        self.assertEqual(self._get_ids("/api/course-levels/"), {self.level_b.id})

        # 8. Existing Learner + Course assignment still works
        self.client.force_authenticate(user=self.admin)
        res_lrn = self.client.post(
            "/api/training-assignments/",
            {"level": self.level_a.id, "learner": self.learner.id, "is_active": True},
            format="json",
        )
        self.assertEqual(res_lrn.status_code, status.HTTP_201_CREATED)
        self.client.force_authenticate(user=self.learner)
        self.assertEqual(self._get_ids("/api/course-levels/"), {self.level_a.id, self.level_b.id})

        # 10. Unassigned published course remains invisible to Trainer A (no group/direct assignment)
        self.client.force_authenticate(user=self.trainer_a)
        self.assertEqual(self._get_ids("/api/course-levels/"), set())
