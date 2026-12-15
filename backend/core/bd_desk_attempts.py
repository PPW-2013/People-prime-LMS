"""Learner-bound, versioned BD Training assessment handoffs."""
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.response import Response

from core.bd_desk_integration import BD_DESK_MIN_PASS_SCORE, BD_DESK_TOTAL_QUESTIONS, is_bd_desk_module, verify_launch_token
from core.models import BDDeskAttempt, ExternalLaunchCounter, ModuleAssessmentAttempt
from accounts.models import User

LESSONS = tuple(f"lesson-{i:02d}" for i in range(1, 13))
ASSESSMENTS = (*LESSONS, "final")


class Rejected(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def reply(data, payload, status=200, error=None):
    body = {k: data.get(k) for k in ("schema_version", "trace_id", "requisition_id", "attempt_id")}
    body.update(from_agent="lms", to_agent="bd-training", timestamp=timezone.now().isoformat(),
                status="NACK" if error else "ACK", payload=payload)
    if error:
        body["error"] = error
    return Response(body, status=status)


def validate_envelope(data):
    if data.get("schema_version") not in (2, "2") or (data.get("from_agent"), data.get("to_agent")) != ("bd-training", "lms"):
        raise Rejected("Unsupported BD Training handoff.")
    for field in ("trace_id", "attempt_id", "requisition_id"):
        value = data.get(field)
        if not isinstance(value, str) or not value.strip() or len(value) > 128:
            raise Rejected(f"Invalid {field}.")
    if data.get("requisition_id") != "bd-training":
        raise Rejected("Unexpected requisition_id.")
    stamp = data.get("timestamp")
    try:
        parsed = parse_datetime(stamp) if isinstance(stamp, str) else None
    except ValueError:
        parsed = None
    if parsed is None or timezone.is_naive(parsed) or not isinstance(data.get("payload"), dict):
        raise Rejected("A timezone-aware timestamp and payload object are required.")


def grade(data):
    assessment = data.get("assessment_id")
    if assessment not in ASSESSMENTS:
        raise Rejected("Unknown assessment_id.")
    final = assessment == "final"
    total = BD_DESK_TOTAL_QUESTIONS if final else 5
    correct = data.get("correct_answers")
    if type(data.get("total_questions")) is not int or data["total_questions"] != total:
        raise Rejected(f"This assessment requires {total} questions.")
    if type(correct) is not int or not 0 <= correct <= total:
        raise Rejected("Invalid correct_answers.")
    mandatory = data.get("mandatory_questions_passed") if final else None
    if final and type(mandatory) is not bool:
        raise Rejected("Final requires mandatory_questions_passed.")
    passed = correct >= BD_DESK_MIN_PASS_SCORE and mandatory if final else correct >= 4
    return assessment, correct, total, mandatory, passed


def handle(data, scope_modules, progress=False):
    try:
        validate_envelope(data)
        claims = verify_launch_token(data.get("launch_token"))
        learner = User.objects.filter(pk=claims["learner_id"], is_active=True).first()
        module_id = claims["module_id"]
        if not learner or not is_bd_desk_module(module_id) or not scope_modules(learner).filter(pk=module_id).exists():
            raise Rejected("Active training assignment required.", 403)
        with transaction.atomic():
            # Launch creates this row before signing the token. Its lock serializes submissions.
            counter = ExternalLaunchCounter.objects.select_for_update().filter(learner=learner, module_id=module_id).first()
            history = BDDeskAttempt.objects.filter(learner=learner, module_id=module_id)
            passed_set = set(history.filter(passed=True).values_list("assessment_id", flat=True))
            result = {"passed_assessments": [key for key in ASSESSMENTS if key in passed_set]}
            if not progress:
                if data.get("event_id") != data["attempt_id"]:
                    raise Rejected("event_id must equal attempt_id.")
                key, correct, total, mandatory, passed = grade(data["payload"])
                duplicate = history.filter(attempt_id=data["attempt_id"]).first()
                if duplicate:
                    if (key, correct, mandatory) != (duplicate.assessment_id, duplicate.score, duplicate.mandatory_passed):
                        raise Rejected("Attempt ID already used with different results.", 409)
                    return reply(data, {**result, "duplicate": True, "passed": duplicate.passed})
            if not counter or claims["launch_seq"] != counter.last_seq:
                raise Rejected("Reopen training from the LMS to use the current session.", 409)
            if progress:
                return reply(data, result)
            if not set(ASSESSMENTS[:ASSESSMENTS.index(key)]).issubset(passed_set):
                raise Rejected("Pass earlier lessons before this assessment.", 409)
            if key == "final" and key in passed_set:
                raise Rejected("Final assessment already passed.", 409)
            row = history.create(learner=learner, module_id=module_id, assessment_id=key,
                                 attempt_id=data["attempt_id"], trace_id=data["trace_id"],
                                 score=correct, total=total, passed=passed, mandatory_passed=mandatory)
            if key == "final":
                # Only final results count toward existing LMS module-level completion.
                ModuleAssessmentAttempt.objects.update_or_create(module_id=module_id, learner=learner, attempt_number=1,
                    defaults=dict(score=correct, total_possible=total, percentage=100 * correct / total,
                                  is_completed=True, completed_at=row.completed_at, external_passed=passed,
                                  external_launch_seq=claims["launch_seq"]))
            if passed and key not in passed_set:
                result["passed_assessments"].append(key)
            return reply(data, {**result, "duplicate": False, "passed": passed}, 201)
    except Rejected as exc:
        return reply(data, {}, exc.status, str(exc))
    except ValueError as exc:
        return reply(data, {}, 400, str(exc))
    except RuntimeError:
        return reply(data, {}, 503, "Training launch signing is unavailable.")
