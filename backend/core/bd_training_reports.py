"""Read-only projections of graded BD attempts for LMS reports."""
from collections import defaultdict
from itertools import groupby
from operator import attrgetter

from core.bd_desk_attempts import LESSONS
from core.bd_desk_integration import BD_DESK_MIN_PASS_SCORE, BD_DESK_TOTAL_QUESTIONS
from core.models import BDDeskAttempt


def assessment_label(key):
    if key == "legacy-final":
        return "Earlier final (legacy grading)"
    if key == "final":
        return "Final assessment"
    return f"Lesson {LESSONS.index(key) + 1}"


class TrainingProgress:
    def __init__(self, attempts, include_history):
        self.history = []
        passed = set()
        self.count = 0
        best = defaultdict(int)
        for attempt in attempts:
            key = attempt.assessment_id
            self.latest = attempt
            self.count += 1
            best[key] = max(best[key], attempt.score)
            if attempt.passed:
                passed.add(key)
            if include_history:
                self.history.append({
                    "assessment": assessment_label(key), "score": attempt.score,
                    "total": attempt.total, "passed": attempt.passed,
                    "completed_at": attempt.completed_at,
                })
        self.best_score = best[self.latest.assessment_id]
        self.completed = "final" in passed or ("legacy-final" in passed and "final" not in best)
        self.lessons = len(passed.intersection(LESSONS))
        self.fraction = self.lessons / len(LESSONS)
        remaining = next((key for key in LESSONS if key not in passed), None)
        self.next_step = "Completed" if self.completed else "Final assessment pending"
        if remaining and not self.completed:
            self.next_step = assessment_label(remaining)

    def summary(self):
        latest = self.latest
        return {
            "lessons_passed": self.lessons, "lesson_count": len(LESSONS),
            "lesson_percentage": round(100 * self.fraction, 2), "next_step": self.next_step,
            "assessment": assessment_label(latest.assessment_id),
            "score_display": f"{latest.score}/{latest.total}", "passed": latest.passed,
            "final_pass_score": BD_DESK_MIN_PASS_SCORE, "final_total": BD_DESK_TOTAL_QUESTIONS,
        }

    def report_rows(self, module):
        latest = self.latest
        common = {
            "module_id": module.id, "module_name": module.name,
            "level_id": module.level_id, "level_name": module.level.name if module.level else None,
            "result": "PASS" if latest.passed else "FAIL", "score_display": f"{latest.score}/{latest.total}",
            "bd_training": self.summary(),
        }
        assessment = {
            **common, "score": latest.score, "total_possible": latest.total,
            "percentage": round(100 * latest.score / latest.total, 1),
            "best_score": self.best_score, "best_score_display": f"{self.best_score}/{latest.total}",
            "attempts_count": self.count, "last_attempt_at": latest.completed_at,
            "is_completed": self.completed, "is_assessment": True,
            "completion_status": "Completed" if self.completed else "In Progress",
            "history": self.history,
        }
        progress = {
            **common, "is_tested_module": True, "status": "COMPLETED" if self.completed else "IN PROGRESS",
            "total_required_questions": 0, "answered_required_questions": 0,
        }
        return assessment, progress


def training_progress(learners, module_ids, *, include_history=False):
    attempts = BDDeskAttempt.objects.filter(
        learner__in=learners, module_id__in=module_ids,
    ).only("learner_id", "module_id", "assessment_id", "score", "total", "passed", "completed_at").order_by(
        "learner_id", "module_id", "completed_at", "pk"
    )
    grouped = groupby(attempts.iterator(), attrgetter("learner_id", "module_id"))
    return {pair: TrainingProgress(rows, include_history) for pair, rows in grouped}
