"""
Idempotent management command to register BD Desk External Web Training in the
central TrainingFile repository, map it to a published Module, and create
initial TrainingAssignment records covering all existing active Learners and
Trainers (including ungrouped users) without disturbing existing assignments.

Usage (dry run first):
    python backend/manage.py setup_bd_desk_training --dry-run
    python backend/manage.py setup_bd_desk_training
"""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import (
    CourseLevel,
    DocumentCategory,
    GroupMembership,
    LearnerGroup,
    Module,
    PublicationStatus,
    TrainerGroupAssignment,
    TrainingAssignment,
    TrainingFile,
    TrainingFileMapping,
)

BD_DESK_URL = TrainingFile.ALLOWED_EXTERNAL_URLS[0]
DEFAULT_TITLE = "BD Desk Training"
DEFAULT_LEVEL_NAME = "BD Desk Training"
DEFAULT_MODULE_NAME = "BD Desk Training"


class Command(BaseCommand):
    help = (
        "Register BD Desk External Web Training in TrainingFile, map it to a published "
        "Module, and assign it to all existing active Learners and Trainers (including ungrouped users)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview planned operations without writing to the database.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        User = get_user_model()

        active_groups = list(LearnerGroup.objects.filter(is_active=True).order_by("id"))
        grouped_learner_ids = set(
            GroupMembership.objects.filter(
                group__is_active=True, is_active=True
            ).values_list("learner_id", flat=True)
        )
        ungrouped_learners = list(
            User.objects.filter(role=User.Role.LEARNER, is_active=True)
            .exclude(id__in=grouped_learner_ids)
            .order_by("id")
        )
        grouped_trainer_ids = set(
            TrainerGroupAssignment.objects.filter(
                group__is_active=True, is_active=True
            ).values_list("trainer_id", flat=True)
        )
        ungrouped_trainers = list(
            User.objects.filter(role=User.Role.TRAINER, is_active=True)
            .exclude(id__in=grouped_trainer_ids)
            .order_by("id")
        )
        admin_user = User.objects.filter(role=User.Role.ADMIN, is_active=True).order_by("id").first()

        self.stdout.write(
            f"[{'DRY-RUN' if dry_run else 'APPLY'}] BD Desk URL: {BD_DESK_URL}\n"
            f"  Active groups to assign: {len(active_groups)}\n"
            f"  Ungrouped active learners to assign individually: {len(ungrouped_learners)}\n"
            f"  Ungrouped active trainers requiring Admin group allocation: {len(ungrouped_trainers)}"
        )
        if ungrouped_trainers:
            trainer_list = ", ".join(f"{t.username} (id={t.id})" for t in ungrouped_trainers)
            self.stdout.write(
                f"  NOTE: Ungrouped trainers not auto-assigned (allocate via Admin UI): {trainer_list}"
            )

        if dry_run:
            return

        with transaction.atomic():
            tf, tf_created = TrainingFile.objects.get_or_create(
                external_url=BD_DESK_URL,
                defaults={
                    "file": None,
                    "filename": DEFAULT_TITLE,
                    "relative_path": "",
                    "file_type": "EXTERNAL_URL",
                    "file_size": 0,
                    "checksum": "",
                    "uploaded_by": admin_user,
                },
            )

            level = CourseLevel.objects.filter(name=DEFAULT_LEVEL_NAME).first()
            if not level:
                next_order = (CourseLevel.objects.order_by("-order").values_list("order", flat=True).first() or 0) + 1
                level = CourseLevel.objects.create(
                    course=None,
                    name=DEFAULT_LEVEL_NAME,
                    description="External BD Desk web training module.",
                    order=next_order,
                )

            module, mod_created = Module.objects.get_or_create(
                level=level,
                name=DEFAULT_MODULE_NAME,
                defaults={
                    "course": None,
                    "order": 1,
                    "status": PublicationStatus.PUBLISHED,
                },
            )
            if module.status != PublicationStatus.PUBLISHED:
                module.status = PublicationStatus.PUBLISHED
                module.save(update_fields=["status"])

            TrainingFileMapping.objects.get_or_create(
                training_file=tf,
                module=module,
                submodule=None,
                defaults={
                    "category": DocumentCategory.PRIMARY_INSTRUCTIONAL,
                    "notes": "External BD Desk web training material.",
                },
            )

            created_group_assignments = 0
            for group in active_groups:
                _, created = TrainingAssignment.objects.get_or_create(
                    module=module,
                    learner_group=group,
                    defaults={
                        "assigned_by": admin_user,
                        "is_active": True,
                    },
                )
                if created:
                    created_group_assignments += 1

            created_learner_assignments = 0
            for learner in ungrouped_learners:
                _, created = TrainingAssignment.objects.get_or_create(
                    module=module,
                    learner=learner,
                    defaults={
                        "assigned_by": admin_user,
                        "is_active": True,
                    },
                )
                if created:
                    created_learner_assignments += 1

            # Ungrouped active trainers cannot be represented independently in
            # TrainingAssignment without violating unique_assign_module_group or
            # creating artificial group memberships. Leave them unassigned and
            # report them for Admin allocation through the existing UI.

        self.stdout.write(
            self.style.SUCCESS(
                f"Done. TrainingFile(id={tf.id}, created={tf_created}), "
                f"Module(id={module.id}, created={mod_created}), "
                f"assignments created: groups={created_group_assignments}, "
                f"ungrouped_learners={created_learner_assignments}, "
                f"ungrouped_trainers_reported={len(ungrouped_trainers)}."
            )
        )
