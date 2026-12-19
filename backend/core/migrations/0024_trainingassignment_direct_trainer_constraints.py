# Generated manually to match TrainingAssignment direct trainer partial unique constraints.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0023_bd_training_attempts"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="trainingassignment",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("candidate_type__isnull", True),
                    ("course__isnull", False),
                    ("learner__isnull", True),
                    ("learner_group__isnull", True),
                    ("trainer__isnull", False),
                ),
                fields=("course", "trainer"),
                name="unique_assign_course_trainer_direct",
            ),
        ),
        migrations.AddConstraint(
            model_name="trainingassignment",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("candidate_type__isnull", True),
                    ("learner__isnull", True),
                    ("learner_group__isnull", True),
                    ("level__isnull", False),
                    ("trainer__isnull", False),
                ),
                fields=("level", "trainer"),
                name="unique_assign_level_trainer_direct",
            ),
        ),
        migrations.AddConstraint(
            model_name="trainingassignment",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("candidate_type__isnull", True),
                    ("learner__isnull", True),
                    ("learner_group__isnull", True),
                    ("module__isnull", False),
                    ("trainer__isnull", False),
                ),
                fields=("module", "trainer"),
                name="unique_assign_module_trainer_direct",
            ),
        ),
    ]
